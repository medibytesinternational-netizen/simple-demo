"""Reading a lab value and its reference range, once, for every caller (AUD-10).

A result may be exact ("5.9") or censored ("<15", ">200": somewhere below or above a limit). A reference range may be
two-sided ("0.7-1.3", "-2 to 2") or one-sided ("> 90", "<= 5"). Each is read as an interval of numbers, and a verdict is
given only when the whole interval is on one side. Otherwise the answer is "unknown": a censored result is never guessed
to be its limit. No threshold lives here; the callers bring their own.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

_NUMBER = r"-?\d+(?:\.\d+)?"
_SIGN = r"<=|>=|<|>|≤|≥"
_VALUE = re.compile(rf"^\s*({_SIGN})?\s*({_NUMBER})\s*$")
_TWO_SIDED = re.compile(rf"({_NUMBER})\s*(?:-|–|—|\bto\b)\s*({_NUMBER})")
_ONE_SIDED = re.compile(rf"^\s*({_SIGN})\s*({_NUMBER})")


@dataclass(frozen=True)
class Interval:
    """The numbers a reading can be. ``None`` is unbounded on that side."""

    low: float | None = None
    high: float | None = None
    low_closed: bool = True
    high_closed: bool = True

    def within(self, other: Interval) -> bool:
        """Every number here is also in ``other``."""
        if other.low is not None:
            if self.low is None or self.low < other.low:
                return False
            if self.low == other.low and self.low_closed and not other.low_closed:
                return False
        if other.high is not None:
            if self.high is None or self.high > other.high:
                return False
            if self.high == other.high and self.high_closed and not other.high_closed:
                return False
        return True

    def entirely_below(self, other: Interval) -> bool:
        """Every number here is below every number in ``other``."""
        if self.high is None or other.low is None:
            return False
        return self.high < other.low or (self.high == other.low and not (self.high_closed and other.low_closed))

    def entirely_above(self, other: Interval) -> bool:
        return other.entirely_below(self)


def _bound(sign: str | None, number: float) -> Interval:
    if sign in ("<", "<="):
        return Interval(None, number, high_closed=sign == "<=")
    if sign in (">", ">="):
        return Interval(number, None, low_closed=sign == ">=")
    return Interval(number, number)


def _sign(symbol: str | None) -> str | None:
    return {"≤": "<=", "≥": ">="}.get(symbol or "", symbol)


def reading(value: Any) -> Interval | None:
    """The numbers a reported value can be, or None when it is not a number ("nan", "pending", empty)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return Interval(float(value), float(value)) if math.isfinite(value) else None
    found = _VALUE.match(str(value))
    return _bound(_sign(found.group(1)), float(found.group(2))) if found else None


def reference_interval(reference: Any) -> Interval | None:
    """The normal range as an interval, or None when it cannot be read."""
    text = str(reference or "").strip()
    one = _ONE_SIDED.match(text)
    if one:
        return _bound(_sign(one.group(1)), float(one.group(2)))
    two = _TWO_SIDED.search(text)
    if two:
        low, high = float(two.group(1)), float(two.group(2))
        return Interval(low, high) if low <= high else None
    return None


def lab_flag(value: Any, reference: Any) -> str:
    """high / low / normal, or unknown when the value or range cannot be read or the verdict is not certain."""
    actual, normal = reading(value), reference_interval(reference)
    if actual is None or normal is None:
        return "unknown"
    if actual.within(normal):
        return "normal"
    if actual.entirely_below(normal):
        return "low"
    if actual.entirely_above(normal):
        return "high"
    return "unknown"


def certainly_below(value: Any, limit: float) -> bool:
    """The value is below ``limit`` whatever the exact number is: 12, "<15" and "<30" are below 30; "<=30" and "<45" are not."""
    actual = reading(value)
    return actual is not None and actual.within(Interval(None, limit, high_closed=False))
