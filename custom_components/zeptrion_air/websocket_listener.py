"""Event stream of one zApp, on the library's ``EventStream``.

The library (zeptrionair-api, bundled in ``zeptrionair_api/``) keeps the
connection: WebSocket ``/zrap/ws`` (``chnotify`` long poll on firmware without
it), a liveness check after ``liveness_interval`` seconds without a frame, all
channels read after every (re)connect and once more shortly after a pushed
change (some zApps leave out a change frame), reconnects with backoff, and the
switch to the other address when one cannot be reached.

This class runs that stream in a background task and reports through
callbacks, as the platforms expect: channel values (with ``snapshot`` true for
values read rather than pushed), key presses with their decoded function, and
connection changes. It does not depend on Home Assistant.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine, Iterable
from typing import Any

from .api import ZeptrionAirApiClient
from .const import (
    LIVENESS_INTERVAL_S,
    RECONNECT_BACKOFF_MAX_S,
    RECONNECT_BACKOFF_MIN_S,
    RESYNC_AFTER_CHANGE_S,
)
from .smartfront import KeyEvent, KeyFunction
from .zeptrionair_api import ChannelUpdate, ConnectionEvent
from .zeptrionair_api import KeyEvent as LibraryKeyEvent

_LOGGER = logging.getLogger(__name__)

ChannelCallback = Callable[[int, int, bool], None]
KeyCallback = Callable[[KeyEvent], None]
ConnectionCallback = Callable[[bool, str | None], None]


class ZeptrionAirWebsocketListener:
    """Keeps the event stream of one zApp running."""

    def __init__(
        self,
        client: ZeptrionAirApiClient,
        *,
        on_channel_update: ChannelCallback,
        on_key_event: KeyCallback | None = None,
        on_connection: ConnectionCallback | None = None,
        keys: Iterable[KeyFunction] = (),
        liveness_interval: float = LIVENESS_INTERVAL_S,
        backoff_min: float = RECONNECT_BACKOFF_MIN_S,
        backoff_max: float = RECONNECT_BACKOFF_MAX_S,
        resync_delay: float = RESYNC_AFTER_CHANGE_S,
        create_task: Callable[[Coroutine[Any, Any, None]], asyncio.Task[None]] | None = None,
    ) -> None:
        self._client = client
        self._hostname = client.hostname
        self._on_channel_update = on_channel_update
        self._on_key_event = on_key_event
        self._on_connection = on_connection
        self._functions: dict[int, KeyFunction] = {}
        self.set_keys(keys)
        self._liveness = liveness_interval
        self._backoff_min = backoff_min
        self._backoff_max = backoff_max
        self._resync_delay = resync_delay
        self._create_task = create_task or asyncio.create_task
        self._task: asyncio.Task[None] | None = None
        self._changed_since_connect = False

        # Statistics for diagnostics
        self.connected = False
        self.connected_since: float | None = None
        self.last_message_time: float | None = None
        self.messages_received = 0
        self.connects = 0
        self.resync_corrections = 0
        self.last_error: str | None = None

    # ------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        """Start (or restart) the background task."""
        if self._task and not self._task.done():
            await self.stop()
        self._task = self._create_task(self._run())

    async def stop(self) -> None:
        """Stop the background task and close the connection."""
        task, self._task = self._task, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as err:  # pragma: no cover - defensive
                _LOGGER.debug("[%s] Listener task ended with %s", self._hostname, err)
        self.connected = False

    def is_alive(self) -> bool:
        """True while the background task runs (connected or reconnecting)."""
        return self._task is not None and not self._task.done()

    def set_keys(self, keys: Iterable[KeyFunction]) -> None:
        """Set the Smartfront key functions used to decode key events."""
        self._functions = {function.key: function for function in keys}

    def get_stats(self) -> dict[str, Any]:
        """Connection statistics for diagnostics."""
        return {
            "connected": self.connected,
            "connected_since": self.connected_since,
            "last_message_time": self.last_message_time,
            "messages_received": self.messages_received,
            "connects": self.connects,
            "resync_corrections": self.resync_corrections,
            "last_error": self.last_error,
            "task_running": self.is_alive(),
        }

    # ------------------------------------------------------------------ loop

    async def _run(self) -> None:
        while True:
            stream = self._client.device.events(
                keys=(),  # decoded here, with the functions the integration read
                liveness_interval=self._liveness,
                resync_after_change=self._resync_delay,
                backoff_min=self._backoff_min,
                backoff_max=self._backoff_max,
            )
            try:
                async for event in stream:
                    self._handle(event)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # never let the task die
                _LOGGER.exception("[%s] Unexpected error in event stream", self._hostname)
                self._set_disconnected(f"{type(err).__name__}: {err}")
            finally:
                await stream.aclose()  # type: ignore[attr-defined]
            await asyncio.sleep(self._backoff_min)

    def _handle(self, event: object) -> None:
        if isinstance(event, ConnectionEvent):
            if event.connected:
                self.connects += 1
                self.connected = True
                self.connected_since = time.time()
                self._changed_since_connect = False
                self._notify_connection(True, None)
            else:
                self._set_disconnected(event.error or "connection closed")
        elif isinstance(event, ChannelUpdate):
            if event.value is None:
                return  # unused channel (-1)
            if event.pushed:
                self._count_message()
                self._changed_since_connect = True
            elif self._changed_since_connect:
                _LOGGER.debug(
                    "[%s] ch%s is %s, but no frame reported it; correcting",
                    self._hostname, event.channel, event.value,
                )
                self.resync_corrections += 1
            self._safe_call(self._on_channel_update, event.channel, event.value, not event.pushed)
        elif isinstance(event, LibraryKeyEvent):
            self._count_message()
            if self._on_key_event is not None:
                self._safe_call(
                    self._on_key_event,
                    KeyEvent(
                        key=event.key,
                        pressed=event.pressed,
                        function=self._functions.get(event.key),
                        raw=event.raw,
                    ),
                )

    def _count_message(self) -> None:
        self.messages_received += 1
        self.last_message_time = time.time()

    def _set_disconnected(self, error: str) -> None:
        self.connected = False
        self.last_error = error
        self._notify_connection(False, error)

    # -------------------------------------------------------------- helpers

    def _notify_connection(self, connected: bool, error: str | None) -> None:
        if self._on_connection is not None:
            self._safe_call(self._on_connection, connected, error)

    def _safe_call(self, callback: Callable[..., None], *args: Any) -> None:
        try:
            callback(*args)
        except Exception:  # a broken consumer must not stop the stream
            _LOGGER.exception("[%s] Error in event stream consumer", self._hostname)
