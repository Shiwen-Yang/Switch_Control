"""Run the Switch 1 profile against a scripted fake console over Bumble."""
import asyncio

import pytest
from bumble import hid
from bumble.core import PhysicalTransport

from nxbt.core import Button, InputState
from nxbt.core.controller import ConnectionState, VirtualController
from nxbt.profiles.switch1.server import ConsoleMemory, Switch1Profile, device_config

from .fake_radio import FakeRadio, console_config

EMU = "AA:BB:CC:00:11:22"
CONSOLE = "98:B6:E9:00:00:01"


def subcommand(*b: int) -> bytes:
    # HIDP DATA|OUTPUT header + report 0x01 + counter + 8 rumble bytes + subcommand
    return bytes([0xA2, 0x01, 0x00] + [0] * 8 + list(b) + [0] * (38 - len(b)))


class FakeConsole:
    def __init__(self, device):
        self.device = device
        self.host = hid.Host(device)
        self.reports: asyncio.Queue[bytes] = asyncio.Queue()
        self.host.on(hid.HID.EVENT_INTERRUPT_DATA, self.reports.put_nowait)

    async def connect(self, address: str):
        conn = await self.device.connect(address, transport=PhysicalTransport.BR_EDR)
        self.host.connection = conn
        await self.host.connect_control_channel()
        await self.host.connect_interrupt_channel()

    async def ask(self, *sub: int) -> bytes:
        self.host.send_pdu_on_intr(subcommand(*sub))
        while True:
            pdu = await asyncio.wait_for(self.reports.get(), 2)
            if pdu[1] == 0x21 and pdu[15] == sub[0]:
                return pdu[1:]

    async def next_full_report(self) -> bytes:
        while True:
            pdu = await asyncio.wait_for(self.reports.get(), 2)
            if pdu[1] == 0x30:
                return pdu[1:]


@pytest.fixture
async def setup(tmp_path):
    radio = FakeRadio()
    emu_dev = radio.device(device_config(), EMU)
    con_dev = radio.device(console_config(), CONSOLE)
    await emu_dev.power_on()
    await con_dev.power_on()
    vc = VirtualController()
    profile = Switch1Profile(emu_dev, vc, memory=ConsoleMemory(tmp_path / "consoles.json"))
    task = asyncio.create_task(profile.run())
    console = FakeConsole(con_dev)
    yield profile, vc, console
    task.cancel()


async def test_pair_and_stream_inputs(setup):
    profile, vc, console = setup
    await asyncio.sleep(0.05)
    assert vc.status.state == ConnectionState.CONNECTING
    await console.connect(EMU)

    info = await console.ask(0x02)
    assert info[14] == 0x02 and info[17] == 0x03       # device info, Pro Controller
    assert info[19:25] == bytes.fromhex("AABBCC001122")  # our address
    await console.ask(0x03, 0x30)
    await console.ask(0x48, 0x01)
    await console.ask(0x30, 0x01)
    await asyncio.sleep(0.05)
    assert vc.status.state == ConnectionState.CONNECTED
    assert vc.status.player == 1
    assert vc.status.console == CONSOLE

    vc.set_direct_input(InputState(buttons={Button.A, Button.HOME}, lx=1.0))
    for _ in range(10):
        r = await console.next_full_report()
        if r[3] == 0x08:
            break
    assert r[3] == 0x08 and r[4] == 0x10      # A, HOME
    assert ConsoleMemory(profile.memory.path).load() == [CONSOLE]


async def test_full_reports_at_15ms_after_pairing(setup):
    profile, vc, console = setup
    await console.connect(EMU)
    for sub in ((0x02,), (0x03, 0x30), (0x48, 0x01), (0x30, 0x01)):
        await console.ask(*sub)
    loop = asyncio.get_running_loop()
    await console.next_full_report()
    t0 = loop.time()
    for _ in range(20):
        await console.next_full_report()
    per_report = (loop.time() - t0) / 20
    assert 0.010 < per_report < 0.030


async def test_disconnect_then_reconnect_by_paging(setup):
    profile, vc, console = setup
    await console.connect(EMU)
    for sub in ((0x02,), (0x03, 0x30), (0x48, 0x01), (0x30, 0x01)):
        await console.ask(*sub)
    assert vc.status.state == ConnectionState.CONNECTED
    await console.host.connection.disconnect()
    await asyncio.sleep(0.05)
    assert vc.status.state != ConnectionState.CONNECTED

    async def console_setup_on_reconnect():
        # A real console re-runs its setup sequence after we page it.
        while console.host.l2cap_intr_channel is None:
            await asyncio.sleep(0.01)
        for sub in ((0x02,), (0x03, 0x30), (0x48, 0x01), (0x30, 0x02)):
            await console.ask(*sub)
    await asyncio.wait_for(console_setup_on_reconnect(), 10)
    # The profile pages the console back; the fake console accepts.
    for _ in range(100):
        await asyncio.sleep(0.05)
        if vc.status.state == ConnectionState.CONNECTED:
            break
    assert vc.status.state == ConnectionState.CONNECTED and vc.status.player == 2
