"""Tests for the DEX cost model (task B03).

The expected numbers below were worked out by hand from the formulas in the plan
(section 3), not copied from the code:

    p_be = (1 + c_loss) / (R - c_win + 1 + c_loss)
    c    = round-trip cost % / stop distance %

They are written as exact fractions so a rounding slip in the code cannot hide.
"""

import datetime as dt
import math
from fractions import Fraction

import pytest

from strategies.supply_demand_v1.dex_cost_model import (
    BreakEven,
    DexCostModel,
    DexCostParams,
    LiquiditySeries,
    LiquidityUnavailable,
    TradeCosts,
    break_even_for_trades,
    break_even_win_rate,
    cost_in_r,
    gross_break_even_win_rate,
    max_swap_within_impact,
    pool_fee_fraction,
    price_impact_fraction,
)

D = dt.datetime
DAY = dt.timedelta(days=1)

# Plan section 3 table. Each row: name, stop %, winner round-trip bps, loser round-trip bps,
# plan's break-even at 3R (%), at 2R (%), and the gross break-even at 3R (%).
# Round-trip bps come from the plan's assumptions: 16/26 bps on a 0.05% pool, 30/30 for the
# Binance model, 70/80 on a 0.30% pool.
PLAN_ROWS = [
    ("repo 15m binance", Fraction(4, 10), 30, 30, Fraction(75, 100), Fraction(75, 100), 43.8, 58.3, 25),
    ("15m dex majors", Fraction(4, 10), 16, 26, Fraction(40, 100), Fraction(65, 100), 38.8, 50.8, 25),
    ("4h dex majors", Fraction(2), 16, 26, Fraction(8, 100), Fraction(13, 100), 27.9, 37.0, 25),
    ("1d dex majors", Fraction(4), 16, 26, Fraction(4, 100), Fraction(65, 1000), 26.5, 35.2, 25),
    ("4h 0.30% pool", Fraction(2), 70, 80, Fraction(35, 100), Fraction(40, 100), 34.6, 45.9, 25),
]


def exact_p_be(target_r, c_win, c_loss):
    """Hand formula in exact arithmetic."""
    return (1 + c_loss) / (target_r - c_win + 1 + c_loss)


@pytest.mark.parametrize("row", PLAN_ROWS, ids=[r[0] for r in PLAN_ROWS])
def test_cost_in_r_matches_plan_table(row):
    _, stop_pct, win_bps, loss_bps, c_win, c_loss, *_ = row
    # bps -> percent is /100; cost in R = cost % / stop %
    assert Fraction(cost_in_r(win_bps / 100, float(stop_pct))).limit_denominator(100000) == c_win
    assert Fraction(cost_in_r(loss_bps / 100, float(stop_pct))).limit_denominator(100000) == c_loss


@pytest.mark.parametrize("row", PLAN_ROWS, ids=[r[0] for r in PLAN_ROWS])
def test_break_even_matches_plan_table_3r_and_2r(row):
    _, _, _, _, c_win, c_loss, be3, be2, gross = row
    got3 = break_even_win_rate(3, float(c_win), float(c_loss))
    got2 = break_even_win_rate(2, float(c_win), float(c_loss))
    # exact to the hand formula
    assert got3 == pytest.approx(float(exact_p_be(3, c_win, c_loss)), abs=1e-12)
    assert got2 == pytest.approx(float(exact_p_be(2, c_win, c_loss)), abs=1e-12)
    # and equal to the plan's printed figures at the plan's one decimal place
    assert round(got3 * 100, 1) == be3
    assert round(got2 * 100, 1) == be2
    assert round(gross_break_even_win_rate(3) * 100, 1) == gross


def test_gross_break_even_is_one_over_r_plus_one():
    assert gross_break_even_win_rate(3) == pytest.approx(0.25)
    assert gross_break_even_win_rate(2) == pytest.approx(1 / 3)
    assert break_even_win_rate(3, 0.0, 0.0) == pytest.approx(0.25)


def test_break_even_is_the_zero_of_expectancy():
    for target_r in (1.5, 2, 3, 5):
        for c_win, c_loss in ((0.0, 0.0), (0.08, 0.13), (0.35, 0.4), (1.05, 1.1)):
            p = break_even_win_rate(target_r, c_win, c_loss)
            expectancy = p * (target_r - c_win) - (1 - p) * (1 + c_loss)
            assert expectancy == pytest.approx(0.0, abs=1e-12)


def test_break_even_rises_with_cost_and_falls_with_target():
    assert break_even_win_rate(3, 0.2, 0.2) > break_even_win_rate(3, 0.1, 0.1)
    assert break_even_win_rate(2, 0.1, 0.1) > break_even_win_rate(3, 0.1, 0.1)


def test_break_even_can_exceed_one_and_is_reported_not_clipped():
    # winner's cost eats the whole target: no win rate can break even
    p = break_even_win_rate(3, 4.0, 1.0)
    assert p > 1.0


@pytest.mark.parametrize(
    "args", [(0, 0.1, 0.1), (-1, 0.1, 0.1), (3, -0.1, 0.1), (3, 0.1, -0.1), (3, float("nan"), 0.1)]
)
def test_break_even_rejects_bad_inputs(args):
    with pytest.raises(ValueError):
        break_even_win_rate(*args)


def test_break_even_rejects_non_positive_denominator():
    # R - c_win + 1 + c_loss <= 0
    with pytest.raises(ValueError):
        break_even_win_rate(1, 5.0, 0.0)


def test_cost_in_r_rejects_non_positive_stop():
    with pytest.raises(ValueError):
        cost_in_r(0.2, 0.0)


# --- pool fee comes from pair data ---------------------------------------------------------


def test_pool_fee_fraction_from_pair_fee_bps():
    assert pool_fee_fraction(5) == pytest.approx(0.0005)
    assert pool_fee_fraction(30) == pytest.approx(0.003)
    assert pool_fee_fraction(100) == pytest.approx(0.01)
    assert pool_fee_fraction(1) == pytest.approx(0.0001)


@pytest.mark.parametrize("bad", [None, float("nan"), -1, "5"])
def test_pool_fee_fraction_refuses_missing_data_rather_than_guessing(bad):
    with pytest.raises(ValueError):
        pool_fee_fraction(bad)


def flat_series(tvl, start=D(2024, 1, 1), days=400):
    return LiquiditySeries([start + i * DAY for i in range(days)], [tvl] * days)


def test_model_uses_the_fee_tier_it_is_given():
    t = D(2024, 6, 1)
    cheap = DexCostModel(DexCostParams(pool_fee_bps=5, gas_usd=0.0, stop_slippage_penalty=0.0), flat_series(1e12))
    dear = DexCostModel(DexCostParams(pool_fee_bps=30, gas_usd=0.0, stop_slippage_penalty=0.0), flat_series(1e12))
    # with enormous liquidity the impact is ~0, so the difference is exactly the fee gap per swap
    diff = dear.swap_cost_fraction(t, 1000.0) - cheap.swap_cost_fraction(t, 1000.0)
    assert diff == pytest.approx(0.0025, abs=1e-9)


# --- price impact from pool liquidity --------------------------------------------------------


def test_price_impact_constant_product_hand_value():
    # x*y=k with the quote side holding half the TVL: buying with dY moves the average price by dY / Y
    # = 2 * notional / TVL. $5,000 into a $1,000,000 pool: 2 * 5000 / 1e6 = 0.01 (100 bps).
    assert price_impact_fraction(5_000, 1_000_000) == pytest.approx(0.01, abs=1e-15)


def test_price_impact_scales():
    base = price_impact_fraction(1_000, 500_000)
    assert price_impact_fraction(2_000, 500_000) == pytest.approx(2 * base)
    assert price_impact_fraction(1_000, 1_000_000) == pytest.approx(base / 2)
    # concentration factor: the in-range depth is this many times the constant-product depth
    assert price_impact_fraction(1_000, 500_000, concentration_factor=10) == pytest.approx(base / 10)


@pytest.mark.parametrize("tvl", [0, -5, float("nan")])
def test_price_impact_refuses_unusable_liquidity(tvl):
    with pytest.raises(ValueError):
        price_impact_fraction(1_000, tvl)


def test_max_swap_within_impact_is_inverse_of_price_impact():
    tvl, budget, conc = 650_000.0, 0.0003, 1.0
    s = max_swap_within_impact(tvl, budget, conc)
    assert s == pytest.approx(97.5)  # 0.0003 * 650000 / 2
    assert price_impact_fraction(s, tvl, conc) == pytest.approx(budget)
    assert max_swap_within_impact(tvl, budget, 20.0) == pytest.approx(20 * s)


# --- gas, stop penalty, multiplier -------------------------------------------------------------


def test_gas_is_a_parameter_divided_by_the_swap_size():
    t = D(2024, 6, 1)
    model = DexCostModel(DexCostParams(pool_fee_bps=5, gas_usd=0.05, stop_slippage_penalty=0.0), flat_series(1e15))
    # impact is 1e-11 at this depth (below the tolerance); fee 0.0005; gas 0.05 / 5000 = 1e-5
    assert model.swap_cost_fraction(t, 5_000) == pytest.approx(0.0005 + 1e-5, abs=1e-9)
    bigger_gas = DexCostModel(DexCostParams(pool_fee_bps=5, gas_usd=5.0, stop_slippage_penalty=0.0), flat_series(1e15))
    assert bigger_gas.swap_cost_fraction(t, 5_000) == pytest.approx(0.0005 + 1e-3, abs=1e-9)


def test_stop_penalty_applies_only_to_the_forced_stop_swap():
    t = D(2024, 6, 1)
    model = DexCostModel(DexCostParams(pool_fee_bps=5, gas_usd=0.0, stop_slippage_penalty=0.001), flat_series(1e15))
    normal = model.swap_cost_fraction(t, 5_000)
    forced = model.swap_cost_fraction(t, 5_000, forced_stop=True)
    assert forced - normal == pytest.approx(0.001, abs=1e-12)


# Hand example used by several tests: fee 5 bps, TVL $1,000,000, swap $5,000, gas $0.05, stop penalty 10 bps.
#   impact = 2 * 5000 / 1e6 = 0.01 ; gas = 0.05 / 5000 = 0.00001 ; swap = 0.0005 + 0.01 + 0.00001 = 0.01051
#   winner round trip = 2 * 0.01051 = 0.02102 ; loser = 0.02102 + 0.001 = 0.02202
#   stop distance 2% = 0.02 -> c_win = 1.051 R, c_loss = 1.101 R
HAND_PARAMS = dict(pool_fee_bps=5, gas_usd=0.05, stop_slippage_penalty=0.001)
SWAP = Fraction(1051, 100000)
WIN_RT = 2 * SWAP
LOSS_RT = 2 * SWAP + Fraction(1, 1000)


def test_round_trip_hand_example():
    t = D(2024, 6, 1)
    model = DexCostModel(DexCostParams(**HAND_PARAMS), flat_series(1_000_000))
    assert model.swap_cost_fraction(t, 5_000) == pytest.approx(float(SWAP), abs=1e-12)
    assert model.round_trip_cost_fraction(t, t, 5_000, "target") == pytest.approx(float(WIN_RT), abs=1e-12)
    assert model.round_trip_cost_fraction(t, t, 5_000, "stop") == pytest.approx(float(LOSS_RT), abs=1e-12)
    with pytest.raises(ValueError):
        model.round_trip_cost_fraction(t, t, 5_000, "something else")


def test_trade_costs_in_r_and_break_even_hand_example():
    t = D(2024, 6, 1)
    model = DexCostModel(DexCostParams(**HAND_PARAMS), flat_series(1_000_000))
    costs = model.trade_costs(t, t, 5_000, stop_distance_fraction=0.02)
    assert isinstance(costs, TradeCosts)
    assert costs.c_win == pytest.approx(1.051, abs=1e-9)
    assert costs.c_loss == pytest.approx(1.101, abs=1e-9)
    be = break_even_for_trades([costs], target_r=3)
    assert isinstance(be, BreakEven)
    assert be.p_break_even == pytest.approx(float(exact_p_be(3, Fraction(1051, 1000), Fraction(1101, 1000))), abs=1e-9)
    assert be.p_gross == pytest.approx(0.25)
    assert be.trades == 1


def test_break_even_for_trades_averages_per_trade_costs():
    a = TradeCosts(c_win=0.1, c_loss=0.2)
    b = TradeCosts(c_win=0.3, c_loss=0.4)
    be = break_even_for_trades([a, b], target_r=3)
    assert be.c_win == pytest.approx(0.2)
    assert be.c_loss == pytest.approx(0.3)
    assert be.p_break_even == pytest.approx(float(exact_p_be(3, Fraction(2, 10), Fraction(3, 10))))
    assert be.trades == 2
    with pytest.raises(ValueError):
        break_even_for_trades([], target_r=3)


def test_cost_multiplier_sweep_0x_1x_2x():
    t = D(2024, 6, 1)
    base = DexCostParams(**HAND_PARAMS)
    series = flat_series(1_000_000)
    c0, c1, c2 = (DexCostModel(base.with_multiplier(m), series).trade_costs(t, t, 5_000, 0.02) for m in (0, 1, 2))
    assert (c0.c_win, c0.c_loss) == (0.0, 0.0)
    assert c2.c_win == pytest.approx(2 * c1.c_win)
    assert c2.c_loss == pytest.approx(2 * c1.c_loss)
    # at 0x the break-even is the gross figure
    assert break_even_for_trades([c0], 3).p_break_even == pytest.approx(0.25)
    # and it rises with the multiplier
    p = [break_even_for_trades([c], 3).p_break_even for c in (c0, c1, c2)]
    assert p[0] < p[1] < p[2]


def test_params_reject_bad_values():
    with pytest.raises(ValueError):
        DexCostParams(pool_fee_bps=5, gas_usd=-1)
    with pytest.raises(ValueError):
        DexCostParams(pool_fee_bps=5, concentration_factor=0)
    with pytest.raises(ValueError):
        DexCostParams(pool_fee_bps=5, cost_multiplier=-1)
    with pytest.raises(ValueError):
        DexCostParams(pool_fee_bps=None)


# --- liquidity as it was at each time: no lookahead --------------------------------------------


def test_liquidity_is_the_last_known_sample_not_a_later_one():
    s = LiquiditySeries([D(2024, 1, 1), D(2024, 1, 2), D(2024, 1, 3)], [100.0, 200.0, 300.0])
    # The sample stamped Jan 2 covers the day Jan 2; it is usable once that day is over (Jan 3 00:00).
    assert s.at(D(2024, 1, 3)) == 200.0
    assert s.at(D(2024, 1, 3, 12)) == 200.0
    assert s.at(D(2024, 1, 4)) == 300.0


def test_sample_is_not_usable_during_the_day_it_describes():
    s = LiquiditySeries([D(2024, 1, 1)], [100.0])
    assert s.at(D(2024, 1, 1, 0)) is None
    assert s.at(D(2024, 1, 1, 23, 59)) is None
    assert s.at(D(2024, 1, 2)) == 100.0


def test_today_value_is_never_applied_to_the_past():
    # only a recent sample exists: older times have no liquidity, they do not borrow it
    s = LiquiditySeries([D(2026, 12, 1)], [650_000.0])
    assert s.at(D(2023, 6, 1)) is None
    assert s.at(D(2025, 1, 1)) is None


def test_before_first_sample_is_unavailable():
    s = LiquiditySeries([D(2023, 8, 28), D(2023, 8, 29)], [5.0, 6.0])
    assert s.at(D(2023, 8, 28)) is None
    assert s.at(D(2021, 9, 1)) is None


def test_stale_sample_is_unavailable_rather_than_carried_forward():
    s = LiquiditySeries([D(2024, 1, 1)], [100.0], max_staleness=dt.timedelta(days=7))
    assert s.at(D(2024, 1, 5)) == 100.0
    assert s.at(D(2024, 1, 8)) == 100.0  # exactly 7 days after the sample's end
    assert s.at(D(2024, 1, 8, 1)) is None
    wide = LiquiditySeries([D(2024, 1, 1)], [100.0], max_staleness=dt.timedelta(days=200))
    assert wide.at(D(2024, 6, 1)) == 100.0


def test_future_values_never_change_a_past_answer():
    stamps = [D(2024, 1, 1) + i * DAY for i in range(60)]
    base = [1_000_000.0 + 1000 * i for i in range(60)]
    spiked = base[:30] + [1e12] * 30  # wildly different future
    full = LiquiditySeries(stamps, spiked)
    for cut in (10, 20, 29, 30):
        t = stamps[cut]
        truncated = LiquiditySeries(stamps[:cut], spiked[:cut])
        assert full.at(t) == truncated.at(t)
        original = LiquiditySeries(stamps, base)
        assert full.at(t) == original.at(t)


def test_cost_at_a_time_ignores_later_liquidity():
    stamps = [D(2024, 1, 1) + i * DAY for i in range(60)]
    params = DexCostParams(**HAND_PARAMS)
    calm = DexCostModel(params, LiquiditySeries(stamps, [1_000_000.0] * 60))
    future_drain = DexCostModel(params, LiquiditySeries(stamps, [1_000_000.0] * 30 + [1.0] * 30))
    t = D(2024, 1, 20)
    assert future_drain.swap_cost_fraction(t, 5_000) == calm.swap_cost_fraction(t, 5_000)
    # After the drain the cost does change, so the series is really being read
    t2 = D(2024, 2, 20)
    assert future_drain.swap_cost_fraction(t2, 5_000) > calm.swap_cost_fraction(t2, 5_000)


def test_model_raises_when_liquidity_is_unavailable():
    model = DexCostModel(DexCostParams(**HAND_PARAMS), LiquiditySeries([D(2024, 1, 1)], [1e6]))
    with pytest.raises(LiquidityUnavailable):
        model.swap_cost_fraction(D(2023, 1, 1), 1_000)
    with pytest.raises(LiquidityUnavailable):
        model.max_swap(D(2023, 1, 1), 0.0003)


def test_round_trip_reads_liquidity_at_each_swap_time():
    stamps = [D(2024, 1, 1) + i * DAY for i in range(10)]
    tvl = [1_000_000.0] * 5 + [500_000.0] * 5
    params = DexCostParams(pool_fee_bps=5, gas_usd=0.0, stop_slippage_penalty=0.0)
    model = DexCostModel(params, LiquiditySeries(stamps, tvl))
    entry, exit_ = D(2024, 1, 3), D(2024, 1, 9)
    # entry impact 2*1000/1e6 = 0.002, exit impact 2*1000/5e5 = 0.004, plus 2 * 0.0005 fee
    got = model.round_trip_cost_fraction(entry, exit_, 1_000, "target")
    assert got == pytest.approx(0.001 + 0.002 + 0.004, abs=1e-12)


def test_liquidity_series_input_checks():
    with pytest.raises(ValueError):
        LiquiditySeries([D(2024, 1, 1)], [1.0, 2.0])
    with pytest.raises(ValueError):
        LiquiditySeries([D(2024, 1, 2), D(2024, 1, 1)], [1.0, 2.0])  # not sorted
    with pytest.raises(ValueError):
        LiquiditySeries([D(2024, 1, 1)], [float("nan")])
    # empty series is allowed and always unavailable
    assert LiquiditySeries([], []).at(D(2024, 1, 1)) is None


def test_model_max_swap_uses_liquidity_at_the_time():
    stamps = [D(2024, 1, 1) + i * DAY for i in range(10)]
    model = DexCostModel(DexCostParams(**HAND_PARAMS), LiquiditySeries(stamps, [650_000.0] * 10))
    assert model.max_swap(D(2024, 1, 5), 0.0003) == pytest.approx(97.5)
    assert math.isfinite(model.max_swap(D(2024, 1, 5), 0.002))
