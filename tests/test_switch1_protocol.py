import json
from pathlib import Path

import pytest

from nxbt.core import Button, InputState
from nxbt.core.macro import parse_line
from nxbt.profiles.switch1.protocol import (
    LEFT_STICK_CAL, RIGHT_STICK_CAL, ControllerType, Switch1Protocol,
    encode_buttons, encode_stick)

FIX = Path(__file__).parent / "fixtures"
GOLDEN = json.loads((FIX / "switch1_golden.json").read_text())
INPUT = json.loads((FIX / "input_golden.json").read_text())


@pytest.mark.parametrize("key", sorted(GOLDEN))
def test_subcommand_replies_match_nxbt0(key):
    """Byte-for-byte equal to NXBT 0.x except the timer and vibrator bytes."""
    ctype, _ = key.split(":")
    case = GOLDEN[key]
    p = Switch1Protocol(ControllerType[ctype], "AA:BB:CC:DD:EE:FF")
    p.device_info_queried = True
    reply = bytearray(p.handle_output(bytes(case["request"][1:])))
    reply[1] = 0
    reply[12] = 0
    assert reply.hex() == bytes(case["reply"][1:]).hex()


@pytest.mark.parametrize("case", INPUT["sticks"])
def test_stick_encoding_matches_nxbt0(case):
    cal = LEFT_STICK_CAL if case["stick"] == "L_STICK" else RIGHT_STICK_CAL
    assert list(encode_stick(case["x"], case["y"], cal)) == case["bytes"]


# NXBT 0.x put the Joy-Con rail buttons in the opposite bytes from the
# reverse-engineering notes; v1 follows the notes, so those lines differ.
@pytest.mark.parametrize("case", [c for c in INPUT["macro_buttons"] if "JC" not in c["line"]])
def test_button_encoding_matches_nxbt0(case):
    assert list(encode_buttons(parse_line(case["line"]).state)) == case["bytes"]


def test_rail_buttons_follow_spec():
    s = InputState(buttons={Button.JCR_SR, Button.JCL_SL})
    assert encode_buttons(s) == bytes((0x10, 0x00, 0x20))


def test_input_report_needs_device_info_first():
    p = Switch1Protocol(ControllerType.PRO_CONTROLLER, "AA:BB:CC:DD:EE:FF")
    pressed = InputState(buttons={Button.A})
    assert p.input_report(pressed)[3] == 0  # inputs hidden until queried
    p.handle_output(bytes([0x01] + [0] * 9 + [0x02] + [0] * 38))
    r = p.input_report(pressed)
    assert r[0] == 0x30 and r[3] == 0x08 and len(r) == 49


def test_pairing_state():
    p = Switch1Protocol(ControllerType.PRO_CONTROLLER, "AA:BB:CC:DD:EE:FF")
    sub = lambda *b: bytes([0x01] + [0] * 9 + list(b) + [0] * (39 - len(b)))
    p.handle_output(sub(0x48, 0x01))
    assert not p.paired
    p.handle_output(sub(0x30, 0x03))
    assert p.paired and p.player_number == 2


def test_unknown_and_rumble_only_ignored():
    p = Switch1Protocol(ControllerType.PRO_CONTROLLER, "AA:BB:CC:DD:EE:FF")
    assert p.handle_output(bytes([0x01] + [0] * 9 + [0x99] + [0] * 38)) is None
    assert p.handle_output(bytes([0x10] + [0] * 48)) is None


@pytest.mark.parametrize("lights,player", [(0x01, 1), (0x03, 2), (0x07, 3), (0x0F, 4),
                                           (0x10, 1), (0x30, 2), (0xF0, 4),
                                           (0x02, 2), (0x04, 3), (0x08, 4), (0x00, 1)])
def test_player_from_lights(lights, player):
    from nxbt.profiles.switch1.protocol import player_from_lights
    assert player_from_lights(lights) == player
