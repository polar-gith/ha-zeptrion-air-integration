"""Smartfront helpers: key functions (btfu) and sensor values.

The keys are decoded by the library (zeptrionair-api by diaznet, MIT); this
module keeps the integration's own view of a key (channels as a sorted tuple,
entity attributes) and the keys of button faces without ``btfu``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from .zeptrionair_api.models import KeyFunction as _LibraryKeyFunction
from .zeptrionair_api.parsing import parse_btfu as _library_parse_btfu
from .zeptrionair_api.parsing import parse_key_function as _library_parse_key_function

KeyKind = Literal["unused", "smartbutton", "channel", "unknown"]
Direction = Literal["up", "down"]



@dataclass(frozen=True)
class KeyFunction:
    """What one Smartfront key does, decoded from one ``btfu`` entry."""

    key: int
    raw: str
    kind: KeyKind
    channels: tuple[int, ...] = ()
    direction: Direction | None = None

    def as_attributes(self) -> dict[str, Any]:
        """Attributes passed along with a key event."""
        attributes: dict[str, Any] = {"key": self.key, "function": self.kind, "code": self.raw}
        if self.kind == "channel":
            attributes["channels"] = list(self.channels)
            attributes["direction"] = self.direction
        return attributes


@dataclass(frozen=True)
class KeyEvent:
    """A key was pressed or released."""

    key: int
    pressed: bool
    function: KeyFunction | None
    raw: str = ""


def parse_key_function(key: int, code: str) -> KeyFunction:
    """Decode one ``btfu`` entry (heuristic, by the library)."""
    return _from_library(_library_parse_key_function(key, code))


def _from_library(function: _LibraryKeyFunction) -> KeyFunction:
    return KeyFunction(
        key=function.key,
        raw=function.raw,
        kind=function.kind,
        channels=tuple(sorted(function.channels)),
        direction=function.direction,
    )


def legacy_keys(count: int) -> tuple[KeyFunction, ...]:
    """Keys of a button face without ``/zapi/smartfront/id`` (no ``btfu``).

    Only the key number is known (position in ``bta``); channel and direction
    cannot be decoded.
    """
    return tuple(KeyFunction(key=key, raw="", kind="unknown") for key in range(1, count + 1))


def parse_btfu(btfu: str | None) -> tuple[KeyFunction, ...]:
    """Decode the comma-separated ``btfu`` list (key 1 first)."""
    if not btfu or not str(btfu).strip():
        return ()
    return tuple(_from_library(function) for function in _library_parse_btfu(str(btfu)))


def parse_sensor_value(value: Any) -> float | None:
    """'35.44C' -> 35.44, 'none' -> None."""
    if value is None:
        return None
    match = re.match(r"^\s*(-?\d+(?:\.\d+)?)", str(value))
    return float(match[1]) if match else None
