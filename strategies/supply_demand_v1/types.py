"""Canonical Type Definitions for Supply & Demand V1 Strategy

This module contains the single source of truth for all enums and shared types
used across the Supply & Demand V1 strategy.

All modules in the supply_demand_v1 package should import enums from this module
to avoid duplicate definitions and ensure type consistency.

Purpose:
    - Eliminate duplicate enum definitions across strategy_core.py and strategy.py
    - Provide a single canonical location for all shared types
    - Ensure enum identity checks work correctly across modules
    - Make comparisons robust and avoid subtle bugs
"""

from enum import Enum
from typing import Any


class CurveLocation(Enum):
    """Price location within the HTF range

    UNKNOWN: no fresh supply or no fresh demand, or the two proximal lines leave no
    positive range. The decision table maps UNKNOWN to Wait.
    """
    HIGH = "high"
    EQUILIBRIUM = "equilibrium"
    LOW = "low"
    UNKNOWN = "unknown"


class TrendDirection(Enum):
    """Trend direction on ITF

    UNKNOWN: fewer than 2 confirmed pivot highs or 2 confirmed pivot lows. The
    decision table maps UNKNOWN to Wait.
    """
    UP = "up"
    DOWN = "down"
    SIDEWAYS = "sideways"
    UNKNOWN = "unknown"


class Action(Enum):
    """A cell of the decision table (rulebook section 8, image5)"""
    BUY = "buy"
    SELL = "sell"
    WAIT = "wait"


class ScoreMode(Enum):
    """How the odds-enhancer score gates an entry (spec section 9)

    THRESHOLD: take the trade when the score is at least ``min_setup_score`` (default 8).
    SEIDEN: 9 or more takes a limit entry, 8 a confirmation entry, 7 or less is skipped.
    Both are research defaults, untested.
    """
    THRESHOLD = "threshold"
    SEIDEN = "seiden"


class DistalSpan(Enum):
    """Which candles bound the distal line (spec section 4.3, section 12 item 7)

    BASE_PLUS_FIRST_LEGOUT: the base and the first leg-out candle (research default).
    ENTIRE_STRUCTURE: the last leg-in candle through the first leg-out candle (image1 wording).
    """
    BASE_PLUS_FIRST_LEGOUT = "base_plus_first_legout"
    ENTIRE_STRUCTURE = "entire_structure"


class ZoneType(Enum):
    """Type of supply/demand zone"""
    DEMAND = "demand"  # Drop-Base-Rally (DBR)
    SUPPLY = "supply"  # Rally-Base-Drop (RBD)


class EntryMode(Enum):
    """Entry execution mode"""
    LIMIT = "limit"  # Place limit order at proximal
    CONFIRMATION = "confirmation"  # Wait for price to reverse through proximal


class OrderState(Enum):
    """Order state for limit orders"""
    PENDING = "pending"  # Order placed but not filled
    FILLED = "filled"  # Order filled
    CANCELLED = "cancelled"  # Order cancelled (TTL expired)


class ViolationType(Enum):
    """Types of integrity violations"""
    LOOK_AHEAD = "look_ahead"
    ENTRY_BEFORE_ZONE = "entry_before_zone"
    R_CALCULATION_MISMATCH = "r_calculation_mismatch"
    INSUFFICIENT_R = "insufficient_r"


# Spellings older callers pass for the same states. Matching is case-insensitive.
_CURVE_ALIASES = {
    "high": CurveLocation.HIGH,
    "equilibrium": CurveLocation.EQUILIBRIUM,
    "eq": CurveLocation.EQUILIBRIUM,
    "equal": CurveLocation.EQUILIBRIUM,
    "low": CurveLocation.LOW,
    "unknown": CurveLocation.UNKNOWN,
}

_TREND_ALIASES = {
    "up": TrendDirection.UP,
    "down": TrendDirection.DOWN,
    "sideways": TrendDirection.SIDEWAYS,
    "unknown": TrendDirection.UNKNOWN,
}

_ZONE_ALIASES = {
    "demand": ZoneType.DEMAND,
    "supply": ZoneType.SUPPLY,
}


def _coerce(value: Any, enum_cls, aliases, default):
    if isinstance(value, enum_cls):
        return value
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, str):
        return aliases.get(value.strip().lower(), default)
    return default


def coerce_curve(value: Any) -> CurveLocation:
    """Return the CurveLocation member for an enum member or a string of any case.

    "EQ", "eq", "equilibrium" and CurveLocation.EQUILIBRIUM all give EQUILIBRIUM.
    Anything unrecognised gives UNKNOWN, which the decision table maps to Wait.
    Gating compares the members this returns, never raw strings.
    """
    return _coerce(value, CurveLocation, _CURVE_ALIASES, CurveLocation.UNKNOWN)


def coerce_trend(value: Any) -> TrendDirection:
    """Return the TrendDirection member for an enum member or a string of any case.

    Anything unrecognised gives UNKNOWN, which the decision table maps to Wait.
    """
    return _coerce(value, TrendDirection, _TREND_ALIASES, TrendDirection.UNKNOWN)


def coerce_zone_type(value: Any):
    """Return the ZoneType member for an enum member or a string of any case, or None."""
    return _coerce(value, ZoneType, _ZONE_ALIASES, None)


__all__ = [
    "CurveLocation",
    "TrendDirection",
    "Action",
    "ScoreMode",
    "DistalSpan",
    "coerce_curve",
    "coerce_trend",
    "coerce_zone_type",
    "ZoneType",
    "EntryMode",
    "OrderState",
    "ViolationType",
]
