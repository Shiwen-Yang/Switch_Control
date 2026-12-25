import json
from pathlib import Path

import pytest

from nxbt.core import Button, InputState, MacroError, parse_macro
from nxbt.core.macro import expand_macro, parse_line

GOLDEN = json.loads((Path(__file__).parent / "fixtures/input_golden.json").read_text())


@pytest.mark.parametrize("case", GOLDEN["loops"])
def test_loops_match_nxbt0(case):
    assert expand_macro(case["macro"]) == case["parsed"]


def test_parse_line_buttons_and_sticks():
    step = parse_line("A B L_STICK@-100+050 R_STICK@+000-025 0.25s")
    assert step.duration == 0.25
    assert step.state.buttons == {Button.A, Button.B}
    assert (step.state.lx, step.state.ly) == (-1.0, 0.5)
    assert (step.state.rx, step.state.ry) == (0.0, -0.25)


def test_wait_line_is_idle():
    assert parse_line("1.5s").state.idle


def test_switch2_buttons_parse():
    assert parse_line("C GL GR 0.1s").state.buttons == {Button.C, Button.GL, Button.GR}


@pytest.mark.parametrize("bad", ["A", "FOO 0.1s", "A 0.1", "L_STICK@+1 0.1s", "LOOP x\n  A 0.1s", "LOOP 2"])
def test_errors(bad):
    with pytest.raises(MacroError):
        parse_macro(bad)


def test_web_packet_conversion():
    packet = {"A": True, "PLUS": True, "C": True,
              "L_STICK": {"PRESSED": True, "X_VALUE": 50, "Y_VALUE": -100},
              "R_STICK": {"PRESSED": False, "X_VALUE": 0, "Y_VALUE": 0}}
    s = InputState.from_web_packet(packet)
    assert s.buttons == {Button.A, Button.PLUS, Button.C, Button.L_STICK_PRESS}
    assert (s.lx, s.ly) == (0.5, -1.0)
