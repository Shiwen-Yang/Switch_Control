import asyncio

from nxbt.core import Button, InputState
from nxbt.core.controller import VirtualController


async def test_macro_runs_and_finishes():
    vc = VirtualController()
    seen = []
    mid = vc.queue_macro("A 0.05s\n0.05s\nB 0.05s")
    for _ in range(20):
        seen.append(frozenset(vc.current().buttons))
        await asyncio.sleep(0.01)
    await asyncio.wait_for(vc.wait_for_macro(mid), 1)
    assert frozenset({Button.A}) in seen and frozenset({Button.B}) in seen
    assert vc.current().idle


async def test_direct_input_overrides_macro():
    vc = VirtualController()
    vc.queue_macro("A 0.2s")
    await asyncio.sleep(0.01)
    vc.set_direct_input(InputState(buttons={Button.X}))
    assert vc.current().buttons == {Button.X}


async def test_stop_macro():
    vc = VirtualController()
    mid = vc.queue_macro("A 5s")
    await asyncio.sleep(0.01)
    vc.stop_macro(mid)
    await asyncio.wait_for(vc.wait_for_macro(mid), 1)


async def test_press_helper_and_wait_until_connected():
    from nxbt.core.controller import ConnectionState
    vc = VirtualController()
    seen = []

    async def watch():
        while True:
            seen.append(frozenset(vc.current().buttons))
            await asyncio.sleep(0.01)
    t = asyncio.create_task(watch())
    await vc.press(Button.A, "B", down=0.05, up=0.01)
    t.cancel()
    assert frozenset({Button.A, Button.B}) in seen

    asyncio.get_running_loop().call_later(0.05, vc.set_state, ConnectionState.CONNECTED)
    await vc.wait_until_connected(timeout=1)
    vc.set_state(ConnectionState.CRASHED, error="boom")
    import pytest
    with pytest.raises(RuntimeError, match="boom"):
        await vc.wait_until_connected(timeout=1)
