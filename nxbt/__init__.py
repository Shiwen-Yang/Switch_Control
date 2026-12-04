"""NXBT: emulate Nintendo Switch / Switch 2 controllers with any Bluetooth radio."""
from .core import Button, InputState, MacroError, parse_macro
from .core.controller import ConnectionState, VirtualController

__version__ = "1.0.0.dev0"

__all__ = ["Button", "InputState", "MacroError", "parse_macro",
           "ConnectionState", "VirtualController"]
