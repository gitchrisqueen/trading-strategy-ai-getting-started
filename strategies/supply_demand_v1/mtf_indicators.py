"""Multi-timeframe indicators for variant V1, closed bars only (task B04)

Variant V1 of the DEX backtest plan (docs/plans/supply-demand-dex-backtest-plan.md, section 4)
reads three timeframes: the weekly series for the curve, the daily series for the trend and the
4h series for the zones, with a 4h decision cycle. This module builds those series from 4h (or
1h) candles and gives, for any decision time T, the zones, curve and trend that a trader could
have known at T. It uses only pandas, numpy and the B02 rule functions in ``strategy_core``, so it
imports without the Trading Strategy framework and the ``unit-tests`` job covers it. The
framework wiring (``create_indicators``) is in ``framework_indicators.py``.

Conventions (implementation choices, not rules of the source):

- Timestamps are candle OPEN times in UTC, timezone-naive, as the framework and Binance give
  them. A candle that opens at t covers [t, t + timeframe) and closes at t + timeframe.
- A day is a UTC calendar day, 00:00 to 24:00 UTC.
- A week starts on Monday 00:00 UTC (ISO weeks; Binance's ``1w`` klines use the same start).
- A 4h bar starts at 00:00, 04:00, ..., 20:00 UTC.

Closed-bar rule: at decision time T a bar of any timeframe is visible only when its close time
(open time plus the timeframe) is at or before T. This is the same as shifting each
higher-timeframe series by one bar: the bar that contains T is still forming and is never read.
The current price at T is the close of the last closed base candle (spec section 12 item 6:
the close of the last closed lower-timeframe candle). It is always passed to the curve, so
``curve_location_at`` never falls back to the close of a higher-timeframe candle.

Gaps: missing base candles are not filled. A higher-timeframe bar is built from the base
candles inside it; a bar with no base candle does not exist (the series skips it), and a bar
with some candles missing is kept and marked ``complete = False``. The rule functions work on
bar positions, so a skipped bar makes its neighbours adjacent. On the DEX series this affects
5 (WETH/USDC) and 23 (WBTC/USDC) 4h gaps (docs/data-coverage.md).

Trend and pivots: the trend is ``trend_direction_itf`` on the daily series, which finds its
pivots itself with ``parameters.pivot_len`` and classifies them with the same value, so the
pivot length used to build the pivots and the one used to confirm them cannot differ. This
module never calls ``classify_trend``, which trusts a caller's pivot list.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from .strategy_core import (
    SupplyDemandParameters,
    Zone,
    count_zone_visits,
    curve_location,
    detect_zones_dbr_rbd,
    find_active_zones,
    find_confirmed_pivots,
    find_nearest_fresh_demand_below,
    find_nearest_fresh_supply_above,
    trend_direction_itf,
    zone_invalidation_idx,
    zone_reached,
)
from .types import CurveLocation, TrendDirection, ZoneType

# Bar length of each supported timeframe.
TIMEFRAMES: Dict[str, pd.Timedelta] = {
    "1h": pd.Timedelta(hours=1),
    "4h": pd.Timedelta(hours=4),
    "1d": pd.Timedelta(days=1),
    "1w": pd.Timedelta(weeks=1),
}

# Variant V1 (plan section 4): weekly curve, daily trend, 4h zones.
V1_TIMEFRAMES = {"curve": "1w", "trend": "1d", "zones": "4h"}

# Monday 1970-01-05 00:00 UTC: weekly bars are aligned to it.
_WEEK_ANCHOR = pd.Timestamp("1970-01-05")
_EPOCH = pd.Timestamp("1970-01-01")

OHLC = ("open", "high", "low", "close")


def _timeframe(timeframe: str) -> pd.Timedelta:
    try:
        return TIMEFRAMES[timeframe]
    except KeyError:
        raise ValueError(f"timeframe {timeframe!r} is not one of {sorted(TIMEFRAMES)}") from None


def _naive_utc(index: pd.Index) -> pd.DatetimeIndex:
    index = pd.DatetimeIndex(index)
    if index.tz is not None:
        index = index.tz_convert("UTC").tz_localize(None)
    return index


def _naive_utc_ts(value) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts


def bar_open(times: pd.DatetimeIndex, timeframe: str) -> pd.DatetimeIndex:
    """Open time of the ``timeframe`` bar that contains each time (UTC days, Monday weeks)."""
    length = _timeframe(timeframe)
    times = _naive_utc(times)
    anchor = _WEEK_ANCHOR if timeframe == "1w" else _EPOCH
    offsets = (times - anchor) // length
    return pd.DatetimeIndex(anchor + offsets * length)


def prepare_candles(candles: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """Check and normalise a base candle frame.

    ``candles`` has the columns open, high, low and close (volume is kept if present) and
    either a DatetimeIndex or a ``timestamp`` column of candle open times. Returns a copy
    indexed by naive UTC open time, sorted. Raises ValueError on duplicate times, on a time
    that is not on the ``timeframe`` grid, or on a missing column.
    """
    frame = candles.copy()
    if not isinstance(frame.index, pd.DatetimeIndex):
        if "timestamp" not in frame.columns:
            raise ValueError("candles need a DatetimeIndex or a 'timestamp' column of open times")
        frame = frame.set_index("timestamp")
    missing = [c for c in OHLC if c not in frame.columns]
    if missing:
        raise ValueError(f"candles are missing columns {missing}")
    frame.index = _naive_utc(frame.index)
    frame.index.name = "timestamp"
    frame = frame.sort_index()
    if frame.index.has_duplicates:
        raise ValueError("candles have duplicate open times")
    if len(frame) and not (bar_open(frame.index, timeframe) == frame.index).all():
        raise ValueError(f"some candle open times are not on the {timeframe} grid")
    keep = list(OHLC) + (["volume"] if "volume" in frame.columns else [])
    return frame[keep].astype(float)


def resample_bars(candles: pd.DataFrame, base_timeframe: str, timeframe: str) -> pd.DataFrame:
    """Build ``timeframe`` bars from prepared base candles (see ``prepare_candles``).

    Each bar: open of its first base candle, high and low over its candles, close of its last
    candle, summed volume. Extra columns: ``candles`` (base candles found), ``expected``
    (base candles a full bar has), ``complete`` and ``close_time`` (open time plus the
    timeframe). Missing base candles are not filled; a bar with none is absent.
    """
    base = _timeframe(base_timeframe)
    length = _timeframe(timeframe)
    if length < base or length % base != pd.Timedelta(0):
        raise ValueError(f"{timeframe} is not a whole multiple of the base timeframe {base_timeframe}")
    groups = candles.groupby(bar_open(candles.index, timeframe), sort=True)
    bars = pd.DataFrame({
        "open": groups["open"].first(),
        "high": groups["high"].max(),
        "low": groups["low"].min(),
        "close": groups["close"].last(),
    })
    if "volume" in candles.columns:
        bars["volume"] = groups["volume"].sum()
    bars["candles"] = groups["open"].size().astype(int)
    bars["expected"] = int(length // base)
    bars["complete"] = bars["candles"] == bars["expected"]
    bars.index.name = "timestamp"
    bars["close_time"] = bars.index + length
    return bars


def _records(bars: pd.DataFrame) -> List[dict]:
    """Rows as dicts with float OHLC, the shape the rule functions read."""
    values = bars[list(OHLC)].to_numpy(dtype=float)
    return [dict(zip(OHLC, row)) for row in values.tolist()]


# ---------------------------------------------------------------------------
# Zones as of any bar, without re-scanning the series (exact, see the tests)
# ---------------------------------------------------------------------------

class ZoneTimeline:
    """``find_active_zones(candles, parameters, t)`` for every t, in one pass.

    Calling ``find_active_zones`` at each of ~11,000 4h decision times re-scans the series
    each time. This class scans once and answers each ``zones_at(t)`` with zones equal,
    field by field, to ``find_active_zones(candles, parameters, t)`` (tests/test_mtf_indicators.py
    checks this at every t). Why that holds:

    - A base is a run of boring candles that ends where an exciting candle starts. Whether a
      candle is exciting depends on that candle alone, so a base that has ended by t is the
      same run in every longer series, and so are its leg-in, pattern and lines.
    - The leg-out as of t is the full leg-out cut at t, so the zone exists at t once
      ``min_legout_candles`` leg-out candles have closed, and its leg-out fields are those of
      the cut leg-out.
    - Invalidation is the first qualifying close after the first leg-out candle, so the zone
      is invalidated at t exactly when that close is at or before t.
    - A visit starts at a candle inside the zone after the leg-out whose previous candle was
      not; visits as of t are the visit starts at or before t (none while the leg-out runs).

    Building the timeline reads the whole series, as every framework indicator does; each
    answer still depends only on candles up to t.
    """

    def __init__(self, candles: Sequence[dict], parameters: SupplyDemandParameters):
        self.candles = list(candles)
        self.parameters = parameters
        n = len(self.candles)
        self._zones: List[Zone] = detect_zones_dbr_rbd(self.candles, parameters) if n else []
        self._visit_starts: List[List[int]] = []
        starts, dropped = [], []
        for zone in self._zones:
            invalid = zone_invalidation_idx(zone, self.candles, parameters)
            last = n - 1 if invalid is None else invalid - 1
            visits = []
            inside = False
            for k in range(zone.legout_end_idx + 1, last + 1):
                reached = zone_reached(zone, self.candles[k])
                if reached and not inside:
                    visits.append(k)
                inside = reached
            self._visit_starts.append(visits)
            # first t at which the zone exists: min_legout_candles leg-out candles have closed
            starts.append(zone.base_end_idx + parameters.min_legout_candles)
            dropped.append(n if invalid is None else invalid)
        self._first = np.array(starts, dtype=int)
        self._dropped = np.array(dropped, dtype=int)

    def __len__(self) -> int:
        return len(self.candles)

    def zones_at(self, t: int) -> List[Zone]:
        """Active zones as of bar ``t`` (not invalidated, visits counted), oldest base first."""
        if t < 0 or t >= len(self.candles):
            raise IndexError(f"as_of_idx {t} is outside the {len(self.candles)} candles given")
        live = np.flatnonzero((self._first <= t) & (self._dropped > t))
        result = []
        for i in live.tolist():
            zone = self._zones[i]
            if zone.legout_end_idx > t:
                legout_end = t
                cut = self.candles[zone.legout_start_idx:t + 1]
                legout_range = max(c["high"] for c in cut) - min(c["low"] for c in cut)
                visits = 0
            else:
                legout_end = zone.legout_end_idx
                legout_range = zone.legout_range
                visits = bisect_right(self._visit_starts[i], t)
            result.append(replace(
                zone,
                created_at=legout_end,
                legout_end_idx=legout_end,
                legout_len=legout_end - zone.legout_start_idx + 1,
                legout_range=legout_range,
                as_of_idx=t,
                freshness_touches=visits,
            ))
        return result


# ---------------------------------------------------------------------------
# The indicator layer
# ---------------------------------------------------------------------------

@dataclass
class MtfSnapshot:
    """Everything the indicators know at one decision time.

    Bar indexes are positions in the matching series of ``MtfIndicators`` (``zone_bars``,
    ``trend_bars``, ``curve_bars``) and refer to the last CLOSED bar; -1 means none closed yet.
    ``zones`` are the active 4h zones, supply and demand, each with ``freshness_touches``.
    ``curve_supply`` and ``curve_demand`` are the fresh weekly zones the curve used.
    """
    decision_time: pd.Timestamp
    price: Optional[float]
    price_time: Optional[pd.Timestamp]
    zone_idx: int
    zones: List[Zone]
    curve_idx: int
    curve: CurveLocation
    curve_supply: Optional[Zone]
    curve_demand: Optional[Zone]
    trend_idx: int
    trend: TrendDirection
    # True when a bar the curve or the trend read was built from partial data (task B05)
    curve_partial: bool = False
    trend_partial: bool = False

    def demand_zones(self) -> List[Zone]:
        return [z for z in self.zones if z.zone_type == ZoneType.DEMAND]

    def supply_zones(self) -> List[Zone]:
        return [z for z in self.zones if z.zone_type == ZoneType.SUPPLY]


class MtfIndicators:
    """Zones, curve and trend for one pair, as of any decision time, from closed bars only.

    Args:
        candles: base candles (open times, UTC), see ``prepare_candles``.
        base_timeframe: "4h" or "1h".
        parameters: strategy parameters; ``pivot_len``, ``atr_period`` and the zone
            parameters apply to every timeframe.
        timeframes: {"curve": ..., "trend": ..., "zones": ...}; default V1 (1w, 1d, 4h).
    """

    def __init__(
        self,
        candles: pd.DataFrame,
        base_timeframe: str = "4h",
        parameters: Optional[SupplyDemandParameters] = None,
        timeframes: Optional[Dict[str, str]] = None,
    ):
        self.parameters = parameters or SupplyDemandParameters()
        self.timeframes = dict(V1_TIMEFRAMES if timeframes is None else timeframes)
        if set(self.timeframes) != set(V1_TIMEFRAMES):
            raise ValueError(f"timeframes need exactly the keys {sorted(V1_TIMEFRAMES)}")
        self.base_timeframe = base_timeframe
        self.base = prepare_candles(candles, base_timeframe)
        self._base_length = _timeframe(base_timeframe)
        self._base_close_times = (self.base.index + self._base_length).to_numpy(dtype="datetime64[ns]")
        self._base_closes = self.base["close"].to_numpy(dtype=float)

        self.zone_bars = resample_bars(self.base, base_timeframe, self.timeframes["zones"])
        self.trend_bars = resample_bars(self.base, base_timeframe, self.timeframes["trend"])
        self.curve_bars = resample_bars(self.base, base_timeframe, self.timeframes["curve"])

        self._zone_candles = _records(self.zone_bars)
        self._trend_candles = _records(self.trend_bars)
        self._curve_candles = _records(self.curve_bars)
        self.zone_timeline = ZoneTimeline(self._zone_candles, self.parameters)

        self._curve_cache: Dict[int, List[Zone]] = {}
        self._trend_cache: Dict[int, TrendDirection] = {}
        self._trend_partial_cache: Dict[int, bool] = {}
        # Running count of incomplete bars per series, for the partial-data flags (task B05)
        self._incomplete = {
            name: np.concatenate([[0], np.cumsum(~bars["complete"].to_numpy(dtype=bool))])
            for name, bars in (("zones", self.zone_bars), ("trend", self.trend_bars), ("curve", self.curve_bars))
        }

    # -- partial-data flags (task B05) ------------------------------------------

    def partial(self, series: str, first: int, last: int) -> bool:
        """True when a bar from ``first`` to ``last`` (positions, inclusive) of a series is incomplete.

        ``series`` is "zones", "trend" or "curve". A bar is incomplete when some of its base
        candles are missing (``resample_bars``). An empty range is not partial.
        """
        counts = self._incomplete[series]
        first = max(first, 0)
        if last < first:
            return False
        return bool(counts[last + 1] - counts[first] > 0)

    def zone_partial(self, zone: Zone, series: str = "zones") -> bool:
        """True when a bar the zone was built from or counted visits on (leg-in to ``as_of_idx``) is incomplete."""
        first = zone.legin_start_idx if zone.legin_start_idx >= 0 else zone.base_start_idx
        return self.partial(series, first, zone.as_of_idx)

    def trend_partial(self, trend_idx: int) -> bool:
        """True when a daily bar the trend read is incomplete.

        The trend reads the bars from the older of its two confirmed pivot highs and lows, less
        ``pivot_len`` bars to the left, and the last ``atr_period`` bars for the tolerance, up to
        ``trend_idx``. Conservative reading: every bar from the earliest of those to ``trend_idx``.
        """
        if trend_idx < 0:
            return False
        if trend_idx not in self._trend_partial_cache:
            self._trend_partial_cache[trend_idx] = self._trend_partial(trend_idx)
        return self._trend_partial_cache[trend_idx]

    def _trend_partial(self, trend_idx: int) -> bool:
        p = self.parameters
        highs = find_confirmed_pivots(self._trend_candles, p.pivot_len, 2, "high", trend_idx)
        lows = find_confirmed_pivots(self._trend_candles, p.pivot_len, 2, "low", trend_idx)
        first = min(highs + lows + [trend_idx - p.atr_period + 1]) - p.pivot_len
        return self.partial("trend", first, trend_idx)

    # -- closed-bar lookups --------------------------------------------------

    @staticmethod
    def _last_closed(bars: pd.DataFrame, decision_time: pd.Timestamp) -> int:
        """Index of the last bar whose close time is at or before the decision time, or -1."""
        close_times = bars["close_time"].to_numpy(dtype="datetime64[ns]")
        return int(np.searchsorted(close_times, decision_time.to_datetime64(), side="right")) - 1

    def _price(self, decision_time: pd.Timestamp):
        i = int(np.searchsorted(self._base_close_times, decision_time.to_datetime64(), side="right")) - 1
        if i < 0:
            return None, None
        return float(self._base_closes[i]), self.base.index[i]

    # -- each indicator --------------------------------------------------------

    def curve_zones(self, curve_idx: int) -> List[Zone]:
        """Active weekly zones as of closed weekly bar ``curve_idx``, with curve freshness.

        Same zones as ``find_nearest_fresh_zones_htf`` reads: a visit that starts on the bar at
        ``curve_idx`` does not count (spec section 6).
        """
        if curve_idx not in self._curve_cache:
            zones = find_active_zones(self._curve_candles, self.parameters, curve_idx)
            for zone in zones:
                zone.freshness_touches = count_zone_visits(
                    zone, self._curve_candles, curve_idx, include_current_candle=False)
            self._curve_cache[curve_idx] = zones
        return self._curve_cache[curve_idx]

    def trend_at_idx(self, trend_idx: int) -> TrendDirection:
        if trend_idx < 0:
            return TrendDirection.UNKNOWN
        if trend_idx not in self._trend_cache:
            self._trend_cache[trend_idx] = trend_direction_itf(self._trend_candles, trend_idx, self.parameters)
        return self._trend_cache[trend_idx]

    def at(self, decision_time) -> MtfSnapshot:
        """The indicators as of ``decision_time`` (UTC), reading closed bars only."""
        decision_time = _naive_utc_ts(decision_time)
        price, price_time = self._price(decision_time)

        zone_idx = self._last_closed(self.zone_bars, decision_time)
        zones = self.zone_timeline.zones_at(zone_idx) if zone_idx >= 0 else []

        curve_idx = self._last_closed(self.curve_bars, decision_time)
        supply = demand = None
        curve = CurveLocation.UNKNOWN
        if curve_idx >= 0 and price is not None:
            weekly = self.curve_zones(curve_idx)
            supply = find_nearest_fresh_supply_above(price, weekly)
            demand = find_nearest_fresh_demand_below(price, weekly)
            curve = curve_location(price, supply, demand)

        curve_partial = any(self.zone_partial(z, "curve") for z in (supply, demand) if z is not None)
        trend_idx = self._last_closed(self.trend_bars, decision_time)
        return MtfSnapshot(
            decision_time=decision_time,
            price=price,
            price_time=price_time,
            zone_idx=zone_idx,
            zones=zones,
            curve_idx=curve_idx,
            curve=curve,
            curve_supply=supply,
            curve_demand=demand,
            trend_idx=trend_idx,
            trend=self.trend_at_idx(trend_idx),
            curve_partial=curve_partial,
            trend_partial=self.trend_partial(trend_idx),
        )

    def decision_times(self, start=None, end=None) -> pd.DatetimeIndex:
        """Every zone-timeframe boundary from the first base candle's close to the last's."""
        length = _timeframe(self.timeframes["zones"])
        if self.base.empty:
            return pd.DatetimeIndex([])
        first = bar_open(pd.DatetimeIndex([self.base.index[0] + self._base_length]), self.timeframes["zones"])[0]
        if first < self.base.index[0] + self._base_length:
            first += length
        last = self.base.index[-1] + self._base_length
        times = pd.date_range(first, last, freq=length)
        if start is not None:
            times = times[times >= _naive_utc_ts(start)]
        if end is not None:
            times = times[times <= _naive_utc_ts(end)]
        return times

    def table(self, decision_times: Optional[Sequence] = None) -> pd.DataFrame:
        """One row per decision time: price, curve, trend and zone summary (numbers and strings).

        Columns: price, curve, trend, the weekly proximal lines the curve used, the counts of
        active demand and supply zones and of fresh ones (no visit), and the nearest fresh demand
        zone at or below price (proximal, distal). Bar open times say which closed bar each
        value came from.
        """
        times = self.decision_times() if decision_times is None else pd.DatetimeIndex(decision_times)
        rows = []
        for t in times:
            snap = self.at(t)
            fresh_demand = [z for z in snap.demand_zones() if z.freshness_touches == 0]
            nearest = (find_nearest_fresh_demand_below(snap.price, fresh_demand)
                       if snap.price is not None else None)
            rows.append({
                "timestamp": snap.decision_time,
                "price": snap.price,
                "curve": snap.curve.value,
                "trend": snap.trend.value,
                "curve_supply_proximal": snap.curve_supply.proximal if snap.curve_supply else np.nan,
                "curve_demand_proximal": snap.curve_demand.proximal if snap.curve_demand else np.nan,
                "demand_zones": len(snap.demand_zones()),
                "supply_zones": len(snap.supply_zones()),
                "fresh_demand_zones": len(fresh_demand),
                "fresh_supply_zones": sum(1 for z in snap.supply_zones() if z.freshness_touches == 0),
                "nearest_demand_proximal": nearest.proximal if nearest else np.nan,
                "nearest_demand_distal": nearest.distal if nearest else np.nan,
                "price_bar": snap.price_time,
                "zone_bar": self.zone_bars.index[snap.zone_idx] if snap.zone_idx >= 0 else pd.NaT,
                "trend_bar": self.trend_bars.index[snap.trend_idx] if snap.trend_idx >= 0 else pd.NaT,
                "curve_bar": self.curve_bars.index[snap.curve_idx] if snap.curve_idx >= 0 else pd.NaT,
            })
        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        return frame.set_index("timestamp")
