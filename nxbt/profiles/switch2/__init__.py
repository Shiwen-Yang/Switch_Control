"""Native Switch 2 Pro Controller (Pro Controller 2) over Bluetooth LE.

Implemented from the publicly documented protocol research in
ndeadly/switch2_controller_research and the MIT-licensed esp-cpp/espp
``switch2_pro`` component. No code was copied from either.
"""
from .protocol import Switch2Protocol
from .server import Switch2Profile

__all__ = ["Switch2Protocol", "Switch2Profile"]
