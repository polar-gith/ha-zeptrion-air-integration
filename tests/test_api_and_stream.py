"""Tests of the HTTP client and the event stream against the simulated zApp."""

from __future__ import annotations

import asyncio

import aiohttp
import pytest

from custom_components.zeptrion_air.api import (
    ZeptrionAirApiClient,
    ZeptrionAirApiClientCommunicationError,
)
from custom_components.zeptrion_air.smartfront import parse_btfu, parse_sensor_value
from custom_components.zeptrion_air.websocket_listener import ZeptrionAirWebsocketListener


async def _wait_for(predicate, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def test_command_is_sent_once_and_redirect_not_followed(fake_zapp) -> None:
    device, host = fake_zapp
    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session)
        await client.async_channel_open(1)
    assert device.commands == [(1, "open")]
    assert "GET /" not in device.requests  # 302 answer was not followed


async def test_command_not_retried_on_timeout(fake_zapp) -> None:
    device, host = fake_zapp
    device.fail_commands_with_timeout = True
    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session, request_timeout=0.3)
        with pytest.raises(ZeptrionAirApiClientCommunicationError):
            await client.async_channel_move_open(1, 5000)
    assert device.commands == [(1, "move_open_5000")]


async def test_read_retried_on_server_error(fake_zapp) -> None:
    device, host = fake_zapp
    device.http_down = True
    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session, request_timeout=0.2, base_delay=0.01)
        with pytest.raises(ZeptrionAirApiClientCommunicationError):
            await client.async_get_rssi()
    assert device.requests.count("GET /zrap/rssi") == 3


async def test_at_most_two_parallel_requests(fake_zapp) -> None:
    device, host = fake_zapp
    device.command_delay = 0.1
    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session)
        await asyncio.gather(*(client.async_channel_stop(1) for _ in range(6)))
    assert len(device.commands) == 6
    assert device.max_in_flight == 2


async def test_smartfront_info_and_missing_smartfront(fake_zapp) -> None:
    device, host = fake_zapp
    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session)
        info = await client.async_get_smartfront_info()
        assert info["btfu"] == device.btfu
        device.btfu = None
        assert await client.async_get_smartfront_info() is None
        assert await client.async_get_smartfront_sensors() is None


def test_btfu_and_sensor_parsing() -> None:
    keys = parse_btfu("0,0,1000,1000,8501,8602,4501,4602")
    assert [key.kind for key in keys] == [
        "unused", "unused", "smartbutton", "smartbutton", "channel", "channel", "channel", "channel",
    ]
    assert keys[4].channels == (1,) and keys[4].direction == "up"
    assert keys[7].channels == (2,) and keys[7].direction == "down"
    assert parse_btfu("") == ()
    assert parse_sensor_value("35.44C") == 35.44
    assert parse_sensor_value("none") is None


async def test_event_stream_snapshot_updates_and_keys(fake_zapp) -> None:
    device, host = fake_zapp
    device.values = {1: 0, 2: 100}
    updates: list[tuple[int, int, bool]] = []
    keys: list[tuple[int, bool, str | None]] = []
    connection: list[bool] = []

    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session)
        listener = ZeptrionAirWebsocketListener(
            client,
            on_channel_update=lambda ch, val, snap: updates.append((ch, val, snap)),
            on_key_event=lambda ev: keys.append(
                (ev.key, ev.pressed, ev.function.kind if ev.function else None)
            ),
            on_connection=lambda up, err: connection.append(up),
            keys=parse_btfu(device.btfu),
        )
        await listener.start()
        try:
            await _wait_for(lambda: len(updates) >= 2)
            assert connection == [True]
            assert sorted(updates) == [(1, 0, True), (2, 100, True)]

            await device.push({"eid1": {"ch": 1, "val": 100}})
            await _wait_for(lambda: (1, 100, False) in updates)

            await device.press(7)
            await _wait_for(lambda: len(keys) >= 2)
            assert keys == [(7, True, "channel"), (7, False, "channel")]
        finally:
            await listener.stop()


async def test_event_stream_reconnects_and_resyncs(fake_zapp) -> None:
    device, host = fake_zapp
    updates: list[tuple[int, int, bool]] = []
    connection: list[bool] = []

    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session)
        listener = ZeptrionAirWebsocketListener(
            client,
            on_channel_update=lambda ch, val, snap: updates.append((ch, val, snap)),
            on_connection=lambda up, err: connection.append(up),
            backoff_min=0.05,
        )
        await listener.start()
        try:
            await _wait_for(lambda: connection == [True])
            device.values[2] = 100  # changes while the connection is down
            await device.drop_websockets()
            await _wait_for(lambda: connection[-1] is True and len(connection) >= 3)
            assert connection[:3] == [True, False, True]
            await _wait_for(lambda: (2, 100, True) in updates)
            assert device.ws_connects == 2
        finally:
            await listener.stop()


async def test_channels_without_eid1_are_corrected_after_a_change(fake_zapp) -> None:
    """A Smartbutton switching three channels may report only one of them (3340-4-B)."""
    device, host = fake_zapp
    device.values = {1: 100, 2: 100, 3: 100, 4: -1}
    updates: list[tuple[int, int, bool]] = []

    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session)
        listener = ZeptrionAirWebsocketListener(
            client,
            on_channel_update=lambda ch, val, snap: updates.append((ch, val, snap)),
            resync_delay=0.05,
        )
        await listener.start()
        try:
            await _wait_for(lambda: len(updates) >= 3)
            updates.clear()
            device.values.update({1: 0, 2: 0, 3: 0})
            await device.push({"eid1": {"ch": 3, "val": 0}})  # the only frame sent
            await _wait_for(lambda: (1, 0, True) in updates and (2, 0, True) in updates)
            assert (3, 0, False) in updates
            # ch3 was already known, unused ch4 (-1) is never passed on
            assert not any(ch == 3 and snap for ch, _, snap in updates)
            assert not any(ch == 4 for ch, _, _ in updates)
            assert listener.resync_corrections == 2

            # A further change restarts the pause; unchanged channels are not repeated.
            updates.clear()
            device.values[1] = 100
            await device.push({"eid1": {"ch": 1, "val": 100}})
            await asyncio.sleep(0.3)
            assert updates == [(1, 100, False)]
            assert listener.get_stats()["resync_corrections"] == 2
        finally:
            await listener.stop()


async def test_silent_dead_device_is_detected(fake_zapp) -> None:
    """No frames and no HTTP answer: the liveness check drops the connection."""
    device, host = fake_zapp
    connection: list[bool] = []
    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session, request_timeout=0.2, base_delay=0.01)
        listener = ZeptrionAirWebsocketListener(
            client,
            on_channel_update=lambda *args: None,
            on_connection=lambda up, err: connection.append(up),
            liveness_interval=0.3,
            backoff_min=0.05,
        )
        await listener.start()
        try:
            await _wait_for(lambda: connection == [True])
            device.http_down = True
            await _wait_for(lambda: False in connection)
            assert listener.last_error
            device.http_down = False
            await _wait_for(lambda: connection[-1] is True and len(connection) >= 3, timeout=10)
        finally:
            await listener.stop()


async def test_odd_events_and_broken_consumer(fake_zapp) -> None:
    """Unused channels are skipped; a failing consumer does not stop the stream."""
    from custom_components.zeptrion_air.zeptrionair_api import (
        ChannelUpdate,
        ConnectionEvent,
        KeyEvent as LibraryKeyEvent,
    )

    device, host = fake_zapp
    updates: list = []
    keys: list = []

    def on_update(channel, value, snapshot):
        updates.append((channel, value, snapshot))
        if value == 7:
            raise RuntimeError("consumer broken")

    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session)
        listener = ZeptrionAirWebsocketListener(
            client, on_channel_update=on_update, on_key_event=keys.append
        )
        for event in (
            ConnectionEvent(True, "websocket"),
            ChannelUpdate(4, None, pushed=False),  # unused channel
            ChannelUpdate(1, 7),  # the consumer raises
            ChannelUpdate(2, 0),
            ChannelUpdate(3, 100, pushed=False),  # resync correction after a change
            LibraryKeyEvent(9, True, raw="........P"),  # key without known function
            ConnectionEvent(False, "websocket", "gone"),
        ):
            listener._handle(event)
        assert updates == [(1, 7, False), (2, 0, False), (3, 100, True)]
        assert listener.resync_corrections == 1
        assert [(k.key, k.pressed, k.function) for k in keys] == [(9, True, None)]
        assert listener.last_error == "gone"
        assert not listener.connected
        await listener.start()
        await listener.start()  # restart stops the running task first
        assert listener.is_alive()
        await listener.stop()
        assert not listener.is_alive()


async def test_set_brightness_commands(fake_zapp) -> None:
    from unittest.mock import AsyncMock, patch

    device, host = fake_zapp
    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session)
        with patch("custom_components.zeptrion_air.api.asyncio.sleep", AsyncMock()):
            await client.async_channel_set_brightness(2, 0)
            await client.async_channel_set_brightness(2, 300)
            await client.async_channel_set_brightness(2, 128)
    assert device.commands == [(2, "off"), (2, "on"), (2, "on"), (2, "dim_down_2739")]


async def test_ip_address_first_and_host_name_as_fallback(fake_zapp) -> None:
    """Requests go to the last known IP; if it fails, the name takes over (and the other way round)."""
    device, host = fake_zapp
    async with aiohttp.ClientSession() as session:
        # name lookup broken (as with failing mDNS): the IP address works
        client = ZeptrionAirApiClient("zapp-99999999.invalid", session, ip_address=host)
        assert client.address == host
        await client.async_channel_open(1)
        assert client.websocket_url == f"ws://{host}/zrap/ws"

        # the IP address changed: the request goes to the name, even a timed move
        client = ZeptrionAirApiClient(host, session, ip_address="127.0.0.1:1")
        await client.async_channel_move_close(1, 600)
        assert client.address == host
        assert device.commands[-2:] == [(1, "open"), (1, "move_close_600")]

        # neither reachable: one clear error, no endless switching
        client = ZeptrionAirApiClient("zapp-99999999.invalid", session, ip_address="127.0.0.1:1")
        with pytest.raises(ZeptrionAirApiClientCommunicationError):
            await client.async_channel_open(1)
        assert client.address_count == 2

        # request and event stream fail on the same address at once: switched only once
        client = ZeptrionAirApiClient(host, session, ip_address="127.0.0.1:1")
        assert client.use_other_address("first", failed="127.0.0.1:1")
        assert client.use_other_address("second", failed="127.0.0.1:1")
        assert client.address == host

        # IPv6 address gets brackets; same address twice counts once
        client = ZeptrionAirApiClient("::1", session, ip_address="::1")
        assert client.address == "[::1]" and client.address_count == 1


async def test_event_stream_switches_to_the_other_address(fake_zapp) -> None:
    """The event stream reconnects under the other address when one is unreachable."""
    device, host = fake_zapp
    connection: list[bool] = []
    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session, ip_address="127.0.0.1:1")
        listener = ZeptrionAirWebsocketListener(
            client,
            on_channel_update=lambda ch, val, snap: None,
            on_connection=lambda up, err: connection.append(up),
            backoff_min=0.05,
        )
        await listener.start()
        try:
            await _wait_for(lambda: True in connection)
            assert client.address == host
        finally:
            await listener.stop()
