"""Webapp over a real HTTP/Socket.IO stack, with an in-memory radio."""
import asyncio
import json
from contextlib import asynccontextmanager

import aiohttp
import pytest
import socketio
from aiohttp.test_utils import TestServer

from nxbt.core import Button
from nxbt.core.controller import ConnectionState
from nxbt.runtime import Runtime
from nxbt.web import create_app

from .fake_radio import FakeRadio


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("NXBT_HOME", str(tmp_path))
    radio = FakeRadio()

    @asynccontextmanager
    async def opener(cfg, transport):
        dev = radio.device(cfg, "AA:BB:CC:00:11:22")
        await dev.power_on()
        yield dev

    from bumble.hci import OwnAddressType
    return Runtime("fake", opener=opener,
                   profile_kwargs={"switch2": {"own_address_type": OwnAddressType.RANDOM}})


@asynccontextmanager
async def running(app):
    server = TestServer(app)
    await server.start_server()
    try:
        yield server
    finally:
        await server.close()


async def client_for(server, token=None):
    c = socketio.AsyncClient()
    events: asyncio.Queue = asyncio.Queue()
    for name in ("state", "create_pro_controller", "error"):
        c.on(name, (lambda n: lambda data: events.put_nowait((n, data)))(name))
    await c.connect(str(server.make_url("/")), auth={"token": token} if token else None,
                    transports=["websocket"])
    return c, events


async def next_event(events, name):
    while True:
        n, data = await asyncio.wait_for(events.get(), 3)
        if n == name:
            return data


@pytest.mark.parametrize("console", ["switch1", "switch2"])
async def test_create_input_macro_shutdown(runtime, console):
    async with running(create_app(runtime)) as server:
        c, events = await client_for(server)
        await c.emit("web_create_pro_controller", console)
        index = await next_event(events, "create_pro_controller")
        # State is pushed on change; no polling needed.
        while True:
            state = await next_event(events, "state")
            if state.get(str(index), {}).get("state") == "connecting":
                break
        assert state[str(index)]["console"] == console
        await c.emit("state")  # polling still works
        assert str(index) in await next_event(events, "state")

        # Native arrays (current page) and JSON strings (0.x clients) both work.
        await c.emit("input", [index, {"A": True, "C": True, "LS_PRESS": True}])
        await asyncio.sleep(0.05)
        assert runtime.controller(index).current().buttons == {Button.A, Button.C, Button.L_STICK_PRESS}
        await c.emit("input", json.dumps([index, {"B": True}]))
        await asyncio.sleep(0.05)
        assert runtime.controller(index).current().buttons == {Button.B}

        await c.emit("macro", [index, "NOT_A_BUTTON 0.1s"])
        assert "Macro error" in await next_event(events, "error")

        # Only one controller per radio
        await c.emit("web_create_pro_controller", console)
        assert "already running" in await next_event(events, "error")

        await c.emit("shutdown", index)
        while await next_event(events, "state") != {}:
            pass
        assert runtime.state() == {}
        await c.disconnect()


async def test_closing_the_page_stops_the_controller(runtime):
    async with running(create_app(runtime)) as server:
        c, events = await client_for(server)
        await c.emit("web_create_pro_controller", "switch1")
        await next_event(events, "create_pro_controller")
        await c.disconnect()
        await asyncio.sleep(0.1)
        assert runtime.state() == {}


async def test_token_required(runtime):
    async with running(create_app(runtime, token="s3cret")) as server:
        async with aiohttp.ClientSession() as http:
            r = await http.get(server.make_url("/"))
            assert r.status == 401
            r = await http.get(server.make_url("/?token=s3cret"))
            assert r.status == 200 and "Choose your console" in await r.text()
        with pytest.raises(socketio.exceptions.ConnectionError):
            await client_for(server, token="wrong")
        c, _ = await client_for(server, token="s3cret")
        await c.disconnect()


async def test_crash_is_reported(tmp_path):
    @asynccontextmanager
    async def broken(cfg, transport):
        raise OSError("No such HCI device: hci0")
        yield

    rt = Runtime("hci-socket:0", opener=broken)
    index = await rt.create("switch2")
    await asyncio.sleep(0.05)
    st = rt.state()[str(index)]
    assert st["state"] == ConnectionState.CRASHED.value
    assert "No such HCI device" in st["errors"]
