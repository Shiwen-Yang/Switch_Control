"""Owns the radio and the (single) emulated controller session."""
from __future__ import annotations

import asyncio
import enum
import logging
import traceback
from contextlib import AbstractAsyncContextManager
from typing import Callable

from bumble.device import Device, DeviceConfiguration

from .core.controller import ConnectionState, VirtualController
from .radio import DEFAULT_TRANSPORT, open_device

logger = logging.getLogger(__name__)

DeviceOpener = Callable[[DeviceConfiguration, str], AbstractAsyncContextManager[Device]]


class Console(str, enum.Enum):
    SWITCH2 = "switch2"   # native Pro Controller 2 over BLE
    SWITCH1 = "switch1"   # Switch 1 Pro Controller over Classic (also Switch 2 compat)


class RadioBusy(RuntimeError):
    pass


class Runtime:
    """One radio, one controller at a time.

    ``opener`` is injectable so tests can use an in-memory radio.
    """

    def __init__(self, transport: str = DEFAULT_TRANSPORT,
                 opener: DeviceOpener | None = None,
                 profile_kwargs: dict | None = None):
        self.transport = transport
        self._opener = opener or (lambda cfg, transport: open_device(cfg, transport))
        self._profile_kwargs = profile_kwargs or {}
        self._next_index = 0
        self.sessions: dict[int, tuple[Console, VirtualController, asyncio.Task]] = {}
        # Called (with no arguments) whenever state() may have changed.
        self.on_change: Callable[[], None] | None = None

    def _changed(self, *_):
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                logger.exception("on_change callback failed")

    def state(self) -> dict:
        return {str(i): {**vc.status.as_dict(), "console": console.value}
                for i, (console, vc, _t) in self.sessions.items()}

    def controller(self, index: int) -> VirtualController:
        return self.sessions[int(index)][1]

    async def create(self, console: Console | str = Console.SWITCH2,
                     reconnect: bool = True) -> int:
        console = Console(console)
        if self.sessions:
            raise RadioBusy("A controller is already running on this radio. "
                            "Shut it down first.")
        index = self._next_index
        self._next_index += 1
        vc = VirtualController(on_status=self._changed)
        task = asyncio.get_running_loop().create_task(self._run(console, vc, reconnect))
        self.sessions[index] = (console, vc, task)
        self._changed()
        return index

    async def shutdown(self, index: int) -> None:
        entry = self.sessions.pop(int(index), None)
        if entry is None:
            return
        _console, vc, task = entry
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        vc.set_state(ConnectionState.STOPPED)
        self._changed()

    async def close(self) -> None:
        for index in list(self.sessions):
            await self.shutdown(index)

    async def _run(self, console: Console, vc: VirtualController, reconnect: bool) -> None:
        try:
            if console == Console.SWITCH1:
                from .profiles.switch1.server import Switch1Profile, device_config
                async with self._opener(device_config(), self.transport) as device:
                    profile = Switch1Profile(device, vc, **self._profile_kwargs.get("switch1", {}))
                    await profile.run(reconnect=reconnect)
            else:
                from .profiles.switch2.server import Switch2Profile, device_config
                async with self._opener(device_config(), self.transport) as device:
                    profile = Switch2Profile(device, vc, **self._profile_kwargs.get("switch2", {}))
                    await profile.run(reconnect=reconnect)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # report to the UI instead of dying silently
            logger.exception("Controller session crashed")
            vc.set_state(ConnectionState.CRASHED, error=f"{e}\n\n{traceback.format_exc()}")
