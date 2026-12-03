"""No-lookahead tests for every rule function that reads a candle series (task B02)

For each decision time T, a function's result at T must not depend on candles after T.
Each test computes the result three ways and requires them to be equal:

1. on the full series, as of T;
2. on the series cut after T;
3. on a series whose candles after T are replaced by a different random path, as of T.

The series are seeded random walks with a mix of boring and exciting candles, long enough
to form zones, invalidate some, revisit others and make pivots.
"""

from dataclasses import asdict

import numpy as np
import pytest

from strategies.supply_demand_v1 import strategy_core as core
from strategies.supply_demand_v1.strategy import Zone as LegacyZone
from strategies.supply_demand_v1.types import ZoneType
from strategies.supply_demand_v1.zone_freshness_precompute import (
    is_zone_fresh_at_idx,
    precompute_zone_freshness,
    zone_visits_at_idx,
)

N = 240
SEEDS = [1, 7, 42]


def random_path(rng, n, start_price):
    """OHLC candles: about a third have a small body (boring), the rest a large one."""
    candles = []
    price = start_price
    for _ in range(n):
        boring = rng.random() < 0.35
        body = rng.normal(0, 0.3 if boring else 2.0)
        open_ = price
        close = open_ + body
        wick = abs(rng.normal(0, 1.5 if boring else 0.6))
        high = max(open_, close) + wick * rng.random()
        low = min(open_, close) - wick * rng.random()
        candles.append({"open": open_, "high": high, "low": low, "close": close})
        price = close
    return candles


def series_pair(seed):
    """(full series, factory for a series that equals it up to T and differs after)"""
    full = random_path(np.random.default_rng(seed), N, 100.0)

    def altered(t):
        future = random_path(np.random.default_rng(seed + 1000 + t), N - t - 1, full[t]["close"] + 5.0)
        return full[:t + 1] + future

    return full, altered


DECISION_TIMES = list(range(5, N - 1, 7))


def zones_key(zones):
    return [tuple(sorted(asdict(z).items(), key=lambda kv: kv[0])) for z in zones]


def three_ways(fn, seed):
    """Assert fn(candles, t) is the same on the full, cut and altered series for every T."""
    full, altered = series_pair(seed)
    seen_values = set()
    for t in DECISION_TIMES:
        on_full = fn(full, t)
        on_cut = fn(full[:t + 1], t)
        on_altered = fn(altered(t), t)
        assert on_full == on_cut, f"T={t}: full {on_full!r} != cut {on_cut!r}"
        assert on_full == on_altered, f"T={t}: full {on_full!r} != altered {on_altered!r}"
        seen_values.add(repr(on_full))
    return seen_values


PARAMS = core.SupplyDemandParameters()


@pytest.mark.parametrize("seed", SEEDS)
def test_average_true_range(seed):
    three_ways(lambda c, t: core.average_true_range(c, t, PARAMS.atr_period), seed)


@pytest.mark.parametrize("seed", SEEDS)
def test_detect_zones(seed):
    values = three_ways(lambda c, t: zones_key(core.detect_zones_dbr_rbd(c, PARAMS, t)), seed)
    assert len(values) > 3, "the series should form zones"


@pytest.mark.parametrize("seed", SEEDS)
def test_find_active_zones_invalidation_and_visits(seed):
    def fn(c, t):
        zones = core.detect_zones_dbr_rbd(c, PARAMS, t)
        return (
            zones_key(core.find_active_zones(c, PARAMS, t)),
            [core.zone_invalidation_idx(z, c, PARAMS, t) for z in zones],
            [core.count_zone_visits(z, c, t) for z in zones],
            [core.count_zone_visits(z, c, t, include_current_candle=False) for z in zones],
            [core.is_zone_fresh(z, c, t) for z in zones],
        )
    three_ways(fn, seed)


@pytest.mark.parametrize("seed", SEEDS)
def test_series_exercise_invalidation_and_visits(seed):
    """The series must actually invalidate and revisit zones, or the test above proves little"""
    full, _ = series_pair(seed)
    zones = core.detect_zones_dbr_rbd(full, PARAMS)
    assert any(core.zone_invalidation_idx(z, full, PARAMS) is not None for z in zones)
    assert any(core.count_zone_visits(z, full) >= 1 for z in zones)


@pytest.mark.parametrize("seed", SEEDS)
def test_odds_enhancer_scores(seed):
    def fn(c, t):
        zones = core.find_active_zones(c, PARAMS, t)
        return [tuple(sorted(core.odds_enhancer_breakdown(z, PARAMS, core.find_opposing_fresh_zone(z, zones)).items()))
                for z in zones]
    three_ways(fn, seed)


@pytest.mark.parametrize("seed", SEEDS)
def test_curve(seed):
    def fn(c, t):
        supply, demand = core.find_nearest_fresh_zones_htf(c, c[t]["close"], PARAMS, t)
        return (core.curve_location_at(c, PARAMS, t),
                zones_key([z for z in (supply, demand) if z is not None]))
    three_ways(fn, seed)


@pytest.mark.parametrize("seed", SEEDS)
def test_pivots_and_trend(seed):
    def fn(c, t):
        highs = core.find_confirmed_pivots(c, PARAMS.pivot_len, 2, "high", t)
        lows = core.find_confirmed_pivots(c, PARAMS.pivot_len, 2, "low", t)
        return (highs, lows, core.trend_direction_itf(c, t, PARAMS),
                core.classify_trend(highs, lows, c, as_of_idx=t))
    values = three_ways(fn, seed)
    assert len(values) > 3


@pytest.mark.parametrize("seed", SEEDS)
def test_classify_trend_with_whole_series_pivots(seed):
    """A caller may pass pivots found by scanning the whole series; classify_trend must still
    use only pivots confirmed by T (index <= T - pivot_len)"""
    def fn(c, t):
        highs, lows = core.detect_pivot_highs_lows(c, PARAMS.pivot_len)  # no time bound on purpose
        return core.classify_trend(highs, lows, c, as_of_idx=t, pivot_len=PARAMS.pivot_len)
    three_ways(fn, seed)


@pytest.mark.parametrize("seed", SEEDS)
def test_detect_pivot_highs_lows_as_of(seed):
    three_ways(lambda c, t: core.detect_pivot_highs_lows(c, 2, t), seed)
    three_ways(lambda c, t: core.detect_pivot_highs_lows(c, 5, t), seed)


@pytest.mark.parametrize("seed", SEEDS)
def test_candle_classification(seed):
    # Per-candle functions: the flags up to T come from the candles up to T only
    three_ways(lambda c, t: (core.identify_boring_candles(c[:t + 1]),
                             core.identify_exciting_candles(c[:t + 1])), seed)


@pytest.mark.parametrize("seed", SEEDS)
def test_whole_decision_at_t(seed):
    """Curve, trend and every active zone's gate and entry, as of T"""
    def fn(c, t):
        curve = core.curve_location_at(c, PARAMS, t)
        trend = core.trend_direction_itf(c, t, PARAMS)
        zones = core.find_active_zones(c, PARAMS, t)
        out = [curve, trend]
        for z in zones:
            score = core.odds_enhancer_score(z, c[t]["close"], curve, trend, PARAMS,
                                             core.find_opposing_fresh_zone(z, zones))
            out.append((z.base_start_idx, core.decide_entry(z.zone_type, curve, trend, score, PARAMS)))
        return out
    three_ways(fn, seed)


def test_as_of_beyond_the_series_is_an_error():
    candles = random_path(np.random.default_rng(3), 10, 100.0)
    with pytest.raises(IndexError):
        core.detect_zones_dbr_rbd(candles, PARAMS, 10)


@pytest.mark.parametrize("seed", SEEDS)
def test_csv_backtester_freshness_reads_are_time_relative(seed):
    """zone_freshness_precompute: the reads at T ignore candles after T"""
    full, altered = series_pair(seed)
    detected = core.detect_zones_dbr_rbd(full, PARAMS)

    def legacy_zones():
        return [LegacyZone(zone_type=z.zone_type, proximal=z.proximal, distal=z.distal,
                           created_at=z.created_at, base_start_idx=z.base_start_idx,
                           base_end_idx=z.base_end_idx, legout_end_idx=z.legout_end_idx,
                           base_len=z.base_len, legout_len=z.legout_len) for z in detected]

    for t in DECISION_TIMES:
        results = []
        for series in (full, full[:t + 1], altered(t)):
            zones = legacy_zones()
            precompute_zone_freshness(zones, series)
            # The precompute writes no end-of-data state
            assert all(z.freshness_touches == 0 and z.is_fresh and not z.ever_touched for z in zones)
            results.append([(zone_visits_at_idx(z, t), is_zone_fresh_at_idx(z, t))
                            for z in zones if z.created_at <= t])
        assert results[0] == results[1] == results[2], f"T={t}"
