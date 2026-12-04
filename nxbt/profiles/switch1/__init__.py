"""Switch 1 Pro Controller / Joy-Con over Bluetooth Classic HID.

Also works on Switch 2 in its Switch 1 controller compatibility mode.
"""
from .protocol import ControllerType, Switch1Protocol
from .server import Switch1Profile

__all__ = ["ControllerType", "Switch1Protocol", "Switch1Profile"]
