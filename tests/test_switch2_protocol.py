import pytest

from nxbt.core import Button, InputState
from nxbt.profiles.switch2.protocol import (
    PAIRING_B1, StickCalibration, Switch2Protocol, advertising_data, default_flash,
    derive_ltk, encode_buttons, manufacturer_data, pairing_confirm, read_flash)

# Vectors from the public protocol research (ndeadly / espp).
A1 = bytes.fromhex("3503e92982877124bea80c664615834b")
LTK = bytes.fromhex("69f50750ae5874c504836f43820fdc5b")
A2 = bytes.fromhex("6fc6df8ad8fedf15bb8c15e91f320544")
B2 = bytes.fromhex("134c97f511b9b6dd4d86fd40f536e9ed")
EMU = "F4:12:FA:5A:85:92"


def cmd(c, sub, data=b""):
    return bytes((c, 0x91, 0x01, sub, 0x00, len(data), 0x00, 0x00)) + data


def test_ltk_and_confirm_vectors():
    assert derive_ltk(A1) == LTK
    assert pairing_confirm(LTK, A2) == B2


def test_pairing_flow():
    p = Switch2Protocol(EMU)
    r = p.handle_command(cmd(0x15, 0x01, bytes.fromhex("000281eb3aebf14880eb3aebf148")))
    assert r[:8] == bytes.fromhex("1501010110780000")
    assert r[8:] == bytes.fromhex("92855afa12f4")
    r = p.handle_command(cmd(0x15, 0x04, b"\x00" + A1))
    assert r[8:] == b"\x01" + PAIRING_B1
    assert p.pending_ltk == LTK
    r = p.handle_command(cmd(0x15, 0x02, b"\x00" + A2))
    assert r == bytes.fromhex("1501010210780000") + b"\x01" + B2
    r = p.handle_command(cmd(0x15, 0x03, b"\x00"))
    assert r[8:] == b"\x01"
    assert p.new_bond.ltk == LTK
    assert p.new_bond.console_addresses == ["48:F1:EB:3A:EB:81", "48:F1:EB:3A:EB:80"]


def test_finalise_out_of_order_is_ignored():
    p = Switch2Protocol(EMU)
    assert p.handle_command(cmd(0x15, 0x03, b"\x00")) is None


def test_documented_replies():
    p = Switch2Protocol(EMU)
    assert p.handle_command(cmd(0x07, 0x01)) == bytes.fromhex("070101011078000000")
    assert p.handle_command(cmd(0x09, 0x07, bytes(8))) == bytes.fromhex("0901010710780000")
    assert p.handle_command(cmd(0x0A, 0x02, bytes(4))) == bytes.fromhex("0a01010210780000")
    assert p.handle_command(cmd(0x03, 0x07)) == bytes.fromhex("0301010710780000")
    assert len(p.handle_command(cmd(0x16, 0x01))) == 8 + 24
    assert p.handle_command(cmd(0x42, 0x01)) == bytes.fromhex("4201010110780000")  # unknown: ACK


def test_feature_select():
    p = Switch2Protocol(EMU)
    p.handle_command(cmd(0x0C, 0x02, bytes((0x2F, 0, 0, 0))))
    p.handle_command(cmd(0x0C, 0x04, bytes((0x2F, 0, 0, 0))))
    r = p.input_report(InputState())
    assert r[0x0B] == 0x38 and r[0x0E] == 0x28


def test_flash_read_reply_format():
    p = Switch2Protocol(EMU)
    req = bytes((0x40, 0x7E, 0, 0)) + (0x13000).to_bytes(4, "little")
    r = p.handle_command(cmd(0x02, 0x04, req))
    assert r[:8] == bytes.fromhex("0201010410780000")
    assert r[8:16] == bytes((0x40, 0, 0, 0)) + (0x13000).to_bytes(4, "little")
    data = r[16:]
    assert len(data) == 0x40
    assert data[0x12:0x16] == bytes.fromhex("7e056920")  # VID/PID


def test_read_flash_spans_and_erased():
    img = {0x100: b"\x01\x02\x03\x04"}
    assert read_flash(img, 0xFE, 4) == b"\xff\xff\x01\x02"
    assert read_flash(default_flash(), 0x1FC040, 4) == b"\xff" * 4


def test_flash_stick_calibration_roundtrip():
    cal = StickCalibration(0x7B3, 0x836, 0x62E, 0x5E6, 0x63A, 0x5F0)
    assert cal.to_bytes() == bytes.fromhex("b367832e665e3a065f")
    img = default_flash(left=cal)
    assert read_flash(img, 0x130A8, 9) == cal.to_bytes()


def test_input_report_layout():
    p = Switch2Protocol(EMU)
    s = InputState(buttons={Button.A, Button.MINUS, Button.C, Button.HOME}, lx=1.0, ry=-1.0)
    r = p.input_report(s)
    assert len(r) == 63 and r[0] == 0
    assert p.input_report(s)[0] == 1  # counter
    assert r[2:5] == bytes((0x02, 0x40, 0x11))
    cal = StickCalibration()
    assert r[5:8] == cal.encode(1.0, 0.0)
    assert r[8:11] == cal.encode(0.0, -1.0)
    assert r[1] == 9 << 2


@pytest.mark.parametrize("button,index,mask", [
    (Button.B, 0, 0x01), (Button.R_STICK_PRESS, 0, 0x80), (Button.DPAD_DOWN, 1, 0x01),
    (Button.L_STICK_PRESS, 1, 0x80), (Button.GR, 2, 0x04), (Button.GL, 2, 0x08),
    (Button.CAPTURE, 2, 0x02)])
def test_button_bits(button, index, mask):
    b = encode_buttons(InputState(buttons={button}))
    assert b[index] == mask and sum(b) == mask


def test_rail_buttons_have_no_switch2_bits():
    assert encode_buttons(InputState(buttons={Button.JCL_SR})) == bytes(3)


def test_advertising_payload():
    adv = advertising_data()
    assert len(adv) == 31
    assert adv[:3] == b"\x02\x01\x06" and adv[3:5] == b"\x1b\xff"
    mfr = manufacturer_data()
    # 53 05 | 01 00 03 | 7e 05 | 69 20 | 00 | 01 | 00 (wake) | 6x00 (console) | 0f | 7x00
    assert mfr == bytes.fromhex("5305" "010003" "7e05" "6920" "00" "01" "00"
                                "000000000000" "0f" "00000000000000")
    rec = manufacturer_data(console=bytes.fromhex("48F1EB85115F"), wake=True)
    assert rec[0x0B] == 0x81 and rec[0x0C:0x12] == bytes.fromhex("5f1185ebf148")
