"""Bumble GATT server for the native Switch 2 Pro Controller profile."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path

from bumble import gatt
from bumble.att import Attribute
from bumble.core import UUID, PhysicalTransport
from bumble.device import Connection, Device, DeviceConfiguration
from bumble.gatt import Characteristic, CharacteristicValue, Descriptor, Service
from bumble.hci import OwnAddressType

from ...core.controller import ConnectionState, VirtualController
from ...radio import controller_address, link_backlog, state_dir, wait_any
from ..switch1.server import _SkipStats
from .protocol import (Bond, Switch2Protocol, advertising_data, scan_response_data)

logger = logging.getLogger(__name__)

P = Characteristic.Properties
RW = Attribute.READABLE | Attribute.WRITEABLE
CCCD = gatt.GATT_CLIENT_CHARACTERISTIC_CONFIGURATION_DESCRIPTOR

SVC_AUX = UUID("00c5af5d-1964-4e30-8f51-1956f96bd280")
SVC_MAIN = UUID("ab7de9be-89fe-49ad-828f-118f09df7fd0")
DESC_REPORT = UUID("679d5510-5a24-4dee-9557-95df80486ecb")
DESC_RESPONSE = UUID("b746df8c-f358-495b-9cd2-e3bbeda4f979")

# Handles the console expects (documented map, base firmware). Checked at
# start-up so a Bumble change can't silently shift them.
EXPECTED_HANDLES = {
    "common_input": 0x000A, "input": 0x000E, "input_cccd": 0x000F,
    "rumble": 0x0012, "cmd_basic": 0x0014, "cmd": 0x0016, "cmd_large": 0x0018,
    "resp_basic": 0x001A, "resp": 0x001E,
}

DEVICE_NAME = "Pro Controller"
MIN_REPORT_GAP = 0.004  # seconds; the console polls every 5 ms at best
MAX_BACKLOG = 2         # skip an input report if this many packets are queued
# If the console rejects our LTK, flip this to try the other byte order
# (the research leaves it slightly uncertain).
LTK_REVERSED = os.environ.get("NXBT_S2_LTK_REVERSED") == "1"


def device_config(address: str | None = None) -> DeviceConfiguration:
    cfg = DeviceConfiguration()
    cfg.name = DEVICE_NAME
    cfg.le_enabled = True
    cfg.classic_enabled = False
    # Our services must start at handle 0x0001; GAP/GATT go after them.
    cfg.gap_service_enabled = False
    cfg.gatt_service_enabled = False
    if address:
        from bumble.hci import Address
        cfg.address = Address(address)
    return cfg


class BondStore:
    def __init__(self, path: Path | None = None):
        self.path = path or state_dir() / "switch2_bonds.json"

    def load(self) -> dict[str, Bond]:
        try:
            return {k: Bond.from_json(v) for k, v in json.loads(self.path.read_text()).items()}
        except (FileNotFoundError, ValueError, KeyError):
            return {}

    def save(self, key: str, bond: Bond) -> None:
        bonds = self.load()
        bonds[key] = bond
        self.path.write_text(json.dumps({k: v.as_json() for k, v in bonds.items()}, indent=2))

    def find(self, peer: str) -> Bond | None:
        bonds = self.load()
        if peer in bonds:
            return bonds[peer]
        for bond in bonds.values():
            if peer in bond.console_addresses:
                return bond
        return None


class Switch2Profile:
    def __init__(self, device: Device, controller: VirtualController,
                 bonds: BondStore | None = None,
                 own_address_type: OwnAddressType = OwnAddressType.PUBLIC):
        # The console remembers our address, so it must be stable: use the
        # radio's public address. (Tests use RANDOM because Bumble's in-memory
        # link only routes LE traffic by random address.)
        self.own_address_type = own_address_type
        self.device = device
        self.controller = controller
        self.bonds = bonds or BondStore()
        self.protocol = Switch2Protocol(controller_address(device))
        self.connection: Connection | None = None
        self._subscribed = False
        self._encrypted = False
        self._disconnected = asyncio.Event()
        self._build_gatt()
        device.host.long_term_key_provider = self._long_term_key
        device.on(device.EVENT_CONNECTION, self._on_connection)

    # -- GATT database ---------------------------------------------------------
    def _notify_char(self, uuid: str, descriptor_uuid: UUID, readable: bool = False) -> Characteristic:
        """A notify characteristic laid out as CCCD first, then a vendor descriptor."""
        props = P.NOTIFY | (P.READ if readable else 0)
        char = Characteristic(uuid, props, Attribute.READABLE, b"")
        server = self.device.gatt_server
        cccd = Descriptor(CCCD, RW, server.make_descriptor_value(char))
        char.descriptors = [cccd, Descriptor(descriptor_uuid, RW, b"")]
        return char

    def _write_char(self, uuid: str, handler) -> Characteristic:
        return Characteristic(uuid, P.WRITE_WITHOUT_RESPONSE, Attribute.WRITEABLE,
                              CharacteristicValue(write=handler))

    def _build_gatt(self) -> None:
        aux = Service(SVC_AUX, [
            Characteristic("00c5af5d-1964-4e30-8f51-1956f96bd281", P.READ, Attribute.READABLE, b""),
            Characteristic("00c5af5d-1964-4e30-8f51-1956f96bd282", P.WRITE, Attribute.WRITEABLE,
                           CharacteristicValue(write=lambda c, v: None)),
            Characteristic("00c5af5d-1964-4e30-8f51-1956f96bd283", P.READ, Attribute.READABLE, b""),
        ])
        self.common_input = self._notify_char("ab7de9be-89fe-49ad-828f-118f09df7fd2", DESC_REPORT, True)
        self.input = self._notify_char("7492866c-ec3e-4619-8258-32755ffcc0f8", DESC_REPORT, True)
        self.rumble = self._write_char("cc483f51-9258-427d-a939-630c31f72b05", lambda c, v: None)
        self.cmd_basic = self._write_char("649d4ac9-8eb7-4e6c-af44-1ea54fe5f005",
                                          lambda c, v: self._on_command(v, basic=True))
        self.cmd = self._write_char("3dacbc7e-6955-40b5-8eaf-6f9809e8b379",
                                    lambda c, v: self._on_command(v, basic=False))
        self.cmd_large = self._write_char("4147423d-fdae-4df7-a4f7-d23e5df59f8d", lambda c, v: None)
        self.resp_basic = self._notify_char("c765a961-d9d8-4d36-a20a-5315b111836a", DESC_RESPONSE)
        self.resp = self._notify_char("506d9f7d-4278-4e95-a549-326ba77657e0", DESC_RESPONSE)
        unknown = self._notify_char("d3bd69d2-841c-4241-ab15-f86f406d2a80", DESC_RESPONSE)
        fde = self._notify_char("ab7de9be-89fe-49ad-828f-118f09df7fde", DESC_REPORT, True)
        fdf = self._write_char("ab7de9be-89fe-49ad-828f-118f09df7fdf", lambda c, v: None)
        main = Service(SVC_MAIN, [self.common_input, self.input, self.rumble, self.cmd_basic,
                                  self.cmd, self.cmd_large, self.resp_basic, self.resp,
                                  unknown, fde, fdf])
        self.device.add_services([aux, main])
        self.device.add_default_services(add_gap_service=True, add_gatt_service=False)
        self.device.add_service(Service(gatt.GATT_GENERIC_ATTRIBUTE_SERVICE, []))

        handles = {
            "common_input": self.common_input.handle, "input": self.input.handle,
            "input_cccd": self.input.descriptors[0].handle, "rumble": self.rumble.handle,
            "cmd_basic": self.cmd_basic.handle, "cmd": self.cmd.handle,
            "cmd_large": self.cmd_large.handle, "resp_basic": self.resp_basic.handle,
            "resp": self.resp.handle,
        }
        if handles != EXPECTED_HANDLES:
            raise RuntimeError(f"GATT handle layout drifted: {handles}")
        self.input.on(Characteristic.EVENT_SUBSCRIPTION, self._on_input_subscription)

    # -- command channel ---------------------------------------------------------
    def _on_command(self, value: bytes, basic: bool) -> None:
        packet = bytes(value) if basic else self.protocol.strip_rumble_prefix(bytes(value))
        reply = self.protocol.handle_command(packet)
        if self.protocol.new_bond is not None:
            self._store_bond(self.protocol.new_bond)
            self.protocol.new_bond = None
        if self.protocol.player_lights is not None and self._streaming:
            self.controller.set_state(ConnectionState.CONNECTED,
                                      player=_player(self.protocol.player_lights))
        if reply is None or self.connection is None:
            return
        target, data = (self.resp_basic, reply) if basic else (self.resp, bytes(14) + reply)
        asyncio.get_running_loop().create_task(
            self.device.notify_subscriber(self.connection, target, data, force=True))

    def _store_bond(self, bond: Bond) -> None:
        assert self.connection is not None
        peer = self.connection.peer_address.to_string(with_type_qualifier=False)
        if peer not in bond.console_addresses:
            bond.console_addresses.append(peer)
        self.bonds.save(peer, bond)
        logger.info("Paired with console %s", peer)

    async def _long_term_key(self, handle: int, rand: bytes, ediv: int) -> bytes | None:
        conn = self.device.lookup_connection(handle)
        if conn is None:
            return None
        ltk = self.protocol.pending_ltk
        if ltk is None:
            bond = self.bonds.find(conn.peer_address.to_string(with_type_qualifier=False))
            ltk = bond.ltk if bond else None
        if ltk is None:
            logger.warning("Console asked for an LTK but we have no bond")
            return None
        return ltk[::-1] if LTK_REVERSED else ltk

    # -- connection lifecycle ---------------------------------------------------------
    @property
    def _streaming(self) -> bool:
        return self._subscribed and self._encrypted

    def _on_connection(self, connection: Connection) -> None:
        if connection.transport != PhysicalTransport.LE:
            return
        self.connection = connection
        self._subscribed = self._encrypted = False
        self._disconnected.clear()
        connection.on(connection.EVENT_DISCONNECTION, lambda *_: self._disconnected.set())
        connection.on(connection.EVENT_CONNECTION_ENCRYPTION_CHANGE, self._on_encryption)
        connection.on(connection.EVENT_CONNECTION_PARAMETERS_UPDATE,
                      lambda *_: logger.info("Connection interval now %.2f ms",
                                             connection.parameters.connection_interval))
        peer = connection.peer_address.to_string(with_type_qualifier=False)
        self.controller.set_state(ConnectionState.CONNECTING, console=peer)
        logger.info("Console %s connected (interval %.2f ms)", peer,
                    connection.parameters.connection_interval)

    def _on_encryption(self, *_args) -> None:
        self._encrypted = bool(self.connection and self.connection.is_encrypted)
        logger.info("Link encrypted: %s", self._encrypted)

    def _on_input_subscription(self, _bearer, notify: bool, indicate: bool) -> None:
        self._subscribed = bool(notify or indicate)

    async def run(self, reconnect: bool = False, wake: bool = False) -> None:
        """Advertise, serve one console at a time, stream input; repeat."""
        while True:
            self.protocol = Switch2Protocol(controller_address(self.device),
                                            self.protocol.flash,
                                            self.protocol.left_cal, self.protocol.right_cal)
            await self._advertise(reconnect or wake, wake)
            while self.connection is None or self._disconnected.is_set():
                await asyncio.sleep(0.01)
            await self.device.stop_advertising()
            await self._stream()
            self.connection = None
            reconnect = True
            wake = False

    async def _advertise(self, reconnect: bool, wake: bool) -> None:
        console = None
        if reconnect:
            bonds = self.bonds.load()
            if bonds:
                first = next(iter(bonds.values()))
                console = bytes(int(x, 16) for x in first.console_addresses[0].split(":"))
        state = ConnectionState.RECONNECTING if console else ConnectionState.CONNECTING
        self.controller.set_state(state)
        logger.info("Advertising as Pro Controller 2 (%s)",
                    "reconnect/wake" if console else "press 'Pair' on the console's Controllers screen")
        await self.device.start_advertising(
            own_address_type=self.own_address_type,
            advertising_data=advertising_data(console, wake),
            scan_response_data=scan_response_data(DEVICE_NAME),
            advertising_interval_min=20, advertising_interval_max=30,
        )

    async def _stream(self) -> None:
        loop = asyncio.get_running_loop()
        changed = self.controller.input_changed
        stats = _SkipStats()
        announced = False
        last_sent = 0.0
        while not self._disconnected.is_set():
            conn = self.connection
            interval = max(MIN_REPORT_GAP, conn.parameters.connection_interval / 1000) if conn else 0.015
            if not self._streaming:
                await wait_any(self._disconnected, timeout=interval)
                continue
            if not announced:
                announced = True
                self.controller.set_state(
                    ConnectionState.CONNECTED,
                    player=_player(self.protocol.player_lights or 0x01))
            if link_backlog(self.device, conn) >= MAX_BACKLOG:
                stats.skip(loop.time())  # radio is behind: drop, newest state goes next
            else:
                changed.clear()
                report = self.protocol.input_report(self.controller.current())
                try:
                    await self.device.notify_subscriber(conn, self.input, report)
                except Exception as e:  # noqa: BLE001
                    logger.debug("notify failed: %s", e)
                last_sent = loop.time()
            # Keep-alive at the connection interval; on input change send
            # early, but never faster than MIN_REPORT_GAP.
            await wait_any(self._disconnected, timeout=last_sent + MIN_REPORT_GAP - loop.time())
            await wait_any(self._disconnected, changed, timeout=last_sent + interval - loop.time())
        logger.info("Console disconnected")


def _player(lights: int) -> int:
    from ..switch1.protocol import player_from_lights
    return player_from_lights(lights)
