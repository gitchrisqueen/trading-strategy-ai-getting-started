"""Regression tests for the case-mismatch defect (plan section 2, defect 1)

Before task B02 the CSV adapter passed lower-case strings ("low", "equilibrium", "up") to
``should_allow_trade``, which compared upper-case strings ("LOW", "EQ", "UP"). Nothing
matched, every call fell through to "allow", and the funnel showed rejected_curve: 0 and
rejected_trend: 0. These tests feed lower-case, upper-case and enum inputs to both gates and
check they decide the same way, then check the backtester's funnel now records rejections.
"""

import pytest

from strategies.supply_demand_v1 import strategy as legacy
from strategies.supply_demand_v1 import strategy_core as core
from strategies.supply_demand_v1.types import (
    Action,
    CurveLocation,
    TrendDirection,
    ZoneType,
    coerce_curve,
    coerce_trend,
)

CURVE_SPELLINGS = {
    CurveLocation.HIGH: ["high", "HIGH", "High", CurveLocation.HIGH],
    CurveLocation.EQUILIBRIUM: ["equilibrium", "EQUILIBRIUM", "eq", "EQ", CurveLocation.EQUILIBRIUM],
    CurveLocation.LOW: ["low", "LOW", "Low", CurveLocation.LOW],
}
TREND_SPELLINGS = {
    TrendDirection.UP: ["up", "UP", "Up", TrendDirection.UP],
    TrendDirection.DOWN: ["down", "DOWN", TrendDirection.DOWN],
    TrendDirection.SIDEWAYS: ["sideways", "SIDEWAYS", TrendDirection.SIDEWAYS],
}


def make_zone(module, zone_type):
    return module.Zone(
        zone_type=zone_type, proximal=100.0, distal=95.0 if zone_type == ZoneType.DEMAND else 105.0,
        created_at=3, base_start_idx=1, base_end_idx=2, legout_end_idx=3, base_len=2, legout_len=1,
    )


def test_coercion_maps_every_spelling_to_one_member():
    for member, spellings in CURVE_SPELLINGS.items():
        for spelling in spellings:
            assert coerce_curve(spelling) is member
    for member, spellings in TREND_SPELLINGS.items():
        for spelling in spellings:
            assert coerce_trend(spelling) is member
    assert coerce_curve("nonsense") is CurveLocation.UNKNOWN
    assert coerce_curve(None) is CurveLocation.UNKNOWN
    assert coerce_trend("") is TrendDirection.UNKNOWN


@pytest.mark.parametrize("zone_type", [ZoneType.DEMAND, ZoneType.SUPPLY])
@pytest.mark.parametrize("curve", list(CURVE_SPELLINGS))
@pytest.mark.parametrize("trend", list(TREND_SPELLINGS))
def test_core_gate_is_case_insensitive_and_follows_image5(zone_type, curve, trend):
    params = core.SupplyDemandParameters()
    zone = make_zone(core, zone_type)
    expected = core.DECISION_TABLE[(curve, zone_type, trend)]
    expected_allowed = expected == (Action.BUY if zone_type == ZoneType.DEMAND else Action.SELL)
    for c in CURVE_SPELLINGS[curve]:
        for t in TREND_SPELLINGS[trend]:
            assert core.decide_action(c, zone_type, t) == expected
            assert core.should_allow_trade(zone, c, t, 5.0, params) == (expected_allowed, 5.0)


@pytest.mark.parametrize("zone_type", [ZoneType.DEMAND, ZoneType.SUPPLY])
@pytest.mark.parametrize("curve", list(CURVE_SPELLINGS))
@pytest.mark.parametrize("trend", list(TREND_SPELLINGS))
def test_legacy_gate_gives_the_same_answer_for_every_spelling(zone_type, curve, trend):
    params = legacy.SupplyDemandParameters()
    zone = make_zone(legacy, zone_type)
    answers = {legacy.should_allow_trade(zone, c, t, 5.0, params)
               for c in CURVE_SPELLINGS[curve] for t in TREND_SPELLINGS[trend]}
    assert len(answers) == 1, f"spellings disagree: {answers}"


def test_legacy_gate_blocks_with_lower_case_inputs():
    """The exact inputs the CSV adapter passes (enum .value strings) now block"""
    params = legacy.SupplyDemandParameters()
    demand = make_zone(legacy, ZoneType.DEMAND)
    supply = make_zone(legacy, ZoneType.SUPPLY)
    # HIGH blocks demand longs, LOW blocks supply shorts
    assert legacy.should_allow_trade(demand, "high", "up", 0.0, params)[0] is False
    assert legacy.should_allow_trade(supply, "low", "down", 0.0, params)[0] is False
    # Equilibrium needs trend alignment (legacy rule): demand needs up, supply needs down
    assert legacy.should_allow_trade(demand, "equilibrium", "down", 0.0, params)[0] is False
    assert legacy.should_allow_trade(supply, "equilibrium", "up", 0.0, params)[0] is False
    assert legacy.should_allow_trade(demand, "equilibrium", "up", 0.0, params) == (True, 1.0)
    # An unknown curve is no trade, not a fall-through allow
    assert legacy.should_allow_trade(demand, "unknown", "up", 0.0, params)[0] is False


def test_unknown_inputs_wait_in_the_core_table():
    zone = make_zone(core, ZoneType.DEMAND)
    params = core.SupplyDemandParameters()
    for curve, trend in [("unknown", "up"), ("low", "unknown"), (CurveLocation.UNKNOWN, TrendDirection.UP),
                         ("garbage", "up"), (None, None)]:
        assert core.decide_action(curve, ZoneType.DEMAND, trend) == Action.WAIT
        assert core.should_allow_trade(zone, curve, trend, 10.0, params)[0] is False


def test_long_only_variant_turns_sell_into_wait():
    params = core.SupplyDemandParameters(long_only=True)
    supply = make_zone(core, ZoneType.SUPPLY)
    demand = make_zone(core, ZoneType.DEMAND)
    assert core.should_allow_trade(supply, "high", "up", 10.0, params)[0] is False
    assert core.decide_entry(ZoneType.SUPPLY, "high", "up", 10.0, params) == (Action.WAIT, None)
    assert core.should_allow_trade(demand, "low", "down", 10.0, params)[0] is True


def test_backtester_funnel_records_gate_rejections():
    """End to end: the CSV backtester's funnel counts curve or trend rejections again"""
    from strategies.supply_demand_v1.csv_backtest_adapter import (
        execute_backtest_for_symbol,
        generate_synthetic_candles_mtf,
    )
    candles_by_tf = generate_synthetic_candles_mtf(
        symbol="TEST/USDT", num_ltf_candles=500, ltf_interval_minutes=15,
        htf_interval_minutes=240, itf_interval_minutes=60, base_price=100.0,
        volatility=0.03, seed=42,
    )
    params = legacy.SupplyDemandParameters(ltf_tf='15m', itf_tf='1h', htf_tf='4h')
    *_, funnel = execute_backtest_for_symbol(
        symbol="TEST/USDT", candles_by_tf=candles_by_tf, params=params, initial_capital=10000.0,
    )
    assert funnel.rejected_curve + funnel.rejected_trend > 0
