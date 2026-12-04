"""Switch 2 Pro Controller BLE protocol: commands, pairing, input reports.

This module is pure (no radio); :mod:`.server` wires it to Bumble's GATT
server. Everything here is driven by unit tests with the published vectors.

Wire facts (see docs/Switch2-Protocol.md for sources):

* Commands arrive on GATT writes with an 8-byte header
  ``[cmd, 0x91, transport, sub, 0x00, len, 0x00, 0x00] + data``.
  Writes to the 0x0016 characteristic are prefixed by a 33-byte rumble block.
* Replies are ``[cmd, 0x01, transport, sub, 0x10, 0x78, 0x00, 0x00] + data``.
* Pairing is an application-level exchange (command 0x15), not SMP:
  ``LTK = A1 XOR B1`` and ``B2 = AES-128-ECB(rev(LTK), rev(A2))``.
"""
from __future__ import annotations

import enum
import logging
import struct
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ...core.buttons import Button, InputState

logger = logging.getLogger(__name__)

NINTENDO_COMPANY_ID = 0x0553
VENDOR_ID = 0x057E
PRODUCT_ID_PRO2 = 0x2069

HEADER_LEN = 8
RUMBLE_PREFIX_LEN = 33
DIRECTION_REQUEST = 0x91
DIRECTION_REPLY = 0x01
REPLY_ACK = (0x10, 0x78)

# Fixed controller key half for the 0x15 exchange.
PAIRING_B1 = bytes.fromhex("5CF6EE792CDF05E1BA2B6325C41A5F10")

INPUT_REPORT_LEN = 63


class Command(enum.IntEnum):
    NFC = 0x01
    FLASH = 0x02
    INIT = 0x03
    UNKNOWN_07 = 0x07
    LEDS = 0x09
    VIBRATION = 0x0A
    FEATURES = 0x0C
    FIRMWARE_INFO = 0x10
    UNKNOWN_11 = 0x11
    PAIRING = 0x15
    UNKNOWN_16 = 0x16
    UNKNOWN_18 = 0x18


class Feature(enum.IntFlag):
    BUTTONS = 0x01
    STICKS = 0x02
    IMU = 0x04
    MOUSE = 0x10
    RUMBLE = 0x20
    MAGNETOMETER = 0x80


# -- crypto -------------------------------------------------------------------
def derive_ltk(a1: bytes) -> bytes:
    if len(a1) != 16:
        raise ValueError("A1 must be 16 bytes")
    return bytes(a ^ b for a, b in zip(a1, PAIRING_B1))


def pairing_confirm(ltk: bytes, a2: bytes) -> bytes:
    enc = Cipher(algorithms.AES(ltk[::-1]), modes.ECB()).encryptor()
    return enc.update(a2[::-1]) + enc.finalize()


# -- advertising --------------------------------------------------------------
def manufacturer_data(console: bytes | None = None, wake: bool = False) -> bytes:
    """The 26-byte manufacturer-specific payload (company ID included).

    ``console`` is the bonded console's BD_ADDR in display order
    (AA:BB:...); it is written reversed, as on the wire.
    """
    d = bytearray(26)
    struct.pack_into("<H", d, 0x00, NINTENDO_COMPANY_ID)
    d[0x02:0x05] = b"\x01\x00\x03"
    struct.pack_into("<HH", d, 0x05, VENDOR_ID, PRODUCT_ID_PRO2)
    d[0x09] = 0x00
    d[0x0A] = 0x01
    d[0x0B] = 0x81 if wake else 0x00
    if console is not None:
        d[0x0C:0x12] = console[::-1]
    d[0x12] = 0x0F
    return bytes(d)


def advertising_data(console: bytes | None = None, wake: bool = False) -> bytes:
    flags = b"\x02\x01\x06"  # LE General Discoverable, BR/EDR not supported
    mfr = manufacturer_data(console, wake)
    return flags + bytes((len(mfr) + 1, 0xFF)) + mfr


def scan_response_data(name: str = "Pro Controller") -> bytes:
    raw = name.encode()[:29]
    return bytes((len(raw) + 1, 0x09)) + raw


# -- flash --------------------------------------------------------------------
@dataclass
class StickCalibration:
    """Factory stick calibration: centre and the reach above/below centre."""
    cx: int = 0x800
    cy: int = 0x800
    max_x: int = 0x600
    max_y: int = 0x600
    min_x: int = 0x600
    min_y: int = 0x600

    @staticmethod
    def _pack(x: int, y: int) -> bytes:
        return bytes((x & 0xFF, ((y & 0xF) << 4) | ((x >> 8) & 0xF), (y >> 4) & 0xFF))

    def to_bytes(self) -> bytes:
        return (self._pack(self.cx, self.cy) + self._pack(self.max_x, self.max_y)
                + self._pack(self.min_x, self.min_y))

    def encode(self, x: float, y: float) -> bytes:
        def axis(r: float, centre: int, hi: int, lo: int) -> int:
            v = centre + (r * hi if r >= 0 else r * lo)
            return max(0, min(0xFFF, int(round(v))))
        return self._pack(axis(x, self.cx, self.max_x, self.min_x),
                          axis(y, self.cy, self.max_y, self.min_y))


def default_flash(serial: str = "NXBT0000000000",
                  body: bytes = b"\x23\x23\x23", buttons: bytes = b"\xa0\xa0\xa0",
                  highlight: bytes = b"\xe6\xe6\xe6", grip: bytes = b"\x32\x32\x32",
                  left: StickCalibration | None = None,
                  right: StickCalibration | None = None) -> dict[int, bytes]:
    """A plausible factory flash image (unlisted addresses read as 0xFF).

    Layout per the research notes; colour defaults are a dark grey body.
    The 0x13080/0x130C0 blocks use the structure of a real controller's
    capture with our own calibration spliced in at +0x28.
    """
    left = left or StickCalibration()
    right = right or StickCalibration()
    b13000 = bytearray(b"\xff" * 0x40)
    b13000[0:2] = b"\x01\x00"
    b13000[2:18] = serial.encode()[:16].ljust(16, b"\x00")
    struct.pack_into("<HH", b13000, 0x12, VENDOR_ID, PRODUCT_ID_PRO2)
    b13000[0x16:0x19] = b"\x01\x06\x01"
    b13000[0x19:0x1C] = body
    b13000[0x1C:0x1F] = buttons
    b13000[0x1F:0x22] = highlight
    b13000[0x22:0x25] = grip

    stick_block_head = bytes.fromhex(
        "01add99a555665a0000aa0000ae2200ee2200e9aadd99aadd90aa5500aa5502ff6622ff6620affff")
    b13080 = bytearray(b"\xff" * 0x40)
    b13080[0:0x28] = stick_block_head
    b13080[0x28:0x31] = left.to_bytes()
    b130c0 = bytearray(b13080)
    b130c0[0x28:0x31] = right.to_bytes()
    return {
        0x13000: bytes(b13000),
        0x13040: bytes.fromhex("3be0d341c6606abc4dd7a2bb711edd37"),
        0x13080: bytes(b13080),
        0x130C0: bytes(b130c0),
        0x13100: bytes.fromhex("000000000000000000000000a6f262bda800083d2fed2041"),
    }


def read_flash(image: dict[int, bytes], address: int, length: int) -> bytes:
    out = bytearray(b"\xff" * length)
    for base, block in image.items():
        lo = max(base, address)
        hi = min(base + len(block), address + length)
        if lo < hi:
            out[lo - address:hi - address] = block[lo - base:hi - base]
    return bytes(out)


# -- input report -------------------------------------------------------------
BUTTON_BITS: dict[Button, tuple[int, int]] = {
    Button.B: (0, 0x01), Button.A: (0, 0x02), Button.Y: (0, 0x04), Button.X: (0, 0x08),
    Button.R: (0, 0x10), Button.ZR: (0, 0x20), Button.PLUS: (0, 0x40),
    Button.R_STICK_PRESS: (0, 0x80),
    Button.DPAD_DOWN: (1, 0x01), Button.DPAD_RIGHT: (1, 0x02), Button.DPAD_LEFT: (1, 0x04),
    Button.DPAD_UP: (1, 0x08), Button.L: (1, 0x10), Button.ZL: (1, 0x20),
    Button.MINUS: (1, 0x40), Button.L_STICK_PRESS: (1, 0x80),
    Button.HOME: (2, 0x01), Button.CAPTURE: (2, 0x02), Button.GR: (2, 0x04),
    Button.GL: (2, 0x08), Button.C: (2, 0x10),
}


def encode_buttons(state: InputState) -> bytes:
    out = bytearray(3)
    for b in state.buttons:
        if b in BUTTON_BITS:
            i, mask = BUTTON_BITS[b]
            out[i] |= mask
    return bytes(out)


# -- protocol state machine ---------------------------------------------------
@dataclass
class Bond:
    console_addresses: list[str]
    ltk: bytes

    def as_json(self) -> dict:
        return {"console_addresses": self.console_addresses, "ltk": self.ltk.hex()}

    @classmethod
    def from_json(cls, d: dict) -> "Bond":
        return cls(list(d["console_addresses"]), bytes.fromhex(d["ltk"]))


@dataclass
class _Pairing:
    stage: int = 0
    addresses: list[str] = field(default_factory=list)
    ltk: bytes | None = None


def _addr_from_wire(b: bytes) -> str:
    return ":".join(f"{x:02X}" for x in b[::-1])


class Switch2Protocol:
    """Handles console commands and builds input reports."""

    def __init__(self, own_address: str, flash: dict[int, bytes] | None = None,
                 left_cal: StickCalibration | None = None,
                 right_cal: StickCalibration | None = None):
        self.own_address = bytes(int(x, 16) for x in own_address.split(":"))
        self.left_cal = left_cal or StickCalibration()
        self.right_cal = right_cal or StickCalibration()
        self.flash = flash or default_flash(left=self.left_cal, right=self.right_cal)
        self.features = Feature(0)
        self.feature_mask = Feature(0)
        self.player_lights: int | None = None
        self.counter = 0
        self.battery_level = 9  # 0-9
        self._pairing = _Pairing()
        self.new_bond: Bond | None = None  # set when pairing finishes

    # -- commands --------------------------------------------------------
    @staticmethod
    def strip_rumble_prefix(data: bytes) -> bytes:
        """Writes to the 0x0016 characteristic start with a rumble block."""
        if len(data) >= RUMBLE_PREFIX_LEN + HEADER_LEN and data[0] == 0x00:
            return data[RUMBLE_PREFIX_LEN:]
        return data

    def handle_command(self, packet: bytes) -> bytes | None:
        """Return the reply packet (header + data) or None to stay silent."""
        if len(packet) < HEADER_LEN:
            logger.debug("short command dropped: %s", packet.hex())
            return None
        cmd, direction, transport, sub = packet[0], packet[1], packet[2], packet[3]
        if direction != DIRECTION_REQUEST:
            return None
        data = packet[HEADER_LEN:]
        payload = self._dispatch(cmd, sub, data)
        if payload is None:
            return None
        return bytes((cmd, DIRECTION_REPLY, transport, sub, *REPLY_ACK, 0, 0)) + payload

    def _dispatch(self, cmd: int, sub: int, data: bytes) -> bytes | None:
        if cmd == Command.FLASH and sub == 0x04 and len(data) >= 8:
            length = data[0]
            address = struct.unpack_from("<I", data, 4)[0]
            return bytes((length, 0, 0, 0)) + data[4:8] + read_flash(self.flash, address, length)
        if cmd == Command.UNKNOWN_07:
            return b"\x00"
        if cmd == Command.LEDS and data:
            self.player_lights = data[0]
            return b""
        if cmd == Command.FEATURES:
            bits = Feature(data[0]) if data else Feature(0)
            if sub == 0x02:
                self.feature_mask = bits
                self.features = bits
            elif sub == 0x04:
                self.features |= bits & self.feature_mask
            elif sub == 0x05:
                self.features &= ~bits
            return b"\x00\x00\x00\x00"
        if cmd == Command.FIRMWARE_INFO:
            return bytes.fromhex("020104020c00000000020300")
        if cmd == Command.UNKNOWN_11:
            if sub == 0x01:
                return b"\x01\x00\x00\x00"
            return bytes.fromhex("01200300000ae81c3b797d8b3a0ae89c4258a00b420ae89c4158a00b41")
        if cmd == Command.UNKNOWN_16:
            return bytes(24)
        if cmd == Command.UNKNOWN_18 and sub == 0x01:
            return bytes.fromhex("000040f000006000")
        if cmd == Command.PAIRING:
            return self._pairing_step(sub, data)
        # INIT, VIBRATION, NFC and anything unknown: plain ACK.
        return b""

    def _pairing_step(self, sub: int, data: bytes) -> bytes | None:
        p = self._pairing
        if sub == 0x01:  # exchange addresses: 00 <n> <addr>*n (wire order)
            count = data[1] if len(data) > 1 else 0
            p.addresses = [_addr_from_wire(data[2 + 6 * i:8 + 6 * i]) for i in range(count)
                           if len(data) >= 8 + 6 * i]
            p.stage = 1
            return self.own_address[::-1]
        if sub == 0x04 and len(data) >= 17:  # A1 -> B1
            p.ltk = derive_ltk(data[1:17])
            p.stage = 2
            return b"\x01" + PAIRING_B1
        if sub == 0x02 and len(data) >= 17 and p.ltk is not None:  # A2 -> B2
            p.stage = 3
            return b"\x01" + pairing_confirm(p.ltk, data[1:17])
        if sub == 0x03 and p.stage == 3 and p.ltk is not None:  # finalise
            self.new_bond = Bond(p.addresses, p.ltk)
            self._pairing = _Pairing()
            return b"\x01"
        logger.warning("Unexpected pairing step sub=0x%02x stage=%d", sub, p.stage)
        return None

    @property
    def pending_ltk(self) -> bytes | None:
        return self._pairing.ltk

    # -- input ------------------------------------------------------------
    def input_report(self, state: InputState) -> bytes:
        r = bytearray(INPUT_REPORT_LEN)
        r[0] = self.counter
        self.counter = (self.counter + 1) & 0xFF
        r[1] = (min(9, self.battery_level) & 0x0F) << 2
        r[2:5] = encode_buttons(state)
        r[5:8] = self.left_cal.encode(state.lx, state.ly)
        r[8:11] = self.right_cal.encode(state.rx, state.ry)
        r[0x0B] = 0x38 if self.features & Feature.RUMBLE else 0x30
        if self.features & Feature.IMU:
            r[0x0E] = 0x28  # motion block present (zeros: controller lying still)
        return bytes(r)
