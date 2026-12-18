"""API client against a zApp that answers nonsense."""

from __future__ import annotations

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.zeptrion_air.api import (
    ZeptrionAirApiClient,
    ZeptrionAirApiClientCommunicationError,
    ZeptrionAirApiClientError,
    ZeptrionAirApiClientNotFoundError,
)


@pytest.fixture
async def odd_zapp(socket_enabled):
    """A zApp with broken answers: XML/JSON that does not parse, missing paths."""
    answers = {
        "/zrap/id": "<id><type>3340-2-B</type></id>",  # no serial number
        "/zrap/rssi": "<rssi><dbm>n/a</dbm></rssi>",
        "/zrap/chdes": "<chdes",
        "/zapi/smartfront/id": "{nope",
        "/zapi/smartfront/led": '{"not": "a list"}',
        "/zrap/chctrl/ch1": "<broken",
        "/zrap/net/mac": "<mac>not-a-mac</mac>",
        "/zapi/smartfront/sensors": "[1, 2]",
        "/zrap/chscan/ch1": "<chscan><ch1><val>-1</val></ch1></chscan>",
    }

    async def handle(request: web.Request) -> web.StreamResponse:
        if request.path in answers:
            if answers[request.path] is None:
                return web.Response(status=500)
            return web.Response(text=answers[request.path])
        raise web.HTTPNotFound()

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handle)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        yield answers, f"127.0.0.1:{server.port}"
    finally:
        await server.close()


async def test_broken_answers(odd_zapp) -> None:
    answers, host = odd_zapp
    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient(host, session, base_delay=0.01)
        with pytest.raises(ZeptrionAirApiClientError):
            await client.async_get_device_identification()
        assert await client.async_get_rssi() is None
        with pytest.raises(ZeptrionAirApiClientError):
            await client.async_get_channel_descriptions()
        assert await client.async_get_leds() == []
        assert await client.async_channel_on(1) == {}  # the answer of a command is not read
        with pytest.raises(ValueError):
            await client.async_channel_store_scene(1, 5)
        with pytest.raises(ZeptrionAirApiClientNotFoundError):
            await client.async_smartbutton_program([{"req": "POST"}], wait_s=1)
        answers["/zapi/smartfront/led"] = ""  # unreadable answers count as no LEDs
        assert await client.async_get_leds() == []
        assert await client.async_get_mac() is None
        assert await client.async_get_smartfront_info() is None
        assert await client.async_get_smartfront_sensors() is None
        assert await client.async_get_channel_scan_info(1) == {"chscan": {"ch1": {"val": "-1"}}}
        answers["/zrap/rssi"] = None  # HTTP 500 below
        with pytest.raises(ZeptrionAirApiClientCommunicationError, match="HTTP 500"):
            await client.async_get_rssi()


async def test_unreachable_channel_descriptions(socket_enabled) -> None:
    async with aiohttp.ClientSession() as session:
        client = ZeptrionAirApiClient("127.0.0.1:1", session, max_retries=1, base_delay=0.01)
        with pytest.raises(ZeptrionAirApiClientCommunicationError):
            await client.async_get_channel_descriptions()


async def test_commands_use_fresh_connections_and_resend_only_when_harmless(socket_enabled) -> None:
    """Connection: close on every request; a dropped connection resends open/scenes, never timed moves."""
    seen: list[tuple[str, str | None]] = []
    drop = {"left": 0}

    async def handle(request: web.Request) -> web.StreamResponse:
        body = await request.text()
        seen.append((body, request.headers.get("Connection")))
        if drop["left"] > 0:
            drop["left"] -= 1
            assert request.transport is not None
            request.transport.close()
            return web.Response(text="")
        return web.Response(text="<ok/>")

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handle)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as session:
            client = ZeptrionAirApiClient(f"127.0.0.1:{server.port}", session, base_delay=0.01)
            await client.async_channel_open(1)
            assert seen[-1] == ("cmd=open", "close")

            drop["left"] = 1
            await client.async_channel_recall_s2(1)
            assert [b for b, _ in seen[-2:]] == ["cmd=recall_s2", "cmd=recall_s2"]

            drop["left"] = 1
            sent = len(seen)
            with pytest.raises(ZeptrionAirApiClientCommunicationError):
                await client.async_channel_move_open(1, 400)
            assert len(seen) == sent + 1  # a timed move is never sent twice

            drop["left"] = 2
            with pytest.raises(ZeptrionAirApiClientCommunicationError):
                await client.async_channel_close(1)  # resent once only
            assert drop["left"] == 0
    finally:
        await server.close()
