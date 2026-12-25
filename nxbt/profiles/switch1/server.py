"""Bluetooth Classic HID server for the Switch 1 profile (Bumble)."""
from __future__ import annotations

import asyncio
import json
import logging
import xml.etree.ElementTree as ET
from pathlib import Path

from bumble import hid, sdp
from bumble.core import UUID, PhysicalTransport
from bumble.device import Connection, Device, DeviceConfiguration

from ...core.controller import ConnectionState, VirtualController
from ...radio import controller_address, link_backlog, state_dir, wait_any
from .protocol import ControllerType, Switch1Protocol

logger = logging.getLogger(__name__)

SDP_RECORD_HANDLE = 0x00010001
CLASS_OF_DEVICE = 0x002508  # Peripheral / Gamepad
DEVICE_NAMES = {
    ControllerType.PRO_CONTROLLER: "Pro Controller",
    ControllerType.JOYCON_L: "Joy-Con (L)",
    ControllerType.JOYCON_R: "Joy-Con (R)",
}

# Report pacing (seconds)
PRE_PAIR_INTERVAL = 1.0      # before the console says anything
PAIRING_INTERVAL = 1 / 15    # console answers slowly while setting us up
REPORT_INTERVAL = 0.015      # a real Pro Controller sends 0x30 every 15 ms
MIN_REPORT_GAP = 0.008       # on input change, send early but not above ~125 Hz
MAX_BACKLOG = 2              # skip an input report if this many packets are queued


class _SkipStats:
    """Counts reports dropped for backpressure; logs once a second."""

    def __init__(self):
        self.count = 0
        self.since = None

    def skip(self, now: float) -> None:
        self.count += 1
        if self.since is None:
            self.since = now
        elif now - self.since >= 1.0:
            logger.debug("Radio backlog: skipped %d input reports in %.1f s",
                         self.count, now - self.since)
            self.count, self.since = 0, None


def load_sdp_record(path: Path | None = None) -> list[sdp.ServiceAttribute]:
    """Translate the BlueZ-style SDP XML record into Bumble attributes."""
    path = path or Path(__file__).with_name("sdp_record.xml")

    def element(node: ET.Element) -> sdp.DataElement:
        value = node.get("value", "")
        if node.tag == "sequence":
            return sdp.DataElement.sequence([element(c) for c in node])
        if node.tag == "uuid":
            return sdp.DataElement.uuid(UUID.from_16_bits(int(value, 16)))
        if node.tag == "uint8":
            return sdp.DataElement.unsigned_integer_8(int(value, 16))
        if node.tag == "uint16":
            return sdp.DataElement.unsigned_integer_16(int(value, 16))
        if node.tag == "boolean":
            return sdp.DataElement.boolean(value == "true")
        if node.tag == "text":
            data = bytes.fromhex(value) if node.get("encoding") == "hex" else value.encode()
            return sdp.DataElement.text_string(data)
        raise ValueError(f"Unsupported SDP element {node.tag}")

    root = ET.parse(path).getroot()
    attrs = [sdp.ServiceAttribute(sdp.SDP_SERVICE_RECORD_HANDLE_ATTRIBUTE_ID,
                                  sdp.DataElement.unsigned_integer_32(SDP_RECORD_HANDLE))]
    for attr in root.findall("attribute"):
        attrs.append(sdp.ServiceAttribute(int(attr.get("id"), 16), element(attr[0])))
    return attrs


def device_config(controller_type: ControllerType = ControllerType.PRO_CONTROLLER,
                  address: str | None = None) -> DeviceConfiguration:
    cfg = DeviceConfiguration()
    cfg.name = DEVICE_NAMES[controller_type]
    cfg.class_of_device = CLASS_OF_DEVICE
    cfg.classic_enabled = True
    cfg.le_enabled = False
    cfg.connectable = True
    cfg.discoverable = True
    # The console pairs with "Just Works" SSP.
    cfg.classic_sc_enabled = False
    if address:
        from bumble.hci import Address
        cfg.address = Address(address)
    return cfg


class ConsoleMemory:
    """Remembers which console(s) we connected to, for fast reconnect.

    The Switch 2 doesn't keep a bond with Switch 1 style controllers, so this
    is kept separately from Bumble's link-key store.
    """

    def __init__(self, path: Path | None = None):
        self.path = path or state_dir() / "consoles.json"

    def load(self) -> list[str]:
        try:
            return json.loads(self.path.read_text()).get("switch1", [])
        except (FileNotFoundError, ValueError):
            return []

    def remember(self, address: str) -> None:
        known = [a for a in self.load() if a != address]
        known.insert(0, address)
        data = {}
        try:
            data = json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            pass
        data["switch1"] = known[:8]
        self.path.write_text(json.dumps(data, indent=2))


class _HidDevice(hid.Device):
    """bumble.hid.Device that reports when the interrupt channel opens/closes."""

    def __init__(self, device: Device, on_open, on_close):
        super().__init__(device)
        self._on_open, self._on_close = on_open, on_close

    def on_l2cap_channel_open(self, l2cap_channel) -> None:
        super().on_l2cap_channel_open(l2cap_channel)
        if l2cap_channel.psm == hid.HID_INTERRUPT_PSM:
            self._on_open()

    def on_l2cap_channel_close(self, l2cap_channel) -> None:
        super().on_l2cap_channel_close(l2cap_channel)
        if l2cap_channel.psm == hid.HID_INTERRUPT_PSM:
            self._on_close()


class Switch1Profile:
    """Runs one emulated Switch 1 controller on a Bumble device."""

    def __init__(self, device: Device, controller: VirtualController,
                 controller_type: ControllerType = ControllerType.PRO_CONTROLLER,
                 colour_body: bytes = b"\x82\x82\x82",
                 colour_buttons: bytes = b"\x0f\x0f\x0f",
                 memory: ConsoleMemory | None = None):
        self.device = device
        self.controller = controller
        self.controller_type = controller_type
        self.colours = (colour_body, colour_buttons)
        self.memory = memory or ConsoleMemory()
        self.protocol = self._new_protocol()
        self.connection: Connection | None = None
        self._received_any = False
        self._channels_open = asyncio.Event()
        self._closed = asyncio.Event()
        self.connection_address: str | None = None

        device.sdp_service_records = {SDP_RECORD_HANDLE: load_sdp_record()}
        self.hid = _HidDevice(device, self._channels_open.set, self._closed.set)
        self.hid.on(hid.HID.EVENT_INTERRUPT_DATA, self._on_interrupt_data)
        self.hid.on(hid.HID.EVENT_VIRTUAL_CABLE_UNPLUG, self._on_unplug)
        # Accept SET_PROTOCOL / GET_PROTOCOL so the console's HIDP setup succeeds.
        self.hid.register_set_protocol_cb(
            lambda _p: hid.Device.GetSetStatus(status=hid.Device.GetSetReturn.SUCCESS))
        self.hid.register_get_protocol_cb(
            lambda: hid.Device.GetSetStatus(data=b"\x01", status=hid.Device.GetSetReturn.SUCCESS))
        device.on(device.EVENT_CONNECTION, self._on_connection)

    def _new_protocol(self) -> Switch1Protocol:
        return Switch1Protocol(self.controller_type, controller_address(self.device),
                               *self.colours)

    # -- lifecycle -----------------------------------------------------------
    async def run(self, reconnect: bool | list[str] = False) -> None:
        """Connect (or reconnect), then stream reports until cancelled.

        On disconnect it tries the last console again, then falls back to
        waiting for any console in the "Change Grip/Order" menu.
        """
        targets = self.memory.load() if reconnect is True else list(reconnect or [])
        while True:
            self.protocol = self._new_protocol()
            self._received_any = False
            self._channels_open.clear()
            self._closed.clear()
            connected = False
            for address in targets:
                if await self._page(address):
                    connected = True
                    break
            if not connected:
                await self._wait_for_console()
            await self._stream()
            # Connection lost: try the console we just had first.
            if self.connection_address:
                targets = [self.connection_address]

    async def _wait_for_console(self) -> None:
        self.controller.set_state(ConnectionState.CONNECTING)
        await self.device.set_discoverable(True)
        await self.device.set_connectable(True)
        logger.info("Discoverable as %r; open Controllers > Change Grip/Order on the console",
                    self.device.name)
        await self._channels_open.wait()
        await self.device.set_discoverable(False)

    async def _page(self, address: str) -> bool:
        self.controller.set_state(ConnectionState.RECONNECTING, console=address)
        try:
            await self.device.set_discoverable(False)
            conn = await self.device.connect(address, transport=PhysicalTransport.BR_EDR,
                                             timeout=10)
            self.hid.connection = conn
            await self.hid.connect_control_channel()
            await self.hid.connect_interrupt_channel()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - any failure means "not there"
            logger.info("Reconnect to %s failed: %s", address, e)
            return False
        # bumble.hid only fires channel-open callbacks for channels the peer
        # opened, so mark ours open here.
        self._channels_open.set()
        return True

    async def _stream(self) -> None:
        conn = self.connection
        assert conn is not None
        self.connection_address = conn.peer_address.to_string(with_type_qualifier=False)
        self.memory.remember(self.connection_address)
        # "connected" is announced once the console finishes its setup
        # sequence (see _on_interrupt_data).
        if self.protocol.paired:
            self.controller.set_state(ConnectionState.CONNECTED, console=self.connection_address,
                                      player=self.protocol.player_number)
        else:
            self.controller.set_state(ConnectionState.CONNECTING, console=self.connection_address)
        loop = asyncio.get_running_loop()
        changed = self.controller.input_changed
        stats = _SkipStats()
        last_sent = 0.0
        while not self._closed.is_set():
            paired = self.protocol.paired
            if paired and link_backlog(self.device, conn) >= MAX_BACKLOG:
                stats.skip(loop.time())  # radio is behind: drop, newest state goes next
            else:
                changed.clear()
                try:
                    self.hid.send_data(self.protocol.input_report(self.controller.current()))
                except Exception:  # channel went away between checks
                    break
                last_sent = loop.time()
            if not self._received_any:
                interval = PRE_PAIR_INTERVAL
            elif not paired:
                interval = PAIRING_INTERVAL
            else:
                interval = REPORT_INTERVAL
            # Keep-alive cadence, but once paired, send as soon as the input
            # changes (no faster than MIN_REPORT_GAP).
            if paired:
                await wait_any(self._closed, timeout=last_sent + MIN_REPORT_GAP - loop.time())
                await wait_any(self._closed, changed,
                               timeout=last_sent + interval - loop.time())
            else:
                await wait_any(self._closed, timeout=last_sent + interval - loop.time())
        logger.info("Console disconnected")
        self.controller.set_state(ConnectionState.RECONNECTING)

    # -- events ----------------------------------------------------------------
    def _on_connection(self, connection: Connection) -> None:
        if connection.transport != PhysicalTransport.BR_EDR:
            return
        self.connection = connection
        connection.on(connection.EVENT_DISCONNECTION, lambda *_: self._closed.set())

    def _on_interrupt_data(self, pdu: bytes) -> None:
        # pdu = HIDP header (0xA2 = DATA | OUTPUT) + report
        if not pdu or pdu[0] != 0xA2:
            return
        self._received_any = True
        was_paired = self.protocol.paired
        reply = self.protocol.handle_output(pdu[1:])
        if reply is not None:
            self.hid.send_data(reply)
        if self.protocol.paired and (not was_paired or
                                     self.controller.status.player != self.protocol.player_number):
            self.controller.set_state(ConnectionState.CONNECTED,
                                      player=self.protocol.player_number)

    def _on_unplug(self) -> None:
        self._closed.set()
