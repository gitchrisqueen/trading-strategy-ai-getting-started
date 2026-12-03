"""Tests for the cost sweep and capacity report (task B03). Expected values are worked out by hand."""

import datetime as dt
import math

import pytest

from strategies.supply_demand_v1.dex_cost_model import LiquiditySeries
from strategies.supply_demand_v1.dex_cost_sweep import (
    PoolInput,
    capacity_report,
    format_capacity,
    format_sweep,
    period_key,
    plan_reference_line,
    position_notional,
    run_sweep,
)

D = dt.datetime
DAY = dt.timedelta(days=1)


def pool(tvl_by_day, fee_bps=5, name="TEST/USDC 0.05%", start=D(2024, 1, 1), bars_per_day=6):
    stamps = [start + i * DAY for i in range(len(tvl_by_day))]
    # decision times: every 4h from the second day on, so every one has a complete daily sample before it
    times = [
        start + DAY + i * DAY + dt.timedelta(hours=4 * k)
        for i in range(len(tvl_by_day) - 1)
        for k in range(bars_per_day)
    ]
    return PoolInput(name, fee_bps, LiquiditySeries(stamps, tvl_by_day), times)


def test_position_notional_is_risk_based_and_capped():
    # 1% of $10,000 = $100 risk; a 2% stop gives $5,000 notional, under the 1x cap of $10,000
    assert position_notional(10_000, 0.02, 0.01, 1.0) == pytest.approx(5_000)
    # a 0.4% stop would need $25,000, so the 1x cap binds
    assert position_notional(10_000, 0.004, 0.01, 1.0) == pytest.approx(10_000)


def test_period_keys():
    assert period_key(D(2024, 5, 3), "year") == "2024"
    assert period_key(D(2024, 5, 3), "quarter") == "2024-Q2"
    assert period_key(D(2024, 12, 31), "quarter") == "2024-Q4"
    with pytest.raises(ValueError):
        period_key(D(2024, 1, 1), "month")


def test_sweep_matches_hand_example():
    # fee 5 bps, TVL $1,000,000, swap $5,000 (equity 10k, 1% risk, 2% stop), gas $0.05, stop penalty 10 bps:
    # swap 0.01051; winner round trip 0.02102 -> 1.051R; loser 0.02202 -> 1.101R at 2% stop.
    # 3R: p_be = 2.101 / (3 - 1.051 + 2.101) = 2.101 / 4.051 -> hand value below.
    rows = run_sweep([pool([1_000_000.0] * 5)], period="year")
    by_m = {r.multiplier: r for r in rows}
    assert set(by_m) == {0.0, 1.0, 2.0}
    one = by_m[1.0]
    assert one.c_win == pytest.approx(1.051, abs=1e-9)
    assert one.c_loss == pytest.approx(1.101, abs=1e-9)
    assert one.p_break_even == pytest.approx(2.101 / (3 - 1.051 + 2.101), abs=1e-9)
    assert one.notional_usd == pytest.approx(5_000)
    # 0x is the gross break-even, 25% at 3R
    assert by_m[0.0].p_break_even == pytest.approx(0.25)
    assert by_m[0.0].c_win == 0.0
    # 2x doubles both costs: c_win 2.102, c_loss 2.202, p = 3.202 / (3 - 2.102 + 3.202)
    two = by_m[2.0]
    assert two.c_win == pytest.approx(2.102, abs=1e-9)
    assert two.p_break_even == pytest.approx(3.202 / (3 - 2.102 + 3.202), abs=1e-9)
    assert by_m[0.0].p_break_even < one.p_break_even < two.p_break_even


def test_sweep_counts_but_does_not_fill_bars_without_liquidity():
    # liquidity samples exist only from Jan 1; decision times before Jan 2 00:00 cannot use any
    p = pool([1_000_000.0] * 3)
    early = [D(2023, 6, 1), D(2023, 6, 2)]
    p = PoolInput(p.name, p.fee_bps, p.liquidity, early + list(p.decision_times))
    rows = {(r.period, r.multiplier): r for r in run_sweep([p], period="year")}
    assert rows[("2023", 1.0)].usable == 0
    assert rows[("2023", 1.0)].decision_times == 2
    assert rows[("2023", 1.0)].p_break_even is None
    assert rows[("2024", 1.0)].usable == rows[("2024", 1.0)].decision_times


def test_sweep_uses_thin_liquidity_it_is_given():
    thin = run_sweep([pool([50_000.0] * 5)])
    deep = run_sweep([pool([5_000_000.0] * 5)])
    t1 = [r for r in thin if r.multiplier == 1.0][0]
    d1 = [r for r in deep if r.multiplier == 1.0][0]
    assert t1.p_break_even > d1.p_break_even
    # impact on $5,000 into $50,000 TVL = 2 * 5000 / 50000 = 20% per swap: the stop-distance is dwarfed
    assert t1.c_win > 10


def test_no_win_rate_can_break_even_prints_none():
    from strategies.supply_demand_v1.dex_cost_sweep import _p_be_or_none, _pct

    # R - c_win + 1 + c_loss <= 0: the winner's cost eats the target and the loser's cost does not offset it
    assert math.isinf(_p_be_or_none(1.0, 5.0, 0.0))
    assert _p_be_or_none(3.0, 0.0, 0.0) == pytest.approx(0.25)
    assert _pct(math.inf) == "none"
    assert _pct(None) == "n/a"
    assert _pct(0.279) == "27.9%"


def test_concentration_factor_lowers_cost():
    base = run_sweep([pool([200_000.0] * 5)], concentration_factor=1.0)
    conc = run_sweep([pool([200_000.0] * 5)], concentration_factor=20.0)
    b = [r for r in base if r.multiplier == 1.0][0]
    c = [r for r in conc if r.multiplier == 1.0][0]
    assert c.c_win < b.c_win


def test_capacity_hand_values():
    # TVL $650,000: at 3 bps budget the largest swap is 0.0003 * 650000 / 2 = $97.50; at 20 bps $650.
    rows = capacity_report(
        [pool([650_000.0] * 5)], concentration_factors=(1.0, 10.0), position_usd=5_000, period="year"
    )
    one = [r for r in rows if r.concentration_factor == 1.0][0]
    ten = [r for r in rows if r.concentration_factor == 10.0][0]
    assert one.max_swap_usd[0.0003] == pytest.approx(97.5)
    assert one.max_swap_usd[0.002] == pytest.approx(650.0)
    assert ten.max_swap_usd[0.002] == pytest.approx(6_500.0)
    assert one.position_fits_share == 0.0  # $5,000 does not fit in $650
    assert ten.position_fits_share == 1.0  # $5,000 fits in $6,500
    assert one.median_tvl_usd == pytest.approx(650_000.0)
    assert one.min_tvl_usd == pytest.approx(650_000.0)


def test_capacity_follows_liquidity_over_time_by_quarter():
    start = D(2024, 1, 1)
    days = 182
    tvl = [1_000_000.0 if i < 91 else 100_000.0 for i in range(days)]
    rows = capacity_report(
        [pool(tvl, start=start)], concentration_factors=(1.0,), position_usd=5_000, period="quarter"
    )
    q = {r.period: r for r in rows}
    assert q["2024-Q1"].median_tvl_usd == pytest.approx(1_000_000.0)
    assert q["2024-Q2"].median_tvl_usd == pytest.approx(100_000.0)
    assert q["2024-Q1"].max_swap_usd[0.002] > q["2024-Q2"].max_swap_usd[0.002]


def test_capacity_with_no_liquidity_is_none():
    p = PoolInput("X", 5, LiquiditySeries([], []), [D(2024, 1, 1)])
    row = capacity_report([p], concentration_factors=(1.0,), period="year")[0]
    assert row.usable == 0
    assert row.median_tvl_usd is None
    assert row.max_swap_usd[0.0003] is None
    assert row.position_fits_share is None


def test_formatters_and_plan_reference_line():
    rows = run_sweep([pool([1_000_000.0] * 5)])
    text = format_sweep(rows, 3.0)
    assert "Break-even win rate at 3R" in text
    assert "| 0x |" in text and "| 1x |" in text and "| 2x |" in text
    cap = capacity_report([pool([650_000.0] * 5)], concentration_factors=(1.0,), period="year")
    out = format_capacity(cap, (0.0003, 0.002), 5_000)
    assert "$97.5" in out and "$650" in out  # under $100 it shows one decimal
    # the plan's 4h-on-majors row: 27.9% at 3R
    assert "27.9%" in plan_reference_line(3.0)
