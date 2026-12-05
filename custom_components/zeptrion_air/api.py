"""Zeptrion Air API client on diaznet's zeptrionair-api library.

The library (bundled in ``zeptrionair_api/``) does the talking, following its
protocol notes (docs/protocol.md):

* Reads (GET) are retried on timeouts, connection errors and HTTP 5xx.
* Commands (POST) are sent once; a repeatable one (open, close, stop, on, off,
  scenes) once more if the connection dropped before any answer.
* Every request uses a fresh connection; the IP address comes first, the mDNS
  name is the fallback.
* At most ``MAX_PARALLEL_REQUESTS`` requests run against one device at a time.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from collections.abc import Coroutine
from typing import Any, Literal, TypeVar
from urllib.parse import parse_qsl, urlencode

import aiohttp
import xmltodict

from .const import DIMMER_FULL_TRAVEL_MS, MAX_PARALLEL_REQUESTS
from .zeptrionair_api import (
    ZeptrionDevice,
    ZeptrionError,
    ZeptrionNotFoundError,
    ZeptrionParseError,
    ZeptrionResponseError,
    ZeptrionTimeoutError,
)
from .zeptrionair_api.const import REPEATABLE_COMMANDS


_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")


class ZeptrionAirApiClientError(Exception):
    """Exception to indicate a general API error."""


class ZeptrionAirApiClientCommunicationError(
    ZeptrionAirApiClientError,
):
    """Exception to indicate a communication error."""


class ZeptrionAirApiClientNotFoundError(
    ZeptrionAirApiClientCommunicationError,
):
    """The device answered 404 (e.g. no Smartfront fitted)."""


class ZeptrionAirApiClientParseError(ZeptrionAirApiClientError):
    """The device answered, but the answer could not be understood."""


def _url_host(address: str) -> str:
    """Return the address as URL host; an IPv6 address gets brackets."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address  # host name, or host:port
    return f"[{ip}]" if ip.version == 6 else str(ip)


class ZeptrionAirApiClient:
    """Zeptrion Air API client on top of diaznet's zeptrionair-api library.

    The library's ``ZeptrionDevice`` does the talking: both addresses, a fresh
    connection per request, retries of reads and the one safe resend of a
    repeatable command. This class keeps the interface the platforms use.
    """

    def __init__(
        self,
        hostname: str,
        session: aiohttp.ClientSession,
        max_retries: int = 3,
        base_delay: float = 0.5,
        enable_jitter: bool = True,
        request_timeout: float = 10.0,
        max_parallel_requests: int = MAX_PARALLEL_REQUESTS,
        ip_address: str | None = None,
    ) -> None:
        self._hostname = hostname
        # Two ways to reach the zApp: its last known IP address (no name
        # lookup needed) and its mDNS name (follows a changed address).
        addresses: list[str] = []
        for address in (ip_address, hostname):
            if address and _url_host(address) not in addresses:
                addresses.append(_url_host(address))
        self._session = session
        self._request_timeout = request_timeout
        self._device = ZeptrionDevice(
            addresses[0],
            fallback_hosts=addresses[1:],
            session=session,
            request_timeout=request_timeout,
            max_concurrent_requests=max(1, max_parallel_requests),
        )
        self._smartbutton_path: str | None = None

    @property
    def device(self) -> ZeptrionDevice:
        """Return the library device behind this client."""
        return self._device

    @property
    def hostname(self) -> str:
        """Return the host name or IP address of the device."""
        return self._hostname

    @property
    def session(self) -> aiohttp.ClientSession:
        """Return the aiohttp session used for this device."""
        return self._session

    @property
    def address(self) -> str:
        """Return the address requests currently go to (IP address or host name)."""
        return self._device.host

    @property
    def address_count(self) -> int:
        """Return how many addresses are known (IP address and/or host name)."""
        return len(self._device.hosts)

    @property
    def websocket_url(self) -> str:
        """Return the URL of the device's event WebSocket."""
        return self._device.websocket_url

    def use_other_address(self, reason: object, failed: str | None = None) -> bool:
        """Switch to the other address after a connection failure; False if there is none.

        ``failed`` is the address that failed: if another caller (a parallel
        request or the event stream) has switched away from it already, the
        switch is not undone.
        """
        if self.address_count < 2:
            return False
        if failed is not None and self._device.host != failed:
            return True
        old = self._device.host
        self._device.use_other_host(old)
        _LOGGER.info("[%s] %s not reachable (%s), using %s", self._hostname, old, reason, self._device.host)
        return True

    def drop_current_address(self, reason: object) -> bool:
        """Stop using the current address for good (it reaches another device); False if it is the only one."""
        dropped = self._device.host
        if not self._device.drop_host():
            return False
        _LOGGER.warning(
            "[%s] Not using %s any more (%s), using %s", self._hostname, dropped, reason, self._device.host
        )
        return True

    # ------------------------------------------------------------------ core

    async def _request(
        self,
        method: str,
        path: str,
        *,
        data: str | None = None,
        headers: dict[str, str] | None = None,
        retry: bool,
        timeout: float | None = None,
        resend_if_dropped: bool = False,
    ) -> tuple[int, str]:
        """Perform one HTTP request through the library and return (status, body).

        Reads are retried by the library; commands are sent once, and once more
        only if repeatable and the connection dropped before any answer.

        Raises ZeptrionAirApiClientNotFoundError on 404 and
        ZeptrionAirApiClientCommunicationError on any other failure.
        """
        verb: Literal["GET", "POST"] = "GET" if method.lower() == "get" else "POST"
        content_type = (headers or {}).get("Content-Type", "")
        kwargs: dict[str, Any] = {"timeout": timeout, "resend_if_dropped": resend_if_dropped}
        if timeout is not None and timeout > self._request_timeout:
            # A long wait (Smartbutton programming) must not hold a request slot.
            kwargs["limit_concurrency"] = False
        if data is not None and content_type == "application/json":
            kwargs["raw_json"] = data
        elif data is not None:
            kwargs["data"] = dict(parse_qsl(data, keep_blank_values=True))
        try:
            body = await self._device.request(verb, path, **kwargs)
        except ZeptrionNotFoundError as err:
            raise ZeptrionAirApiClientNotFoundError(
                f"{verb} {path} on {self._hostname}: not found (404)"
            ) from err
        except ZeptrionResponseError as err:
            raise ZeptrionAirApiClientCommunicationError(
                f"{verb} {path} on {self._hostname}: HTTP {err.status}"
            ) from err
        except ZeptrionTimeoutError as err:
            raise ZeptrionAirApiClientCommunicationError(
                f"{verb} {path} on {self._hostname}: timeout after {timeout or self._request_timeout:.0f} s"
            ) from err
        except ZeptrionError as err:
            raise ZeptrionAirApiClientCommunicationError(
                f"{verb} {path} on {self._hostname}: {err}"
            ) from err
        return (302 if verb == "POST" else 200), body

    async def _library(self, what: str, call: Coroutine[Any, Any, _T]) -> _T:
        """Await a library call and map its errors to this client's errors."""
        try:
            return await call
        except ZeptrionNotFoundError as err:
            raise ZeptrionAirApiClientNotFoundError(f"{what} on {self._hostname}: not found (404)") from err
        except ZeptrionParseError as err:
            raise ZeptrionAirApiClientParseError(f"{what} on {self._hostname}: {err}") from err
        except ZeptrionResponseError as err:
            raise ZeptrionAirApiClientCommunicationError(
                f"{what} on {self._hostname}: HTTP {err.status}"
            ) from err
        except ZeptrionError as err:
            raise ZeptrionAirApiClientCommunicationError(f"{what} on {self._hostname}: {err}") from err

    @staticmethod
    def _parse_xml(body: str, what: str) -> dict[str, Any]:
        if not body.strip():
            return {}
        try:
            return xmltodict.parse(body)  # type: ignore[no-any-return]
        except Exception as err:  # xmltodict raises expat errors
            raise ZeptrionAirApiClientError(
                f"Failed to parse XML response of {what}: {err}. Response: {body[:200]}"
            ) from err

    async def _api_xml_wrapper(
        self,
        method: str,
        path: str,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Read an XML resource (GET, retried)."""
        _status, body = await self._request(method, path, headers=headers, retry=True)
        return self._parse_xml(body, path)

    async def _api_json_wrapper(self, path: str) -> Any:
        """Read a JSON resource (GET, retried)."""
        _status, body = await self._request("get", path, retry=True)
        try:
            return json.loads(body)
        except ValueError as err:
            raise ZeptrionAirApiClientError(
                f"Failed to parse JSON response of {path}: {err}. Response: {body[:200]}"
            ) from err

    async def _api_post_url_encoded_wrapper(
        self,
        path: str,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        """Send a command (POST, form-encoded, redirect not followed).

        Not retried; only a command that may run twice (see REPEATABLE_COMMANDS)
        is sent once more when the connection dropped before any answer.
        """
        _status, body = await self._request(
            "post",
            path,
            data=urlencode(data),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            retry=False,
            resend_if_dropped=data.get("cmd") in REPEATABLE_COMMANDS,
        )
        if not body.strip():
            return {}
        try:
            return xmltodict.parse(body)  # type: ignore[no-any-return]
        except Exception:  # the 302 answer may carry a small HTML page
            return {"non_xml_response": body}

    async def _api_post_json(self, path: str, payload: Any, *, timeout: float | None = None) -> Any:
        """Send JSON to a /zapi resource (never retried). Returns the parsed answer, if any."""
        _status, body = await self._request(
            "post",
            path,
            data=json.dumps(payload, separators=(",", ":")),
            headers={"Content-Type": "application/json"},
            retry=False,
            timeout=timeout,
        )
        try:
            return json.loads(body) if body.strip() else None
        except ValueError:
            return None

    # ------------------------------------------------------------ device info

    async def async_set_channel_descriptor(
        self, channel: int, *, name: str | None = None, group: str | None = None
    ) -> None:
        """Write name and/or group of a channel (/zrap/chdes/chN), 32 bytes each."""
        data: dict[str, str] = {}
        if name is not None:
            data["name"] = truncate_utf8(name, CHDES_TEXT_BYTES)
        if group is not None:
            data["group"] = truncate_utf8(group, CHDES_TEXT_BYTES)
        if data:
            await self._library(
                "/zrap/chdes", self._device.set_channel_description(channel, **data)
            )

    # ------------------------------------------------------- Smartfront LEDs

    async def async_get_leds(self) -> list[dict[str, Any]]:
        """Read the Smartfront LEDs (/zapi/smartfront/led); [] without Smartfront."""
        try:
            leds = await self._library("/zapi/smartfront/led", self._device.leds())
        except ZeptrionAirApiClientNotFoundError:
            return []
        except ZeptrionAirApiClientParseError:
            return []
        return [
            {"id": led.id, "on": led.on, "rgb": led.rgb, "effect": led.effect, "bg": led.background}
            for led in leds or []
        ]

    async def async_set_led_backgrounds(self, colors: dict[int, str]) -> None:
        """Set the background colour (``bg``, "#rrggbb") of Smartfront LEDs.

        Only ``bg`` is free to use; ``on``, ``rgb`` and ``effects`` belong to the
        zApp's own status display and are never written.
        """
        await self._library("/zapi/smartfront/led", self._device.set_led_backgrounds(colors))

    # -------------------------------------------------- Smartbutton programming

    async def _smartbutton_prefix(self) -> str:
        """The PDF names both /zapi/smartbt/... and /zapi/smartfront/...; probe."""
        if self._smartbutton_path is None:
            for prefix in ("/zapi/smartbt", "/zapi/smartfront"):
                try:
                    await self._api_json_wrapper(f"{prefix}/prgm")
                except ZeptrionAirApiClientNotFoundError:
                    continue
                self._smartbutton_path = prefix
                break
            else:
                raise ZeptrionAirApiClientNotFoundError(
                    f"{self._hostname}: this Smartfront cannot program Smartbuttons"
                )
        return self._smartbutton_path

    async def async_smartbutton_program(
        self, requests: list[dict[str, str]], *, wait_s: int = 60
    ) -> bool:
        """Program the next Smartbutton pressed with HTTP requests (API 5.2).

        1. ``prgm`` {"on": true, "ntm": wait_s}: Smartbuttons blink.
        2. ``prgn`` answers once a button is pressed (``prg`` true) or the time ran out.
        3. ``prgs`` stores the requests on that button.
        Returns False if no Smartbutton was pressed in time.
        """
        prefix = await self._smartbutton_prefix()
        await self._api_post_json(f"{prefix}/prgm", {"on": True, "ntm": int(wait_s)})
        try:
            _status, body = await self._request(
                "get", f"{prefix}/prgn", retry=False, timeout=wait_s + 10
            )
            try:
                pressed = bool(json.loads(body).get("prg"))
            except (ValueError, AttributeError):
                pressed = False
            if not pressed:
                return False
            await self._api_post_json(f"{prefix}/prgs", compact_smartbutton_requests(requests))
            return True
        finally:
            try:
                await self._api_post_json(f"{prefix}/prgm", {"on": False})
            except ZeptrionAirApiClientError:
                pass

    async def async_get_device_identification(self) -> dict[str, Any]:
        """Get the device identification from the API."""
        return await self._api_xml_wrapper(method="get", path="/zrap/id")

    async def async_get_mac(self) -> str | None:
        """Read the MAC address (``/zrap/net/mac``), lower case; None if it cannot be parsed.

        The library never reads ``/zrap/net`` as a whole: in access point mode it
        holds the Wi-Fi password.
        """
        try:
            mac = await self._library("/zrap/net/mac", self._device.mac())
        except ZeptrionAirApiClientParseError as err:
            _LOGGER.debug("Unexpected MAC answer from %s: %s", self._hostname, err)
            return None
        mac = mac.strip().lower()
        return mac if re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", mac) else None

    async def async_get_rssi(self) -> int | None:
        """Read the Wi-Fi signal in dBm.

        Raises ZeptrionAirApiClientCommunicationError if the device does not
        answer; returns None if the answer cannot be parsed.
        """
        try:
            return await self._library("/zrap/rssi", self._device.rssi())
        except ZeptrionAirApiClientParseError as err:
            _LOGGER.debug("Unexpected RSSI answer from %s: %s", self._hostname, err)
            return None

    async def async_get_smartfront_info(self) -> dict[str, Any] | None:
        """Read /zapi/smartfront/id; None if no Smartfront is fitted (404) or the answer is unreadable."""
        try:
            info = await self._library("/zapi/smartfront/id", self._device.smartfront())
        except ZeptrionAirApiClientParseError:
            return None
        if info is None:
            return None
        return {
            "type": info.type,
            "sw": info.sw_version,
            "hw": info.hw_version,
            "sid": info.sid,
            "btfu": info.btfu,
        }

    async def async_get_smartfront_sensors(self) -> dict[str, Any] | None:
        """Read the Smartfront sensors (temperature °C, illuminance, humidity); None without."""
        try:
            values = await self._library("/zapi/smartfront/sensors", self._device.sensors())
        except ZeptrionAirApiClientParseError:
            return None
        if values is None:
            return None
        return {"temp": values.temperature, "lux": values.illuminance, "hum": values.humidity}

    # ---------------------------------------------------------------- channels

    async def async_get_channel_scan_info(self, channel: int) -> dict[str, Any]:
        """Get the scan info for a specific channel."""
        return await self._api_xml_wrapper(
            method="get",
            path=f"/zrap/chscan/ch{channel}",
        )

    async def async_get_all_channels_scan_info(self) -> dict[str, Any]:
        """Get the scan info for all channels."""
        return await self._api_xml_wrapper(
            method="get",
            path="/zrap/chscan",
        )

    async def async_channel_open(self, channel: int) -> dict[str, Any]:
        """Send 'open' command to a channel."""
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": "open"},
        )

    async def async_channel_close(self, channel: int) -> dict[str, Any]:
        """Send 'close' command to a channel."""
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": "close"},
        )

    async def async_channel_stop(self, channel: int) -> dict[str, Any]:
        """Send 'stop' command to a channel."""
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": "stop"},
        )

    async def async_channel_move_open(self, channel: int, time_ms: int) -> dict[str, Any]:
        """Send 'move_open_{time_ms}' command to a channel."""
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": f"move_open_{time_ms}"},
        )

    async def async_channel_move_close(self, channel: int, time_ms: int) -> dict[str, Any]:
        """Send 'move_close_{time_ms}' command to a channel."""
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": f"move_close_{time_ms}"},
        )

    async def async_channel_store_scene(self, channel: int, scene: int) -> dict[str, Any]:
        """Store the channel's current state as scene S1-S4 (``store_s<n>``)."""
        if scene not in (1, 2, 3, 4):
            raise ValueError(f"scene must be 1-4, got {scene}")
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": f"store_s{scene}"},
        )

    async def async_channel_recall_s(self, channel: int, scene: int) -> dict[str, Any]:
        """Recall scene S1-S4 of a channel."""
        result: dict[str, Any] = await getattr(self, f"async_channel_recall_s{int(scene)}")(channel)
        return result

    async def async_channel_recall_s1(self, channel: int) -> dict[str, Any]:
        """Send 'recall_s1' command to a channel."""
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": "recall_s1"},
        )

    async def async_channel_recall_s2(self, channel: int) -> dict[str, Any]:
        """Send 'recall_s2' command to a channel."""
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": "recall_s2"},
        )

    async def async_channel_recall_s3(self, channel: int) -> dict[str, Any]:
        """Send 'recall_s3' command to a channel."""
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": "recall_s3"},
        )

    async def async_channel_recall_s4(self, channel: int) -> dict[str, Any]:
        """Send 'recall_s4' command to a channel."""
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": "recall_s4"},
        )

    async def async_get_channel_descriptions(self) -> dict[str, Any]:
        """Fetch channel descriptions from /zrap/chdes."""
        _LOGGER.debug("Fetching channel descriptions from /zrap/chdes for %s", self._hostname)
        try:
            response_data = await self._api_xml_wrapper(
                method="get",
                path="/zrap/chdes",
            )
            return response_data
        except ZeptrionAirApiClientCommunicationError as e:
            _LOGGER.error("Communication error fetching channel descriptions from %s: %s", self._hostname, e)
            raise
        except ZeptrionAirApiClientError as e:  # Catch other client errors
            _LOGGER.error("API client error fetching channel descriptions from %s: %s", self._hostname, e)
            raise

    async def async_channel_on(self, channel: int) -> dict[str, Any]:
        """Send 'on' command to a channel for light control."""
        _LOGGER.debug("Sending 'on' command to channel %s on %s", channel, self._hostname)
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": "on"},
        )

    async def async_channel_off(self, channel: int) -> dict[str, Any]:
        """Send 'off' command to a channel for light control."""
        _LOGGER.debug("Sending 'off' command to channel %s on %s", channel, self._hostname)
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": "off"},
        )

    async def async_channel_dim_down_for(self, channel: int, time_ms: int) -> dict[str, Any]:
        """Dim light down for a specified time in milliseconds."""
        time_ms = max(100, min(32000, int(time_ms)))
        _LOGGER.debug(
            "Sending 'dim_down_(%s)' command to channel %s on %s", time_ms, channel, self._hostname
        )
        return await self._api_post_url_encoded_wrapper(
            path=f"/zrap/chctrl/ch{channel}",
            data={"cmd": f"dim_down_{time_ms}"},
        )

    async def async_channel_set_brightness(
        self, channel: int, brightness_0_255: int, full_travel_ms: int = DIMMER_FULL_TRAVEL_MS
    ) -> dict[str, Any]:
        """Set brightness using a calibrated press-and-hold strategy."""
        brightness_0_255 = max(0, min(255, int(brightness_0_255)))

        if brightness_0_255 == 0:
            return await self.async_channel_off(channel)

        if brightness_0_255 == 255:
            return await self.async_channel_on(channel)

        dim_down_ms = round((255 - brightness_0_255) / 255 * full_travel_ms)
        dim_down_ms = max(100, min(full_travel_ms, dim_down_ms))

        _LOGGER.debug(
            "Setting brightness on channel %s: HA brightness=%s, dim_down_ms=%s", channel, brightness_0_255, dim_down_ms
        )

        await self.async_channel_on(channel)
        await asyncio.sleep(0.25)
        return await self.async_channel_dim_down_for(channel, dim_down_ms)


CHDES_TEXT_BYTES = 32
SMARTBUTTON_MAX_BYTES = 730  # whole prgs request incl. header, per Feller API 5.2.4
SMARTBUTTON_PAYLOAD_BYTES = 560  # leaves room for the HTTP header


def truncate_utf8(text: str, max_bytes: int) -> str:
    """Cut text to at most max_bytes of UTF-8 without splitting a character."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def compact_smartbutton_requests(requests: list[dict[str, str]]) -> Any:
    """Drop attributes repeated from the previous request (allowed by API 5.2.4).

    A single request is sent as object, several as array. Raises ValueError if
    the result is longer than the zApp accepts.
    """
    compact: list[dict[str, str]] = []
    previous: dict[str, str] = {}
    for request in requests:
        item = {k: v for k, v in request.items() if previous.get(k) != v}
        compact.append(item)
        previous = {**previous, **request}
    payload: Any = compact[0] if len(compact) == 1 else compact
    size = len(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    if size > SMARTBUTTON_PAYLOAD_BYTES:
        raise ValueError(
            f"Smartbutton programme too long ({size} bytes, at most {SMARTBUTTON_PAYLOAD_BYTES})"
        )
    return payload
