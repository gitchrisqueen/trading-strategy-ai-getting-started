"""Multi-timeframe indicators, closed bars only (task B04)

The main test is the issue's: truncate the future and re-compute; no past indicator value
changes. For every decision time T the indicators are computed three ways and must be equal:

1. from the full candle series, as of T;
2. from the series cut at T (only the base candles that have closed by T);
3. from a series whose candles after T are replaced by a different random path, as of T.

Every emitted value is compared: the 4h zone list (supply and demand, every field including
visits), the curve and the weekly zones it used, the trend, the price and the bar indexes.
Decision times include ones in the middle of a daily bar and of a weekly bar.
"""

from dataclasses import asdict

import numpy as np
import pandas as pd
import pytest

from strategies.supply_demand_v1 import strategy_core as core
from strategies.supply_demand_v1.mtf_indicators import (
    MtfIndicators,
    ZoneTimeline,
    bar_open,
    prepare_candles,
    resample_bars,
)
from strategies.supply_demand_v1.types import CurveLocation, TrendDirection, ZoneType

PARAMS = core.SupplyDemandParameters()
H4 = pd.Timedelta(hours=4)
H1 = pd.Timedelta(hours=1)
# A Wednesday 08:00 UTC start, so the first daily and weekly bars are partial.
START = pd.Timestamp("2022-01-05 08:00")


def random_frame(rng, n, start_price, start=START, step=H4):
    """Candles as a DataFrame of open times: about a third boring, the rest exciting."""
    rows = []
    price = start_price
    for _ in range(n):
        boring = rng.random() < 0.35
        body = rng.normal(0, 0.3 if boring else 2.0) * price / 100.0
        open_ = price
        close = max(open_ + body, 1.0)
        wick = abs(rng.normal(0, 1.5 if boring else 0.6)) * price / 100.0
        high = max(open_, close) + wick * rng.random()
        low = max(min(open_, close) - wick * rng.random(), 0.5)
        rows.append((open_, high, low, close, 1000.0))
        price = close
    index = pd.date_range(start, periods=n, freq=step, name="timestamp")
    return pd.DataFrame(rows, index=index, columns=["open", "high", "low", "close", "volume"])


def with_gaps(frame, rng, count):
    """Drop ``count`` runs of 1 to 8 candles (data gaps; never the first or last candle)."""
    drop = set()
    for _ in range(count):
        first = int(rng.integers(1, len(frame) - 10))
        drop.update(range(first, first + int(rng.integers(1, 9))))
    return frame.drop(frame.index[sorted(drop)])


def zones_key(zones):
    return [tuple(sorted(asdict(z).items())) for z in zones]


def snapshot_key(snap):
    """Every value a snapshot carries, as comparable data."""
    return (
        snap.decision_time,
        snap.price,
        snap.price_time,
        snap.zone_idx,
        zones_key(snap.zones),
        snap.curve_idx,
        snap.curve,
        zones_key([z for z in (snap.curve_supply, snap.curve_demand) if z is not None]),
        snap.curve_supply is None,
        snap.trend_idx,
        snap.trend,
    )


def scenario(seed, base_timeframe="4h", years=2.5, gaps=0):
    step = H4 if base_timeframe == "4h" else H1
    n = int(years * 365 * pd.Timedelta(days=1) / step)
    rng = np.random.default_rng(seed)
    full = random_frame(rng, n, 1000.0, step=step)
    if gaps:
        full = with_gaps(full, rng, gaps)
    return full, step


def cut_at(frame, t, step):
    """Only the candles that have closed by t."""
    return frame[frame.index + step <= t]


def altered_at(frame, t, step, seed):
    """Equal to frame up to t; a different path after it (closes 5% higher at the join)."""
    past = cut_at(frame, t, step)
    future_index = frame.index[frame.index + step > t]
    if len(future_index) == 0:
        return past
    future = random_frame(np.random.default_rng(seed), len(future_index), past["close"].iloc[-1] * 1.05,
                          start=future_index[0], step=step)
    future.index = future_index
    return pd.concat([past, future])


def decision_times(full, step, count, seed):
    """Times on the 4h grid, plus times in the middle of a daily bar and of a weekly bar."""
    rng = np.random.default_rng(seed)
    first = full.index[0] + pd.Timedelta(days=60)
    last = full.index[-1] - pd.Timedelta(days=5)
    span_h4 = int((last - first) / H4)
    grid = sorted({first.floor("4h") + int(k) * H4 for k in rng.integers(0, span_h4, count)})
    # Mid-day (12:00, Thursday and Saturday) and mid-week times, and a 1h-step time for 1h bases
    extra = [first.floor("D") + pd.Timedelta(days=d, hours=12) for d in (1, 2, 30, 31, 200, 400)]
    if step == H1:
        extra += [t + H1 * 3 for t in grid[:5]]
    return [t for t in sorted(set(grid + extra)) if first <= t <= last]


def check_three_ways(full, step, base_timeframe, times, seed, params=PARAMS):
    on_full = MtfIndicators(full, base_timeframe, params)
    seen = {"curve": set(), "trend": set(), "zones": 0, "demand": 0, "supply": 0, "visited": 0,
            "mid_week": 0, "mid_day": 0}
    for i, t in enumerate(times):
        expected = on_full.at(t)
        on_cut = MtfIndicators(cut_at(full, t, step), base_timeframe, params).at(t)
        on_alt = MtfIndicators(altered_at(full, t, step, seed * 10_000 + i), base_timeframe, params).at(t)
        assert snapshot_key(on_cut) == snapshot_key(expected), f"T={t}: cut differs"
        assert snapshot_key(on_alt) == snapshot_key(expected), f"T={t}: altered differs"
        seen["curve"].add(expected.curve)
        seen["trend"].add(expected.trend)
        seen["zones"] += len(expected.zones)
        seen["demand"] += len(expected.demand_zones())
        seen["supply"] += len(expected.supply_zones())
        seen["visited"] += sum(1 for z in expected.zones if z.freshness_touches > 0)
        seen["mid_week"] += bar_open(pd.DatetimeIndex([t]), "1w")[0] != t
        seen["mid_day"] += bar_open(pd.DatetimeIndex([t]), "1d")[0] != t
    return seen


@pytest.mark.parametrize("seed", [3, 11])
def test_no_past_indicator_value_changes_4h_base(seed):
    full, step = scenario(seed)
    seen = check_three_ways(full, step, "4h", decision_times(full, step, 30, seed), seed)
    # The scenario must exercise what it checks
    assert len(seen["curve"] - {CurveLocation.UNKNOWN}) >= 2
    assert {TrendDirection.UP, TrendDirection.DOWN} <= seen["trend"]
    assert seen["demand"] > 0 and seen["supply"] > 0 and seen["visited"] > 0
    assert seen["mid_week"] > 10 and seen["mid_day"] > 10


def test_no_past_indicator_value_changes_with_gaps():
    full, step = scenario(5, gaps=25)
    seen = check_three_ways(full, step, "4h", decision_times(full, step, 25, 5), 5)
    assert seen["zones"] > 0


def test_no_past_indicator_value_changes_1h_base():
    full, step = scenario(8, base_timeframe="1h", years=1.2)
    seen = check_three_ways(full, step, "1h", decision_times(full, step, 12, 8), 8)
    assert seen["zones"] > 0 and len(seen["trend"]) > 1


def test_no_past_value_changes_with_longer_pivots_and_legouts():
    params = core.SupplyDemandParameters(pivot_len=3, min_legout_candles=2, min_base_candles=2)
    full, step = scenario(13, years=1.5)
    check_three_ways(full, step, "4h", decision_times(full, step, 15, 13), 13, params)


def test_table_rows_do_not_change_when_the_future_is_cut():
    full, step = scenario(21, years=1.5)
    times = decision_times(full, step, 20, 21)
    table = MtfIndicators(full, "4h").table(times)
    for t in times[::4]:
        cut_row = MtfIndicators(cut_at(full, t, step), "4h").table([t]).loc[t]
        pd.testing.assert_series_equal(cut_row, table.loc[t], check_names=False)


# ---------------------------------------------------------------------------
# Closed-bar alignment
# ---------------------------------------------------------------------------

def test_boundaries_are_utc_days_and_monday_weeks():
    times = pd.DatetimeIndex(["2024-01-03 15:00", "2024-01-07 23:59", "2024-01-08 00:00"])
    assert list(bar_open(times, "1d")) == list(pd.DatetimeIndex(["2024-01-03", "2024-01-07", "2024-01-08"]))
    # 2024-01-01 and 2024-01-08 are Mondays
    assert list(bar_open(times, "1w")) == list(pd.DatetimeIndex(["2024-01-01", "2024-01-01", "2024-01-08"]))
    aware = pd.DatetimeIndex(["2024-01-08 01:00"]).tz_localize("Europe/Berlin")  # 2024-01-08 00:00 UTC
    assert bar_open(aware, "1w")[0] == pd.Timestamp("2024-01-08")


def test_a_higher_timeframe_bar_is_visible_only_after_it_closes():
    full, _ = scenario(2, years=0.5)
    ind = MtfIndicators(full, "4h")
    monday = pd.Timestamp("2022-03-07")  # a Monday
    snap_before = ind.at(monday - pd.Timedelta(hours=4))
    snap_at = ind.at(monday)
    week_index = list(ind.curve_bars.index)
    # At Monday 00:00 the week that started a week earlier has just closed
    assert ind.curve_bars.index[snap_at.curve_idx] == monday - pd.Timedelta(weeks=1)
    assert ind.curve_bars.index[snap_before.curve_idx] == monday - pd.Timedelta(weeks=2)
    assert week_index.index(monday - pd.Timedelta(weeks=1)) == snap_at.curve_idx
    # Daily: at 12:00 the last closed day is yesterday
    noon = pd.Timestamp("2022-03-09 12:00")
    assert ind.trend_bars.index[ind.at(noon).trend_idx] == pd.Timestamp("2022-03-08")
    # 4h: at 12:00 the last closed 4h bar opened at 08:00, and the price is its close
    snap = ind.at(noon)
    assert ind.zone_bars.index[snap.zone_idx] == pd.Timestamp("2022-03-09 08:00")
    assert snap.price == full.loc[pd.Timestamp("2022-03-09 08:00"), "close"]


def test_curve_uses_the_last_closed_base_close_never_the_weekly_close():
    """Residual (a) of the B02 review: curve_location_at(price=None) would read the close of the
    weekly bar at as_of_idx. The layer passes the last closed base close as the price."""
    full, step = scenario(3)
    ind = MtfIndicators(full, "4h")
    weekly = [dict(zip(("open", "high", "low", "close"), row))
              for row in ind.curve_bars[["open", "high", "low", "close"]].to_numpy().tolist()]
    differs = 0
    for t in decision_times(full, step, 40, 3):
        snap = ind.at(t)
        if snap.curve_idx < 0:
            continue
        with_price = core.curve_location_at(weekly[:snap.curve_idx + 1], PARAMS, snap.curve_idx, price=snap.price)
        assert snap.curve == with_price
        assert snap.price == full.loc[cut_at(full, t, step).index[-1], "close"]
        differs += core.curve_location_at(weekly[:snap.curve_idx + 1], PARAMS, snap.curve_idx) != snap.curve
    # The fallback price would have given a different curve at some of these times
    assert differs > 0


def test_trend_pivots_use_the_parameters_pivot_len():
    """Residual (b): the trend finds and confirms its pivots with one pivot_len, the parameter's."""
    full, step = scenario(3)
    for pivot_len in (2, 4):
        params = core.SupplyDemandParameters(pivot_len=pivot_len)
        ind = MtfIndicators(full, "4h", params)
        daily = [dict(zip(("open", "high", "low", "close"), row))
                 for row in ind.trend_bars[["open", "high", "low", "close"]].to_numpy().tolist()]
        for t in decision_times(full, step, 15, 4):
            snap = ind.at(t)
            highs = core.find_confirmed_pivots(daily, pivot_len, 2, "high", snap.trend_idx)
            lows = core.find_confirmed_pivots(daily, pivot_len, 2, "low", snap.trend_idx)
            assert snap.trend == core.classify_trend(highs, lows, daily, as_of_idx=snap.trend_idx,
                                                     pivot_len=pivot_len, atr_period=params.atr_period,
                                                     equal_tolerance_atr=params.equal_tolerance_atr)


def test_nothing_before_the_first_closed_bar():
    full, _ = scenario(4, years=0.2)
    ind = MtfIndicators(full, "4h")
    snap = ind.at(full.index[0])
    assert snap.price is None and snap.zone_idx == -1 and snap.zones == []
    assert snap.curve == CurveLocation.UNKNOWN and snap.trend == TrendDirection.UNKNOWN


# ---------------------------------------------------------------------------
# Resampling and gaps
# ---------------------------------------------------------------------------

def test_resample_ohlc_and_partial_bars():
    full, _ = scenario(6, years=0.1)
    base = prepare_candles(full, "4h")
    daily = resample_bars(base, "4h", "1d")
    day = pd.Timestamp("2022-01-10")
    inside = base[(base.index >= day) & (base.index < day + pd.Timedelta(days=1))]
    row = daily.loc[day]
    assert row["open"] == inside["open"].iloc[0] and row["close"] == inside["close"].iloc[-1]
    assert row["high"] == inside["high"].max() and row["low"] == inside["low"].min()
    assert row["volume"] == inside["volume"].sum()
    assert row["candles"] == 6 and bool(row["complete"])
    assert row["close_time"] == day + pd.Timedelta(days=1)
    # The series starts on a Wednesday at 08:00: the first day and week are partial
    assert daily.iloc[0]["candles"] == 4 and not daily.iloc[0]["complete"]
    weekly = resample_bars(base, "4h", "1w")
    assert weekly.index[0] == pd.Timestamp("2022-01-03") and not weekly.iloc[0]["complete"]
    assert (weekly.index.day_of_week == 0).all()


def test_gaps_are_not_filled():
    full, _ = scenario(6, years=0.2)
    gap_day = pd.Timestamp("2022-02-02")
    gapped = full.drop(full.index[(full.index >= gap_day) & (full.index < gap_day + pd.Timedelta(hours=8))])
    gapped = gapped.drop(full.index[(full.index >= gap_day + pd.Timedelta(days=3))
                                    & (full.index < gap_day + pd.Timedelta(days=4))])
    ind = MtfIndicators(gapped, "4h")
    assert gap_day + pd.Timedelta(hours=4) not in ind.zone_bars.index
    assert ind.trend_bars.loc[gap_day, "candles"] == 4 and not ind.trend_bars.loc[gap_day, "complete"]
    assert gap_day + pd.Timedelta(days=3) not in ind.trend_bars.index  # a whole missing day has no bar
    # During the gap the price is the last close before it
    snap = ind.at(gap_day + pd.Timedelta(hours=8))
    assert snap.price_time == gap_day - pd.Timedelta(hours=4)


def test_prepare_candles_rejects_bad_input():
    full, _ = scenario(6, years=0.05)
    with pytest.raises(ValueError, match="duplicate"):
        prepare_candles(pd.concat([full, full.iloc[:1]]), "4h")
    off_grid = full.copy()
    off_grid.index = off_grid.index + pd.Timedelta(hours=1)
    with pytest.raises(ValueError, match="grid"):
        prepare_candles(off_grid, "4h")
    with pytest.raises(ValueError, match="missing"):
        prepare_candles(full.drop(columns=["low"]), "4h")
    with pytest.raises(ValueError, match="whole multiple"):
        resample_bars(prepare_candles(full, "4h"), "4h", "1h")
    with pytest.raises(ValueError, match="timeframe"):
        MtfIndicators(full, "15m")
    # A timestamp column works as well as an index, and tz-aware UTC is accepted
    as_column = full.reset_index()
    as_column["timestamp"] = as_column["timestamp"].dt.tz_localize("UTC")
    pd.testing.assert_frame_equal(prepare_candles(as_column, "4h"), prepare_candles(full, "4h"), check_freq=False)


# ---------------------------------------------------------------------------
# ZoneTimeline equals find_active_zones at every bar
# ---------------------------------------------------------------------------

def _records(frame):
    return [dict(zip(("open", "high", "low", "close"), row))
            for row in frame[["open", "high", "low", "close"]].to_numpy().tolist()]


@pytest.mark.parametrize("params", [
    core.SupplyDemandParameters(),
    core.SupplyDemandParameters(min_legout_candles=2, min_base_candles=2, min_legin_candles=2),
    core.SupplyDemandParameters(allow_continuation=True, invalidate_depth=0.2,
                                distal_span=core.DistalSpan.ENTIRE_STRUCTURE),
])
@pytest.mark.parametrize("seed", [1, 7, 42])
def test_zone_timeline_equals_find_active_zones_at_every_bar(seed, params):
    candles = _records(random_frame(np.random.default_rng(seed), 400, 100.0))
    timeline = ZoneTimeline(candles, params)
    total = 0
    for t in range(len(candles)):
        expected = core.find_active_zones(candles, params, t)
        assert zones_key(timeline.zones_at(t)) == zones_key(expected), f"t={t}"
        total += len(expected)
    assert total > 0
    with pytest.raises(IndexError):
        timeline.zones_at(len(candles))


def test_zone_types_are_both_present_in_the_v1_layer():
    """V1 trades demand zones; supply zones stay in the list for the curve and the target."""
    full, step = scenario(3)
    snap = MtfIndicators(full, "4h").at(full.index[-1])
    types = {z.zone_type for z in snap.zones}
    assert types == {ZoneType.DEMAND, ZoneType.SUPPLY}
