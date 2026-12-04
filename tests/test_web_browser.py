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

            await page.wait_for_selector("#controller-config:not(.hidden)", timeout=5000)
            await page.keyboard.down("l")  # L key = A button
            vc = runtime.controller(0)
            for _ in range(50):
                if Button.A in vc.current().buttons:
                    break
                await asyncio.sleep(0.02)
            assert Button.A in vc.current().buttons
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
