"""NXBT macro language.

A macro is a list of lines. Each line is zero or more inputs followed by a
duration, e.g. ``A B 0.1s`` or ``L_STICK@+100+000 0.5s``; a line with only a
duration is a wait. ``LOOP n`` repeats the indented block below it (tabs or
spaces, nesting allowed). ``#`` starts a comment line.

Stick syntax: ``L_STICK@<sx><xxx><sy><yyy>`` where ``s`` is ``+``/``-`` and
``xxx``/``yyy`` are percentages 000-100.
"""
from __future__ import annotations

from dataclasses import dataclass

from .buttons import Button, InputState


class MacroError(ValueError):
    pass


@dataclass(frozen=True)
class MacroStep:
    state: InputState
    duration: float  # seconds


def _indent_of(line: str) -> int:
    expanded = line.replace("\t", "    ")
    return len(expanded) - len(expanded.lstrip(" "))


def _expand_loops(lines: list[str]) -> list[str]:
    """Expand LOOP blocks using indentation, recursively."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.upper().startswith("LOOP"):
            parts = stripped.split()
            if len(parts) != 2 or not parts[1].isdigit():
                raise MacroError(f"Bad LOOP line: {stripped!r}")
            count = int(parts[1])
            base = _indent_of(line)
            block: list[str] = []
            j = i + 1
            while j < len(lines) and _indent_of(lines[j]) > base:
                block.append(lines[j])
                j += 1
            if not block:
                raise MacroError(f"LOOP with empty body: {stripped!r}")
            out.extend(_expand_loops(_dedent(block)) * count)
            i = j
        else:
            out.append(stripped)
            i += 1
    return out


def _dedent(block: list[str]) -> list[str]:
    amount = min(_indent_of(b) for b in block)
    result = []
    for b in block:
        expanded = b.replace("\t", "    ")
        result.append(expanded[amount:])
    return result


def _parse_stick(token: str) -> tuple[str, float, float]:
    name, _, pos = token.partition("@")
    name = name.upper()
    if name not in ("L_STICK", "R_STICK"):
        raise MacroError(f"Unknown stick: {token!r}")
    if len(pos) != 8 or pos[0] not in "+-" or pos[4] not in "+-":
        raise MacroError(f"Bad stick position: {token!r}")
    try:
        x = int(pos[1:4]) / 100
        y = int(pos[5:8]) / 100
    except ValueError:
        raise MacroError(f"Bad stick position: {token!r}") from None
    if pos[0] == "-":
        x = -x
    if pos[4] == "-":
        y = -y
    return name, x, y


def parse_line(line: str) -> MacroStep:
    tokens = line.split()
    if not tokens:
        raise MacroError("Empty macro line")
    dur = tokens[-1].lower()
    if not dur.endswith("s"):
        raise MacroError(f"Line must end in a duration like 0.1s: {line!r}")
    try:
        duration = float(dur[:-1])
    except ValueError:
        raise MacroError(f"Bad duration in {line!r}") from None
    if duration < 0:
        raise MacroError(f"Negative duration in {line!r}")

    buttons: set[Button] = set()
    sticks = {"L_STICK": (0.0, 0.0), "R_STICK": (0.0, 0.0)}
    for tok in tokens[:-1]:
        if "@" in tok:
            name, x, y = _parse_stick(tok)
            sticks[name] = (x, y)
        else:
            try:
                buttons.add(Button.parse(tok))
            except ValueError as e:
                raise MacroError(str(e)) from None
    state = InputState(
        buttons=frozenset(buttons),
        lx=sticks["L_STICK"][0], ly=sticks["L_STICK"][1],
        rx=sticks["R_STICK"][0], ry=sticks["R_STICK"][1],
    )
    return MacroStep(state=state, duration=duration)


def expand_macro(text: str) -> list[str]:
    """Return the flattened list of macro lines (comments/blank removed)."""
    lines = [
        ln.rstrip("\r") for ln in text.split("\n")
        if ln.strip() and not ln.strip().startswith("#")
    ]
    return _expand_loops(lines)


def parse_macro(text: str) -> list[MacroStep]:
    return [parse_line(ln) for ln in expand_macro(text)]
