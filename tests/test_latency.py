"""Input latency and backpressure behaviour of both profiles (fake radio)."""
import asyncio

import pytest

from nxbt.core import Button, InputState

from .test_switch1_e2e import EMU as EMU1, setup  # noqa: F401  (fixture)
from .test_switch2_e2e import env  # noqa: F401  (fixture)

PRESS_A = InputState(buttons={Button.A})


async def _pair_switch1(console):
    await console.connect(EMU1)
    for sub in ((0x02,), (0x03, 0x30), (0x48, 0x01), (0x30, 0x01)):
        await console.ask(*sub)


async def _pair_switch2(console):
    await console.connect()
    await console.pair_and_encrypt()
    await console.setup_and_subscribe()
    await asyncio.wait_for(console.reports.get(), 2)


def _drain(q):
    while not q.empty():
        q.get_nowait()


async def _worst_press_latency(vc, get_report, is_pressed, trials=5) -> float:
    """Press right after a report went out: the worst case for a fixed cadence."""
    loop = asyncio.get_running_loop()
    worst = 0.0
    for _ in range(trials):
        vc.set_direct_input(InputState())
        await asyncio.sleep(0.05)
        await get_report()  # a report just went out
        t0 = loop.time()
        vc.set_direct_input(PRESS_A)
        while not is_pressed(await get_report()):
            pass
        worst = max(worst, loop.time() - t0)
    return worst


async def test_switch1_press_latency(setup):  # noqa: F811
    profile, vc, console = setup
    await _pair_switch1(console)

    async def get():
        return await console.next_full_report()
    worst = await _worst_press_latency(vc, get, lambda r: r[3] & 0x08)
    # Fixed 15 ms cadence would be ~15 ms here; send-on-change is ~8 ms.
    assert worst < 0.012, f"worst press latency {worst * 1000:.1f} ms"


async def test_switch2_press_latency(env):  # noqa: F811
    profile, vc, console, _ = env
    await _pair_switch2(console)

    async def get():
        return await asyncio.wait_for(console.reports.get(), 2)
    _drain(console.reports)
    worst = await _worst_press_latency(vc, get, lambda r: r[2] & 0x02)
    assert worst < 0.008, f"worst press latency {worst * 1000:.1f} ms"


async def test_switch2_backpressure_skips_input_but_not_replies(env, monkeypatch):  # noqa: F811
    profile, vc, console, _ = env
    await _pair_switch2(console)
    import nxbt.profiles.switch2.server as srv
    monkeypatch.setattr(srv, "link_backlog", lambda *_: 5)
    await asyncio.sleep(0.05)
    _drain(console.reports)
    vc.set_direct_input(PRESS_A)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(console.reports.get(), 0.1)
    # Command replies still flow while input is held back.
    assert (await console.send(0x07, 0x01))[8:] == b"\x00"
    # Radio catches up: the newest state goes out, not a stale one.
    monkeypatch.setattr(srv, "link_backlog", lambda *_: 0)
    r = await asyncio.wait_for(console.reports.get(), 0.5)
    assert r[2] & 0x02


async def test_switch1_backpressure_skips_input(setup, monkeypatch):  # noqa: F811
    profile, vc, console = setup
    await _pair_switch1(console)
    import nxbt.profiles.switch1.server as srv
    monkeypatch.setattr(srv, "link_backlog", lambda *_: 5)
    await asyncio.sleep(0.05)
    _drain(console.reports)
    with pytest.raises(asyncio.TimeoutError):
        await console.next_full_report()  # next_full_report waits 2 s at most
    monkeypatch.setattr(srv, "link_backlog", lambda *_: 0)
    await console.next_full_report()


async def _flood(vc, q, is_full, min_gap):
    await asyncio.sleep(0.05)
    _drain(q)
    loop = asyncio.get_running_loop()
    t_end = loop.time() + 0.2
    toggle = False
    while loop.time() < t_end:
        toggle = not toggle
        vc.set_direct_input(PRESS_A if toggle else InputState())
        await asyncio.sleep(0.001)
    n = 0
    while not q.empty():
        n += bool(is_full(q.get_nowait()))
    assert n <= 0.2 / min_gap + 3, f"{n} reports in 200 ms"
    assert n >= 5


async def test_switch1_flood_guard(setup):  # noqa: F811
    profile, vc, console = setup
    await _pair_switch1(console)
    await _flood(vc, console.reports, lambda pdu: pdu[1] == 0x30, 0.008)


async def test_switch2_flood_guard(env):  # noqa: F811
    profile, vc, console, _ = env
    await _pair_switch2(console)
    await _flood(vc, console.reports, lambda r: True, 0.004)
