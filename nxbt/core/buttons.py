"""Canonical button names and the input state shared by every profile.

Profiles translate an :class:`InputState` into their own wire format, so the
webapp and the macro engine never deal with report bytes.
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field


class Button(str, enum.Enum):
    # Face buttons
    A = "A"
    B = "B"
    X = "X"
    Y = "Y"
    # Shoulders / triggers
    L = "L"
    R = "R"
    ZL = "ZL"
    ZR = "ZR"
    # Meta
    PLUS = "PLUS"
    MINUS = "MINUS"
    HOME = "HOME"
    CAPTURE = "CAPTURE"
    # Stick clicks
    L_STICK_PRESS = "L_STICK_PRESS"
    R_STICK_PRESS = "R_STICK_PRESS"
    # D-pad
    DPAD_UP = "DPAD_UP"
    DPAD_DOWN = "DPAD_DOWN"
    DPAD_LEFT = "DPAD_LEFT"
    DPAD_RIGHT = "DPAD_RIGHT"
    # Joy-Con rail buttons (Switch 1 profile only)
    JCL_SR = "JCL_SR"
    JCL_SL = "JCL_SL"
    JCR_SR = "JCR_SR"
    JCR_SL = "JCR_SL"
    # Switch 2 only
    C = "C"
    GL = "GL"
    GR = "GR"

    @classmethod
    def parse(cls, name: str) -> "Button":
        try:
            return cls(name.strip().upper())
        except ValueError:
            raise ValueError(f"Unknown button: {name!r}") from None


def _clamp(v: float) -> float:
    return max(-1.0, min(1.0, float(v)))


@dataclass
class InputState:
    """A snapshot of everything the user is pressing.

    Stick axes are ratios in [-1.0, 1.0]; +x is right and +y is up.
    """

    buttons: frozenset[Button] = field(default_factory=frozenset)
    lx: float = 0.0
    ly: float = 0.0
    rx: float = 0.0
    ry: float = 0.0

    def __post_init__(self) -> None:
        self.buttons = frozenset(self.buttons)
        self.lx, self.ly = _clamp(self.lx), _clamp(self.ly)
        self.rx, self.ry = _clamp(self.rx), _clamp(self.ry)

    def pressed(self, button: Button) -> bool:
        return button in self.buttons

    @property
    def idle(self) -> bool:
        return not self.buttons and not any((self.lx, self.ly, self.rx, self.ry))

    @classmethod
    def from_web_packet(cls, packet: dict) -> "InputState":
        """Build a state from the webapp's input packet (legacy NXBT format).

        Stick values in the packet are percentages in [-100, 100].
        """
        buttons = set()
        for name in Button:
            if packet.get(name.value):
                buttons.add(name)
        ls = packet.get("L_STICK") or {}
        rs = packet.get("R_STICK") or {}
        # Gamepads report stick clicks as L_STICK.PRESSED, the keyboard
        # mapping as top-level LS_PRESS / RS_PRESS.
        if ls.get("PRESSED") or packet.get("LS_PRESS"):
            buttons.add(Button.L_STICK_PRESS)
        if rs.get("PRESSED") or packet.get("RS_PRESS"):
            buttons.add(Button.R_STICK_PRESS)
        return cls(
            buttons=frozenset(buttons),
            lx=(ls.get("X_VALUE") or 0) / 100,
            ly=(ls.get("Y_VALUE") or 0) / 100,
            rx=(rs.get("X_VALUE") or 0) / 100,
            ry=(rs.get("Y_VALUE") or 0) / 100,
        )


IDLE = InputState()
