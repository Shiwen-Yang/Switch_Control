"""Browser smoke test: real page in headless Chromium, fake console over Bumble."""
import asyncio
import os
from contextlib import asynccontextmanager

import pytest
from aiohttp.test_utils import TestServer

from nxbt.core import Button
from nxbt.runtime import Runtime
from nxbt.web import create_app

from .fake_radio import FakeRadio, console_config
from .test_switch1_e2e import FakeConsole

playwright = pytest.importorskip("playwright.async_api")

EMU = "AA:BB:CC:00:11:22"
CONSOLE = "98:B6:E9:00:00:01"


async def test_pair_and_press_a_from_the_browser(tmp_path, monkeypatch):
    monkeypatch.setenv("NXBT_HOME", str(tmp_path))
    radio = FakeRadio()
    console_dev = radio.device(console_config(), CONSOLE)
    await console_dev.power_on()

    @asynccontextmanager
    async def opener(cfg, transport):
        dev = radio.device(cfg, EMU)
        await dev.power_on()
        yield dev

    runtime = Runtime("fake", opener=opener)
    server = TestServer(create_app(runtime, token="t0ken"))
    await server.start_server()
    try:
        async with playwright.async_playwright() as p:
            # NXBT_CHROMIUM lets CI/containers use a preinstalled browser.
            exe = os.environ.get("NXBT_CHROMIUM")
            browser = await p.chromium.launch(executable_path=exe) if exe else await p.chromium.launch()
            page = await browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto(str(server.make_url("/?token=t0ken")))
            await page.click("#create-switch1")
            await page.wait_for_selector("#loader:not(.hidden)")
            assert "Change Grip/Order" in await page.inner_text("#pairing-hint")

            # The fake console pairs with the emulated controller.
            await asyncio.sleep(0.2)
            console = FakeConsole(console_dev)
            await console.connect(EMU)
            for sub in ((0x02,), (0x03, 0x30), (0x48, 0x01), (0x30, 0x01)):
                await console.ask(*sub)

            loop = asyncio.get_running_loop()
            t_paired = loop.time()
            await page.wait_for_selector("#controller-config:not(.hidden)", timeout=5000)
            # Pushed state + 300 ms "connected" message; polling took up to ~2 s.
            assert loop.time() - t_paired < 1.0

            # Keyboard input is sent from the key handler, not the next frame.
            vc = runtime.controller(0)
            t0 = loop.time()
            await page.keyboard.down("l")  # L key = A button
            while Button.A not in vc.current().buttons and loop.time() - t0 < 1:
                await asyncio.sleep(0.001)
            assert Button.A in vc.current().buttons
            assert loop.time() - t0 < 0.05, f"{(loop.time() - t0) * 1000:.0f} ms"
            while not console.reports.empty():  # drop the backlog from before the press
                console.reports.get_nowait()
            for _ in range(50):
                r = await console.next_full_report()
                if r[3] & 0x08:
                    break
            assert r[3] & 0x08
            await page.keyboard.up("l")
            assert not errors
            await browser.close()
    finally:
        await runtime.close()
        await server.close()
