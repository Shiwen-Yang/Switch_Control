"""Switch 1 controller HID protocol (input reports 0x21/0x30, subcommands).

Ported from NXBT 0.x ``controller/protocol.py``. Reports here do **not**
include the 0xA1 HIDP header; Bumble's HID layer adds it. Byte offsets in the
comments therefore are one less than in NXBT 0.x.

References: dekuNukem/Nintendo_Switch_Reverse_Engineering (bluetooth_hid_notes,
bluetooth_hid_subcommands_notes, spi_flash_notes).
"""
from __future__ import annotations

import enum
import random
import time

from ...core.buttons import Button, InputState

REPORT_SIZE = 49  # bytes after the 0xA1 header


class ControllerType(enum.Enum):
    JOYCON_L = 0x01
    JOYCON_R = 0x02
    PRO_CONTROLLER = 0x03


# Button -> (byte index into the 3 button bytes, bit)
BUTTON_BITS: dict[Button, tuple[int, int]] = {
    # Right byte
    Button.Y: (0, 0), Button.X: (0, 1), Button.B: (0, 2), Button.A: (0, 3),
    Button.JCR_SR: (0, 4), Button.JCR_SL: (0, 5), Button.R: (0, 6), Button.ZR: (0, 7),
    # Shared byte
    Button.MINUS: (1, 0), Button.PLUS: (1, 1),
    Button.R_STICK_PRESS: (1, 2), Button.L_STICK_PRESS: (1, 3),
    Button.HOME: (1, 4), Button.CAPTURE: (1, 5),
    # Left byte
    Button.DPAD_DOWN: (2, 0), Button.DPAD_UP: (2, 1), Button.DPAD_RIGHT: (2, 2),
    Button.DPAD_LEFT: (2, 3), Button.JCL_SR: (2, 4), Button.JCL_SL: (2, 5),
    Button.L: (2, 6), Button.ZL: (2, 7),
}
# NOTE: NXBT 0.x mapped the Joy-Con rail buttons the other way round
# (JCL_* in the right byte). The table above follows the reverse-engineering
# notes: SR/SL of the right Joy-Con live in the right byte.

# Stick calibration used to convert ratios to 12-bit values. These match the
# factory calibration we report in SPI 0x603D, so the console maps them back
# to the full range.
LEFT_STICK_CAL = {"cx": 2159, "cy": 1916, "min_x": -1466, "max_x": 1517,
                  "min_y": -1583, "max_y": 1465}
RIGHT_STICK_CAL = {"cx": 2070, "cy": 2013, "min_x": -1522, "max_x": 1414,
                   "min_y": -1531, "max_y": 1510}

VIBRATOR_BYTES = (0xA0, 0xB0, 0xC0, 0x90)


def encode_buttons(state: InputState) -> bytes:
    out = bytearray(3)
    for button in state.buttons:
        if button in BUTTON_BITS:
            i, bit = BUTTON_BITS[button]
            out[i] |= 1 << bit
    return bytes(out)


def encode_stick(x: float, y: float, cal: dict) -> bytes:
    """Pack two ratios in [-1, 1] into the 3-byte 12-bit little-endian form."""
    def axis(r: float, centre: int, lo: int, hi: int) -> int:
        v = centre + abs(r) * (lo if r < 0 else hi)
        return max(0, min(0xFFF, int(round(v))))

    dx = axis(x, cal["cx"], cal["min_x"], cal["max_x"])
    dy = axis(y, cal["cy"], cal["min_y"], cal["max_y"])
    return bytes((dx & 0xFF, ((dy & 0xF) << 4) | (dx >> 8), dy >> 4))


def player_from_lights(lights: int) -> int:
    """Player number from a player-lights bitfield.

    Low nibble = solid, high nibble = flashing. The Switch uses cumulative
    patterns (0x1, 0x3, 0x7, 0xF), but single-LED patterns (0x1, 0x2, 0x4,
    0x8) are handled too: the highest lit LED wins. No lights reads as player 1.
    """
    nibble = (lights & 0x0F) or (lights >> 4)
    return max(1, nibble.bit_length())


class Subcommand(enum.IntEnum):
    REQUEST_DEVICE_INFO = 0x02
    SET_INPUT_MODE = 0x03
    TRIGGER_BUTTONS_ELAPSED = 0x04
    SET_SHIPMENT = 0x08
    SPI_READ = 0x10
    SET_NFC_IR_CONFIG = 0x21
    SET_NFC_IR_STATE = 0x22
    SET_PLAYER_LIGHTS = 0x30
    ENABLE_IMU = 0x40
    ENABLE_VIBRATION = 0x48


class Switch1Protocol:
    """Stateful encoder for one emulated controller.

    Feed console output reports to :meth:`handle_output`; it returns a 0x21
    subcommand reply to send (or None). Call :meth:`input_report` at the
    report rate to get a 0x30 full input report.
    """

    def __init__(self, controller_type: ControllerType, bt_address: str,
                 colour_body: bytes = b"\x82\x82\x82",
                 colour_buttons: bytes = b"\x0f\x0f\x0f"):
        self.controller_type = controller_type
        self.bt_address = bytes(int(b, 16) for b in bt_address.split(":"))
        if len(self.bt_address) != 6:
            raise ValueError("bt_address must be a colon separated MAC address")
        self.colour_body = bytes(colour_body)
        self.colour_buttons = bytes(colour_buttons)

        self.mode: str | None = None
        self.player_number: int | None = None
        self.device_info_queried = False
        self.vibration_enabled = False
        self.imu_enabled = False
        self.battery_level = 0x90  # full, not charging
        self.connection_info = 0x00 if controller_type == ControllerType.PRO_CONTROLLER else 0x0E
        self._vibrator = random.choice(VIBRATOR_BYTES)
        self._t0 = time.monotonic()

    # -- console handshake -------------------------------------------------
    @property
    def paired(self) -> bool:
        """True once the console finished its setup sequence."""
        return self.vibration_enabled and self.player_number is not None

    def handle_output(self, data: bytes) -> bytes | None:
        """Handle an output report from the console (without 0xA2 header)."""
        if len(data) < 11 or data[0] != 0x01:
            # 0x10 = rumble only, others are NFC/IR updates we don't support.
            return None
        sub = data[10:]
        try:
            cmd = Subcommand(sub[0])
        except ValueError:
            # Unknown subcommands are ignored. NACKing them makes the console
            # retry forever.
            return None
        handler = getattr(self, f"_sc_{cmd.name.lower()}")
        report = self._base_report(0x21, InputState())
        self._vibrator = random.choice(VIBRATOR_BYTES)
        report[12] = self._vibrator
        handler(report, sub)
        return bytes(report)

    # -- reports -----------------------------------------------------------
    def input_report(self, state: InputState) -> bytes:
        report = self._base_report(0x30, state)
        if self.imu_enabled:
            report[13:13 + 36] = IMU_STILL
        return bytes(report)

    def _timer(self) -> int:
        # The real controller's timer ticks every ~5 ms.
        return int((time.monotonic() - self._t0) * 200) & 0xFF

    def _base_report(self, report_id: int, state: InputState) -> bytearray:
        r = bytearray(REPORT_SIZE)
        r[0] = report_id
        r[1] = self._timer()
        if self.device_info_queried:
            r[2] = self.battery_level | self.connection_info
            r[3:6] = encode_buttons(state)
            left = (encode_stick(state.lx, state.ly, LEFT_STICK_CAL)
                    if self.controller_type != ControllerType.JOYCON_R else bytes(3))
            right = (encode_stick(state.rx, state.ry, RIGHT_STICK_CAL)
                     if self.controller_type != ControllerType.JOYCON_L else bytes(3))
            r[6:9] = left
            r[9:12] = right
            r[12] = self._vibrator
        return r

    # -- subcommand handlers (report offsets: 13 = ACK, 14 = subcommand id) --
    def _sc_request_device_info(self, r: bytearray, sub: bytes) -> None:
        self.device_info_queried = True
        # Re-render the standard part now that inputs are enabled.
        r[2] = self.battery_level | self.connection_info
        r[6:9] = (encode_stick(0, 0, LEFT_STICK_CAL)
                  if self.controller_type != ControllerType.JOYCON_R else bytes(3))
        r[9:12] = (encode_stick(0, 0, RIGHT_STICK_CAL)
                   if self.controller_type != ControllerType.JOYCON_L else bytes(3))
        r[13], r[14] = 0x82, 0x02
        r[15:17] = b"\x03\x8b"               # firmware version
        r[17] = self.controller_type.value   # controller id
        r[18] = 0x02
        r[19:25] = self.bt_address
        r[25] = 0x01
        r[26] = 0x01                          # use colours from SPI

    def _sc_set_shipment(self, r, sub):
        r[13], r[14] = 0x80, 0x08

    def _sc_set_input_mode(self, r, sub):
        r[13], r[14] = 0x80, 0x03
        self.mode = {0x30: "standard", 0x31: "nfc/ir", 0x3F: "simpleHID"}.get(sub[1])

    def _sc_trigger_buttons_elapsed(self, r, sub):
        r[13], r[14] = 0x83, 0x04

    def _sc_enable_imu(self, r, sub):
        r[13], r[14] = 0x80, 0x40
        self.imu_enabled = sub[1] == 0x01

    def _sc_enable_vibration(self, r, sub):
        r[13], r[14] = 0x82, 0x48
        self.vibration_enabled = True

    def _sc_set_player_lights(self, r, sub):
        r[13], r[14] = 0x80, 0x30
        self.player_number = player_from_lights(sub[1])

    def _sc_set_nfc_ir_state(self, r, sub):
        r[13], r[14] = 0x80, 0x22

    def _sc_set_nfc_ir_config(self, r, sub):
        r[13], r[14] = 0xA0, 0x21
        r[15:23] = bytes((0x01, 0x00, 0xFF, 0x00, 0x08, 0x00, 0x1B, 0x01))
        r[48] = 0xC8

    def _sc_spi_read(self, r, sub):
        addr_lo, addr_hi, length = sub[1], sub[2], sub[5]
        r[13], r[14] = 0x90, 0x10
        r[15], r[16] = addr_lo, addr_hi
        r[19] = length
        data = self.spi_data(addr_hi, addr_lo)
        if data is not None:
            r[20:20 + len(data)] = data

    def spi_data(self, addr_hi: int, addr_lo: int) -> bytes | None:
        pro = self.controller_type == ControllerType.PRO_CONTROLLER
        params = bytearray(STICK_PARAMS)
        if not pro:
            params[3] = 0xAE  # Joy-Con deadzone is 10% vs 15%

        if (addr_hi, addr_lo) == (0x60, 0x00):      # serial number: none
            return b"\xff" * 16
        if (addr_hi, addr_lo) == (0x60, 0x50):      # colours
            return self.colour_body + self.colour_buttons + b"\xff" * 7
        if (addr_hi, addr_lo) == (0x60, 0x80):      # factory sensor + stick params
            if pro:
                sensor = b"\x50\xfd\x00\x00\xc6\x0f"
            elif self.controller_type == ControllerType.JOYCON_L:
                sensor = b"\x5e\x01\x00\x00\xf1\x0f"
            else:
                sensor = b"\x5e\x01\x00\x00\x0f\xf0"
            return sensor + bytes(params)
        if (addr_hi, addr_lo) == (0x60, 0x98):      # stick params 2
            return bytes(params)
        if (addr_hi, addr_lo) == (0x80, 0x10):      # user stick calibration: none
            return b"\xff" * 24
        if (addr_hi, addr_lo) == (0x60, 0x3D):      # factory stick calibration
            left = (L_STICK_FACTORY_CAL if self.controller_type != ControllerType.JOYCON_R
                    else b"\xff" * 9)
            right = (R_STICK_FACTORY_CAL if self.controller_type != ControllerType.JOYCON_L
                     else b"\xff" * 9)
            return left + right + b"\xff" + self.colour_body + self.colour_buttons
        if (addr_hi, addr_lo) == (0x60, 0x20):      # IMU factory calibration
            return IMU_FACTORY_CAL
        return None


STICK_PARAMS = bytes((0x0F, 0x30, 0x61, 0x96, 0x30, 0xF3, 0xD4, 0x14, 0x54,
                      0x41, 0x15, 0x54, 0xC7, 0x79, 0x9C, 0x33, 0x36, 0x63))
L_STICK_FACTORY_CAL = bytes((0xBA, 0xF5, 0x62, 0x6F, 0xC8, 0x77, 0xED, 0x95, 0x5B))
R_STICK_FACTORY_CAL = bytes((0x16, 0xD8, 0x7D, 0xF2, 0xB5, 0x5F, 0x86, 0x65, 0x5E))
IMU_FACTORY_CAL = bytes((0xD3, 0xFF, 0xD5, 0xFF, 0x55, 0x01, 0x00, 0x40, 0x00, 0x40,
                         0x00, 0x40, 0x19, 0x00, 0xDD, 0xFF, 0xDC, 0xFF, 0x3B, 0x34,
                         0x3B, 0x34, 0x3B, 0x34))
# Three identical-ish IMU samples of a controller lying still.
IMU_STILL = bytes((0x75, 0xFD, 0xFD, 0xFF, 0x09, 0x10, 0x21, 0x00, 0xD5, 0xFF,
                   0xE0, 0xFF, 0x72, 0xFD, 0xF9, 0xFF, 0x0A, 0x10, 0x22, 0x00,
                   0xD5, 0xFF, 0xE0, 0xFF, 0x76, 0xFD, 0xFC, 0xFF, 0x09, 0x10,
                   0x23, 0x00, 0xD5, 0xFF, 0xE0, 0xFF))
