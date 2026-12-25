"""Native Switch 2 profile against a scripted fake console (BLE central)."""
import asyncio

import pytest
from bumble.core import PhysicalTransport
from bumble.device import DeviceConfiguration, Peer
from bumble.hci import Address, OwnAddressType
from bumble.keys import PairingKeys

from nxbt.core import Button, InputState
from nxbt.core.controller import ConnectionState, VirtualController
from nxbt.profiles.switch2.server import BondStore, Switch2Profile, device_config

from .fake_radio import FakeRadio
from .test_switch2_protocol import A1, A2, B2, LTK

EMU = "F4:12:FA:5A:85:92"
CONSOLE = "48:F1:EB:3A:EB:81"
RUMBLE = bytes(33)


def cmd(c, sub, data=b""):
    return bytes((c, 0x91, 0x01, sub, 0x00, len(data), 0x00, 0x00)) + data


class FakeConsole:
    def __init__(self, device):
        self.device = device
        self.responses: asyncio.Queue[bytes] = asyncio.Queue()
        self.reports: asyncio.Queue[bytes] = asyncio.Queue()

    async def connect(self):
        # Bumble's LocalLink routes LE traffic by random address only.
        self.conn = await self.device.connect(Address(EMU, Address.RANDOM_DEVICE_ADDRESS),
                                              transport=PhysicalTransport.LE,
                                              own_address_type=OwnAddressType.RANDOM)
        self.peer = Peer(self.conn)
        await self.peer.request_mtu(517)  # the console negotiates a large MTU
        await self.peer.discover_services()
        await self.peer.discover_characteristics()
        by_uuid = {str(c.uuid).lower(): c for s in self.peer.services for c in s.characteristics}
        self.cmd_char = by_uuid["3dacbc7e-6955-40b5-8eaf-6f9809e8b379"]
        self.resp_char = by_uuid["506d9f7d-4278-4e95-a549-326ba77657e0"]
        self.input_char = by_uuid["7492866c-ec3e-4619-8258-32755ffcc0f8"]
        assert (self.cmd_char.handle, self.resp_char.handle, self.input_char.handle) == (0x16, 0x1E, 0x0E)
        await self.peer.discover_descriptors(self.resp_char)
        await self.peer.discover_descriptors(self.input_char)
        await self.resp_char.subscribe(self.responses.put_nowait)

    async def send(self, c, sub, data=b"") -> bytes:
        await self.cmd_char.write_value(RUMBLE + cmd(c, sub, data))
        reply = await asyncio.wait_for(self.responses.get(), 2)
        assert reply[:14] == bytes(14)
        reply = reply[14:]
        assert reply[0] == c and reply[1] == 0x01 and reply[3] == sub
        return reply

    async def pair_and_encrypt(self):
        await self.send(0x07, 0x01)
        await self.send(0x02, 0x04, bytes((0x40, 0x7E, 0, 0)) + (0x13000).to_bytes(4, "little"))
        await self.send(0x16, 0x01)
        await self.send(0x15, 0x01, bytes.fromhex("000281eb3aebf14880eb3aebf148"))
        await self.send(0x15, 0x04, b"\x00" + A1)
        b2 = await self.send(0x15, 0x02, b"\x00" + A2)
        assert b2[9:] == B2
        await self.send(0x15, 0x03, b"\x00")
        await self.encrypt(LTK)

    async def encrypt(self, ltk):
        from bumble.keys import PairingKeys
        await self.device.keystore.update(str(self.conn.peer_address),
                                          PairingKeys(ltk=PairingKeys.Key(value=ltk)))
        await self.conn.encrypt()

    async def setup_and_subscribe(self):
        await self.send(0x0A, 0x02, bytes((3, 0, 0, 0)))
        await self.send(0x09, 0x07, bytes((0x01,) + (0,) * 7))
        await self.send(0x0C, 0x02, bytes((0x2F, 0, 0, 0)))
        await self.send(0x0C, 0x04, bytes((0x2F, 0, 0, 0)))
        await self.input_char.subscribe(self.reports.put_nowait)


@pytest.fixture
async def env(tmp_path):
    radio = FakeRadio()
    emu = radio.device(device_config(), EMU)
    cfg = DeviceConfiguration()
    cfg.name = "Switch 2"
    con = radio.device(cfg, CONSOLE)
    from bumble.keys import MemoryKeyStore
    con.keystore = MemoryKeyStore()
    await emu.power_on()
    await con.power_on()
    vc = VirtualController()
    bonds = BondStore(tmp_path / "bonds.json")
    profile = Switch2Profile(emu, vc, bonds, own_address_type=OwnAddressType.RANDOM)
    task = asyncio.create_task(profile.run())
    await asyncio.sleep(0.05)
    yield profile, vc, FakeConsole(con), bonds
    task.cancel()


async def test_pair_encrypt_and_stream(env):
    profile, vc, console, bonds = env
    assert vc.status.state == ConnectionState.CONNECTING
    await console.connect()
    await console.pair_and_encrypt()
    assert bonds.find(CONSOLE).ltk == LTK
    await console.setup_and_subscribe()

    first = await asyncio.wait_for(console.reports.get(), 2)
    assert len(first) == 63 and first[0x0B] == 0x38
    await asyncio.sleep(0.05)
    assert vc.status.state == ConnectionState.CONNECTED and vc.status.player == 1

    vc.set_direct_input(InputState(buttons={Button.A, Button.C}))
    for _ in range(20):
        r = await asyncio.wait_for(console.reports.get(), 2)
        if r[2] == 0x02:
            break
    assert r[2] == 0x02 and r[4] == 0x10


async def test_no_stream_before_encryption(env):
    profile, vc, console, bonds = env
    await console.connect()
    await console.input_char.subscribe(console.reports.put_nowait)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(console.reports.get(), 0.2)


async def test_reconnect_uses_stored_ltk(env):
    profile, vc, console, bonds = env
    await console.connect()
    await console.pair_and_encrypt()
    await console.conn.disconnect()
    await asyncio.sleep(0.1)
    assert vc.status.state == ConnectionState.RECONNECTING
    # Fresh connection: no 0x15 exchange, the console goes straight to encryption.
    await console.connect()
    await console.encrypt(LTK)
    await console.setup_and_subscribe()
    r = await asyncio.wait_for(console.reports.get(), 2)
    assert len(r) == 63


async def test_wrong_ltk_is_rejected(env):
    profile, vc, console, bonds = env
    await console.connect()
    with pytest.raises(Exception):
        await console.encrypt(bytes(16))
