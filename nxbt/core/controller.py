"""Profile-independent controller: holds the current input and runs macros.

A profile (switch1/switch2) owns the radio link and calls :meth:`current`
every time it is about to send a report.
"""
from __future__ import annotations

import asyncio
import enum
import itertools
import logging
from dataclasses import dataclass, field
from typing import Callable

from .buttons import IDLE, InputState
from .macro import parse_macro

logger = logging.getLogger(__name__)


class ConnectionState(str, enum.Enum):
    INITIALIZING = "initializing"
    CONNECTING = "connecting"     # discoverable / waiting for the console
    RECONNECTING = "reconnecting"  # paging a known console
    CONNECTED = "connected"
    CRASHED = "crashed"
    STOPPED = "stopped"


@dataclass
class Status:
    state: ConnectionState = ConnectionState.INITIALIZING
    console: str | None = None
    player: int | None = None
    error: str | None = None
    finished_macros: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "state": self.state.value,
            "console_address": self.console,
            "player": self.player,
            "errors": self.error,
            "finished_macros": list(self.finished_macros),
        }


class VirtualController:
    """Thread-agnostic input holder; all mutation happens on the asyncio loop."""

    _ids = itertools.count(1)

    def __init__(self, on_status: Callable[["VirtualController"], None] | None = None):
        self.status = Status()
        self._direct: InputState = IDLE
        self._macro_state: InputState | None = None
        self._macro_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self._macro_task: asyncio.Task | None = None
        self._current_macro: str | None = None
        self._cancelled: set[str] = set()
        self._cancel_event = asyncio.Event()
        self._on_status = on_status
        # Set whenever the effective input may have changed, so profiles can
        # send a report right away instead of waiting for the next tick.
        self.input_changed = asyncio.Event()

    # -- input -----------------------------------------------------------
    def set_direct_input(self, state: InputState) -> None:
        if state != self._direct:
            self._direct = state
            self.input_changed.set()

    def current(self) -> InputState:
        """Direct input wins over macros, as in NXBT 0.x."""
        if not self._direct.idle:
            return self._direct
        if self._macro_state is not None:
            return self._macro_state
        return IDLE

    # -- macros ----------------------------------------------------------
    def queue_macro(self, text: str) -> str:
        parse_macro(text)  # validate early; raises MacroError
        macro_id = f"m{next(self._ids)}"
        self._macro_queue.put_nowait((macro_id, text))
        if self._macro_task is None or self._macro_task.done():
            self._macro_task = asyncio.get_running_loop().create_task(self._run_macros())
        return macro_id

    def stop_macro(self, macro_id: str) -> None:
        self._cancelled.add(macro_id)
        if macro_id == self._current_macro:
            self._cancel_event.set()

    def clear_macros(self) -> None:
        while not self._macro_queue.empty():
            mid, _ = self._macro_queue.get_nowait()
            self._finish(mid)
        if self._current_macro:
            self.stop_macro(self._current_macro)

    async def wait_until_connected(self, timeout: float | None = None) -> None:
        """Wait until the console has accepted the controller.

        Raises RuntimeError if the session crashes or stops first.
        """
        async def _wait():
            while self.status.state != ConnectionState.CONNECTED:
                if self.status.state in (ConnectionState.CRASHED, ConnectionState.STOPPED):
                    raise RuntimeError(f"Controller {self.status.state.value}: {self.status.error}")
                await asyncio.sleep(0.05)
        await asyncio.wait_for(_wait(), timeout)

    async def press(self, *buttons, down: float = 0.1, up: float = 0.1) -> None:
        """Press buttons (names or Button values) and wait for it to finish."""
        names = " ".join(getattr(b, "value", str(b)) for b in buttons)
        await self.wait_for_macro(self.queue_macro(f"{names} {down}s\n{up}s"))

    async def wait_for_macro(self, macro_id: str) -> None:
        while macro_id not in self.status.finished_macros:
            await asyncio.sleep(0.01)

    async def _run_macros(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._macro_queue.empty():
            macro_id, text = await self._macro_queue.get()
            if macro_id in self._cancelled:
                self._finish(macro_id)
                continue
            self._current_macro = macro_id
            self._cancel_event.clear()
            try:
                # Use absolute deadlines so timing doesn't drift.
                deadline = loop.time()
                for step in parse_macro(text):
                    if macro_id in self._cancelled:
                        break
                    self._macro_state = step.state
                    self.input_changed.set()
                    deadline += step.duration
                    try:
                        await asyncio.wait_for(self._cancel_event.wait(),
                                               max(0.0, deadline - loop.time()))
                    except asyncio.TimeoutError:
                        pass
            finally:
                self._macro_state = None
                self.input_changed.set()
                self._current_macro = None
                self._finish(macro_id)

    def _finish(self, macro_id: str) -> None:
        self._cancelled.discard(macro_id)
        self.status.finished_macros.append(macro_id)
        self.notify()

    # -- status ----------------------------------------------------------
    def set_state(self, state: ConnectionState, **kw) -> None:
        self.status.state = state
        for k, v in kw.items():
            setattr(self.status, k, v)
        self.notify()

    def notify(self) -> None:
        if self._on_status:
            try:
                self._on_status(self)
            except Exception:  # never let UI callbacks kill the radio loop
                logger.exception("status callback failed")
