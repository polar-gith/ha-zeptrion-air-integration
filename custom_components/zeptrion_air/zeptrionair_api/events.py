"""Real-time event stream for one device (WebSocket with ``chnotify`` long-poll fallback)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from typing import TYPE_CHECKING, Literal

import aiohttp

from . import parsing
from .exceptions import (
    ZeptrionConnectionError,
    ZeptrionError,
    ZeptrionParseError,
    ZeptrionResponseError,
)
from .models import ChannelUpdate, ConnectionEvent, Event, KeyFunction, Transport

if TYPE_CHECKING:
    from .device import ZeptrionDevice

_LOGGER = logging.getLogger(__name__)

BACKOFF_MIN = 1.0
BACKOFF_MAX = 60.0
CHNOTIFY_TIMEOUT = 45.0  # the device answers after at most 30 s
# After a pushed change, all channels are read once more this many seconds later.
RESYNC_AFTER_CHANGE = 1.5
# After a command sent with this device, all channels are read this many seconds later.
CHECK_AFTER_COMMAND = 2.0
# The WebSocket loop wakes up at least this often to run its timers.
_TICK = 1.0
# A difference found while idle is checked again this many seconds later.
_IDLE_RECHECK = 3.0


class _DisconnectedError(Exception):
    """Internal: the current transport stopped working."""


class EventStream:
    """Async iterator over :class:`~zeptrionair_api.models.Event` objects.

    - ``transport="auto"`` uses the WebSocket ``/zrap/ws``. If the device refuses the WebSocket
      handshake (older firmware), it switches to the ``/zrap/chnotify`` long poll.
    - When a connection is established, a :class:`ConnectionEvent` (``connected=True``) is
      emitted, followed by a :class:`ChannelUpdate` for every channel (fresh ``chscan``), so
      consumers can resynchronise.
    - When the connection is lost, ``ConnectionEvent(connected=False)`` is emitted. With
      ``reconnect=True`` (default), it reconnects with exponential backoff (1 s to 60 s, with
      jitter, or ``backoff_min`` to ``backoff_max``); otherwise the iterator ends.
    - The device sends nothing while idle, so if no frame arrives for ``liveness_interval``
      seconds, all channels are read: this shows that the device is still there, and a value
      that changed without a frame (a WebSocket that stays open but went silent) is emitted
      and the WebSocket reconnected.
    - Shortly after a pushed change (``resync_after_change`` seconds, ``None`` to turn it off),
      all channels are read once more and values that no frame reported are emitted.
    - After a command sent through the same :class:`ZeptrionDevice` (``check_after_command``
      seconds, ``None`` to turn it off), all channels are read as well. A zApp's WebSocket can
      stay open but stop sending frames; if a value changed and no frame arrived since the
      command, the corrected values are emitted and the WebSocket is reconnected.
    - Key events are decoded with ``keys`` (from :meth:`ZeptrionDevice.smartfront`); if not
      given, the Smartfront is read once when the stream starts.
    """

    def __init__(
        self,
        device: ZeptrionDevice,
        *,
        transport: Literal["auto", "websocket", "chnotify"] = "auto",
        keys: Sequence[KeyFunction] | None = None,
        reconnect: bool = True,
        liveness_interval: float = 60.0,
        resync_after_change: float | None = RESYNC_AFTER_CHANGE,
        check_after_command: float | None = CHECK_AFTER_COMMAND,
        backoff_min: float | None = None,
        backoff_max: float | None = None,
    ) -> None:
        self._device = device
        self._mode = transport
        self._keys = keys
        self._reconnect = reconnect
        self._liveness = liveness_interval
        self._resync_delay = resync_after_change
        self._check_delay = check_after_command
        self._check_at: float | None = None
        self._check_frames = 0
        self._frames = 0
        self._backoff_min = backoff_min
        self._backoff_max = backoff_max
        self._tracker = parsing.KeyStateTracker(keys or ())
        self._states: dict[int, int | None] = {}

    def __aiter__(self) -> AsyncIterator[Event]:
        return self._run()

    async def _run(self) -> AsyncGenerator[Event]:
        backoff_min = BACKOFF_MIN if self._backoff_min is None else self._backoff_min
        backoff_max = BACKOFF_MAX if self._backoff_max is None else self._backoff_max
        backoff = backoff_min
        use_websocket = self._mode != "chnotify"
        keys_loaded = self._keys is not None
        while True:
            transport: Transport = "websocket" if use_websocket else "chnotify"
            connected = False
            try:
                if not keys_loaded:
                    keys_loaded = await self._load_keys()
                stream = self._websocket() if use_websocket else self._chnotify()
                async with contextlib.aclosing(stream):
                    async for event in stream:
                        if isinstance(event, ConnectionEvent):
                            connected = True
                            backoff = backoff_min
                        yield event
            except _WebSocketUnsupportedError:
                if self._mode == "websocket":
                    raise ZeptrionConnectionError(
                        f"{self._device.host} does not support the WebSocket"
                    ) from None
                _LOGGER.info("%s: WebSocket not supported, using chnotify", self._device.host)
                use_websocket = False
                continue
            except _DisconnectedError as err:
                if connected:
                    yield ConnectionEvent(False, transport, str(err.__cause__ or err))
                elif not self._reconnect:
                    raise ZeptrionConnectionError(str(err.__cause__ or err)) from err
                _LOGGER.debug("%s: %s stream lost: %s", self._device.host, transport, err)
            if not self._reconnect:
                return
            await asyncio.sleep(backoff * random.uniform(0.8, 1.2))
            backoff = min(backoff_max, backoff * 2)

    async def _load_keys(self) -> bool:
        try:
            smartfront = await self._device.smartfront()
        except ZeptrionError as err:
            raise _DisconnectedError("cannot read Smartfront") from err
        if smartfront is not None:
            self._tracker.set_keys(smartfront.keys)
        return True

    async def _snapshot(self) -> list[ChannelUpdate]:
        try:
            states = await self._device.states()
        except ZeptrionError as err:
            raise _DisconnectedError("cannot read channel states") from err
        self._states = dict(states)
        return [
            ChannelUpdate(channel, value, pushed=False) for channel, value in sorted(states.items())
        ]

    async def _websocket(self) -> AsyncGenerator[Event]:
        device = self._device
        try:
            ws = await device.session.ws_connect(
                device.websocket_url, timeout=aiohttp.ClientWSTimeout(ws_close=5)
            )
        except aiohttp.WSServerHandshakeError as err:
            if err.status in (400, 404, 405, 426, 501):
                raise _WebSocketUnsupportedError from err
            raise _DisconnectedError("WebSocket handshake failed") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            device.use_other_host(device.host)
            raise _DisconnectedError("cannot connect WebSocket") from err

        # Listen for commands from the start, so one sent while the caller is still
        # handling the first events is checked too.
        self._check_at = None
        device.add_command_listener(self._command_sent)
        try:
            self._tracker.reset()
            yield ConnectionEvent(True, "websocket")
            for update in await self._snapshot():
                yield update
            loop = asyncio.get_running_loop()
            resync_at: float | None = None
            idle_since = loop.time()
            while True:
                now = loop.time()
                due = [idle_since + self._liveness]
                if resync_at is not None:
                    due.append(resync_at)
                if self._check_at is not None:
                    due.append(self._check_at)
                # aiohttp reads timeout=0 as "no timeout", so never pass 0
                wait = max(0.01, min(min(due) - now, _TICK))
                try:
                    message = await ws.receive(timeout=wait)
                except TimeoutError:
                    now = loop.time()
                    if self._check_at is not None and now >= self._check_at:
                        self._check_at = None
                        frames_before = self._check_frames
                        updates = await self._resync()
                        for update in updates:
                            yield update
                        if updates and self._frames == frames_before:
                            raise _DisconnectedError(
                                "no frame reported a change after a command"
                            ) from None
                    if resync_at is not None and now >= resync_at:
                        resync_at = None
                        for update in await self._resync():
                            yield update
                    if now >= idle_since + self._liveness:
                        # Read all channels: shows the device is there and catches changes
                        # that a silent WebSocket did not report.
                        if await self._changed_while_idle() and self._check_at is None:
                            # A run may just be ending, with its frame on the way: look again
                            # shortly, as after a command, before calling the stream silent.
                            self._check_at = loop.time() + _IDLE_RECHECK
                            self._check_frames = self._frames
                        idle_since = loop.time()
                    continue
                idle_since = loop.time()
                if message.type == aiohttp.WSMsgType.TEXT:
                    self._frames += 1
                    for event in self._decode(message.data):
                        if isinstance(event, ChannelUpdate) and self._resync_delay is not None:
                            resync_at = loop.time() + self._resync_delay
                        yield event
                elif message.type in (
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSING,
                    aiohttp.WSMsgType.CLOSED,
                    aiohttp.WSMsgType.ERROR,
                ):
                    raise _DisconnectedError(f"WebSocket closed ({message.type.name})")
        finally:
            device.remove_command_listener(self._command_sent)
            await ws.close()

    def _command_sent(self) -> None:
        if self._check_delay is None:
            return
        self._check_at = asyncio.get_running_loop().time() + self._check_delay
        self._check_frames = self._frames

    async def _check_alive(self) -> None:
        try:
            await self._device.rssi()
        except ZeptrionResponseError as err:
            # Some zApps (firmware from 2018) answer /zrap/rssi with HTTP 500 while working
            # normally; an answer at all shows the device is there.
            if err.status != 500:
                raise _DisconnectedError("device stopped answering") from err
        except ZeptrionParseError:
            return
        except ZeptrionError as err:
            raise _DisconnectedError("device stopped answering") from err

    async def _changed_while_idle(self) -> bool:
        """Read all channels; True if a value differs from what the frames reported."""
        try:
            states = await self._device.states()
        except ZeptrionError as err:
            raise _DisconnectedError("device stopped answering") from err
        return any(
            value is not None and self._states.get(channel) != value
            for channel, value in states.items()
        )

    async def _resync(self) -> list[ChannelUpdate]:
        """Read all channels again after a change; report values no frame reported.

        Some zApps (3340-4-B) now and then leave out the ``eid1`` frame of a change.
        """
        try:
            states = await self._device.states()
        except ZeptrionError as err:
            _LOGGER.debug("%s: resync after change failed: %s", self._device.host, err)
            return []
        _LOGGER.debug("%s: resync read %s (known %s)", self._device.host, states, self._states)
        updates = []
        for channel, value in sorted(states.items()):
            if value is not None and self._states.get(channel) != value:
                _LOGGER.debug(
                    "%s: ch%s is %s, but no frame reported it", self._device.host, channel, value
                )
                self._states[channel] = value
                updates.append(ChannelUpdate(channel, value, pushed=False))
        return updates

    def _decode(self, frame: str) -> list[Event]:
        _LOGGER.debug("%s: frame %s", self._device.host, frame)
        try:
            data = parsing.parse_ws_frame(frame)
        except ZeptrionParseError:
            _LOGGER.debug("%s: ignoring frame %r", self._device.host, frame)
            return []
        events: list[Event] = []
        eid1 = data.get("eid1")
        if isinstance(eid1, dict) and "ch" in eid1:
            try:
                channel = int(eid1["ch"])
            except (TypeError, ValueError):
                return []
            value = parsing.parse_value(str(eid1.get("val", "")))
            self._states[channel] = value
            events.append(ChannelUpdate(channel, value))
        eid2 = data.get("eid2")
        if isinstance(eid2, dict) and isinstance(eid2.get("bta"), str):
            _LOGGER.debug("%s: key frame %s", self._device.host, eid2["bta"])
            events.extend(self._tracker.update(eid2["bta"]))
        return events

    async def _chnotify(self) -> AsyncGenerator[Event]:
        yield ConnectionEvent(True, "chnotify")
        for update in await self._snapshot():
            yield update
        while True:
            try:
                body = await self._device.request(
                    "GET", "/zrap/chnotify", timeout=CHNOTIFY_TIMEOUT, limit_concurrency=False
                )
                states = parsing.parse_states(body)
            except ZeptrionParseError as err:
                _LOGGER.debug("%s: bad chnotify answer: %s", self._device.host, err)
                await self._check_alive()
                continue
            except ZeptrionError as err:
                raise _DisconnectedError("chnotify failed") from err
            for channel, value in sorted(states.items()):
                if self._states.get(channel, -2) != value:
                    self._states[channel] = value
                    yield ChannelUpdate(channel, value)


class _WebSocketUnsupportedError(Exception):
    """Internal: the device answered the WebSocket handshake with an error status."""
