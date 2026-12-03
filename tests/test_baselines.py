"""Baselines for V1 (task B06): buy-and-hold, random entry, the exit simulator and the replay check

All on synthetic price paths with known answers. No Trading Strategy framework, no network, no key.
"""

import dataclasses
import json
import math

import numpy as np
import pandas as pd
import pytest

from strategies.supply_demand_v1 import baselines as b
from strategies.supply_demand_v1 import v1_rules as rules
from strategies.supply_demand_v1.dex_cost_model import DexCostModel, DexCostParams, LiquiditySeries

START = pd.Timestamp("2024-01-01")  # a Monday, midnight UTC: a 4h decision time
M15 = pd.Timedelta(minutes=15)


def series_from(opens, highs=None, lows=None, start=START, closes=None, drop=()):
    """A 15m series. Without highs and lows, each candle's range is just its open."""
    opens = np.asarray(opens, dtype=float)
    highs = opens.copy() if highs is None else np.asarray(highs, dtype=float)
    lows = opens.copy() if lows is None else np.asarray(lows, dtype=float)
    closes = opens.copy() if closes is None else np.asarray(closes, dtype=float)
    idx = pd.date_range(start, periods=len(opens), freq="15min")
    frame = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes}, index=idx)
    if drop:
        frame = frame.drop(frame.index[list(drop)])
    return b.PriceSeries.from_frame(frame)


def model(tvl=50_000_000.0, fee_bps=5.0, gas=0.05, penalty=0.001, start=START - pd.Timedelta(days=30), days=400):
    stamps = [(start + pd.Timedelta(days=i)).to_pydatetime() for i in range(days)]
    return DexCostModel(DexCostParams(pool_fee_bps=fee_bps, gas_usd=gas, stop_slippage_penalty=penalty),
                        LiquiditySeries(stamps, [tvl] * days))


def zero_cost_model():
    return model(tvl=1e18, fee_bps=0.0, gas=0.0, penalty=0.0)


# --- reference simulator: written candle by candle, independent of the one under test ----------------

def reference_exit(times, O, H, entry_i, stop, target, be_at_r=2.0):
    entry = O[entry_i]
    risk = entry - stop
    cur = stop
    moved = False
    four_h = pd.Timedelta(hours=4)
    t0 = times[entry_i]
    nxt = t0 + four_h
    seen = [entry_i]  # indices processed so far

    def decide(at):
        nonlocal cur, moved
        if cur >= entry:
            return
        usable = [k for k in seen if times[k] <= at - M15]
        last = [k for k in seen if times[k] <= at][-1]
        if not usable:
            return
        highest = max(H[k] for k in usable)
        if highest - entry >= be_at_r * risk and O[last] > entry:
            cur, moved = entry, True

    for j in range(entry_i + 1, len(O)):
        while nxt < times[j]:
            decide(nxt)
            nxt += four_h
        p = O[j]
        if p <= cur:
            return j, p, "breakeven_stop" if moved else "stop"
        if p >= target:
            return j, p, "target"
        seen.append(j)
        if times[j] == nxt:
            decide(nxt)
            nxt += four_h
    return None


# --- the exit simulator: the first run's mechanics ------------------------------------------------

def test_a_falling_path_must_hit_the_stop_at_the_first_open_at_or_below_it():
    # entry 100, stop 98 (R = 2). Opens fall by 0.5 each candle: 100, 99.5, 99, 98.5, 98 -> stop at the 5th candle
    s = series_from(100 - 0.5 * np.arange(40))
    r = b.simulate_long_exit(s, 0, stop=98.0, target=106.0)
    assert (r.reason, r.exit_index, r.exit_price) == (rules.EXIT_STOP, 4, 98.0)
    assert r.gross_r == pytest.approx(-1.0)
    assert r.exit_time == START + 4 * M15 and r.hold == 4 * M15


def test_a_stop_gapped_through_fills_at_the_open_below_the_stop():
    # price opens above the stop, then the next 15m candle opens well below it: the fill is at that open, worse than -1R
    s = series_from([100, 99, 98.5, 95, 95, 95])
    r = b.simulate_long_exit(s, 0, stop=98.0, target=110.0)
    assert r.reason == rules.EXIT_STOP and r.exit_price == 95.0
    assert r.gross_r == pytest.approx(-2.5)  # (95 - 100) / 2


def test_a_wick_through_the_stop_that_closes_back_does_not_trigger():
    # lows pierce the stop at 98 in candle 2, but every open stays above it: the framework reads opens only
    opens = [100, 100, 100, 100, 100, 101, 104, 107]
    lows = [100, 100, 90, 100, 100, 101, 104, 107]
    s = series_from(opens, lows=lows)
    r = b.simulate_long_exit(s, 0, stop=98.0, target=106.0)
    assert r.reason == rules.EXIT_TARGET and r.exit_index == 7 and r.exit_price == 107.0


def test_a_wick_through_the_target_does_not_trigger_and_the_target_fills_at_the_open():
    opens = [100, 101, 101, 101, 106.5, 101]
    highs = [100, 101, 120, 101, 106.5, 101]
    s = series_from(opens, highs=highs)
    r = b.simulate_long_exit(s, 0, stop=98.0, target=106.0)
    assert (r.reason, r.exit_index, r.exit_price) == (rules.EXIT_TARGET, 4, 106.5)
    assert r.gross_r == pytest.approx(3.25)


def test_the_entry_candle_itself_is_never_checked():
    s = series_from([100, 50, 50])
    r = b.simulate_long_exit(s, 0, stop=98.0, target=110.0)
    assert r.exit_index == 1  # the first check is the next candle's open


def test_stop_wins_a_tie_with_the_target():
    # a degenerate case: one open is at or below the stop and at or above the target
    s = series_from([100, 97, 97])
    assert b.simulate_long_exit(s, 0, stop=98.0, target=96.0).reason == rules.EXIT_STOP


def test_breakeven_moves_at_the_decision_time_after_2r_and_exits_at_the_open_below_entry():
    # entry 100, stop 98 (R = 2); a high of 104.5 (>= 2R = 4) is reached in the first 4h; at 04:00 (candle 16) price
    # is above entry, so the stop moves to 100. It then falls: the first open at or below 100 exits as breakeven_stop.
    opens = np.full(80, 101.0)
    opens[0] = 100.0
    highs = opens.copy()
    highs[5] = 104.5
    opens[40:] = 99.0  # from candle 40 (10:00) price opens below entry
    s = series_from(opens, highs=highs)
    r = b.simulate_long_exit(s, 0, stop=98.0, target=120.0)
    assert r.reason == rules.EXIT_BREAKEVEN and r.exit_index == 40 and r.exit_price == 99.0
    assert r.stop_moves == ((START + pd.Timedelta(hours=4), 100.0),)
    assert r.gross_r == pytest.approx(-0.5)


def test_breakeven_does_not_move_when_price_is_at_or_below_entry_at_the_decision_time():
    opens = np.full(80, 101.0)
    opens[0] = 100.0
    highs = opens.copy()
    highs[5] = 104.5
    opens[16] = 100.0  # at the 04:00 decision price is not above entry: no move
    opens[17:] = 99.0  # and at 08:00 it is below entry: still no move
    opens[60:] = 97.0
    s = series_from(opens, highs=highs)
    r = b.simulate_long_exit(s, 0, stop=98.0, target=120.0)
    assert r.reason == rules.EXIT_STOP and r.stop_moves == () and r.exit_index == 60


def test_breakeven_needs_the_high_to_have_closed_before_the_decision_time():
    # the 2R high is in the candle that opens at 03:45 and closes at 04:00: it has closed by the 04:00 decision
    opens = np.full(80, 101.0)
    opens[0] = 100.0
    highs = opens.copy()
    highs[15] = 105.0
    opens[40:] = 99.0
    r = b.simulate_long_exit(series_from(opens, highs=highs), 0, stop=98.0, target=120.0)
    assert r.reason == rules.EXIT_BREAKEVEN and r.stop_moves[0][0] == START + pd.Timedelta(hours=4)
    # a high in the candle that opens at 04:00 is not known at 04:00: the move waits for 08:00
    highs2 = np.full(80, 101.0)
    highs2[16] = 105.0
    r2 = b.simulate_long_exit(series_from(opens, highs=highs2), 0, stop=98.0, target=120.0)
    assert r2.reason == rules.EXIT_BREAKEVEN and r2.stop_moves == ((START + pd.Timedelta(hours=8), 100.0),)


def test_a_trade_still_open_at_the_end_of_the_series_has_no_result():
    s = series_from(np.full(30, 100.0))
    assert b.simulate_long_exit(s, 0, stop=98.0, target=110.0) is None


def test_a_gap_in_the_series_is_decided_by_the_first_candle_after_it():
    # candles 3 to 5 are missing; the price at the first candle after the gap is below the stop
    opens = [100, 100, 100, 100, 100, 100, 90, 90]
    s = series_from(opens, drop=(3, 4, 5))
    r = b.simulate_long_exit(s, 0, stop=98.0, target=110.0)
    assert r.reason == rules.EXIT_STOP and r.exit_time == START + 6 * M15 and r.exit_price == 90.0


def test_the_simulator_agrees_with_an_independent_candle_by_candle_reference_on_random_walks():
    rng = np.random.default_rng(7)
    checked = exits = moved = 0
    for _ in range(150):
        n = 16 * 12
        steps = rng.normal(0, 0.0035, n)
        opens = 100 * np.exp(np.cumsum(steps))
        spread = np.abs(rng.normal(0, 0.003, n))
        highs, lows = opens * (1 + spread), opens * (1 - spread)
        drop = tuple(sorted(rng.choice(np.arange(1, n), size=int(rng.integers(0, 6)), replace=False)))
        s = series_from(opens, highs=highs, lows=lows, drop=drop)
        times = list(s.times_ts)
        for _ in range(4):
            entry_i = int(rng.choice(s.decision_indices[:6]))
            entry = s.open[entry_i]
            d = rng.uniform(0.004, 0.02)
            stop = entry * (1 - d)
            target = entry + rng.uniform(1.5, 6) * (entry - stop)
            got = b.simulate_long_exit(s, entry_i, stop=stop, target=target)
            want = reference_exit(times, s.open, s.high, entry_i, stop, target)
            checked += 1
            if want is None:
                assert got is None
                continue
            exits += 1
            assert got is not None
            assert (got.exit_index, got.exit_price, got.reason) == want
            moved += bool(got.stop_moves)
    assert checked == 600 and exits > 300 and moved > 20  # the walks must exercise exits and breakeven moves


def test_the_breakeven_rule_is_the_one_in_v1_rules():
    p = b.V1_DEFAULTS
    # the simulator reads its breakeven threshold and the rule itself from the parameters
    s = series_from([100] + [101] * 20 + [97] * 40, highs=[100] + [103] * 20 + [97] * 40)
    low = dataclasses.replace(p, breakeven_at_r=1.0)
    assert b.simulate_long_exit(s, 0, stop=98.0, target=130.0, parameters=low).reason == rules.EXIT_BREAKEVEN
    assert b.simulate_long_exit(s, 0, stop=98.0, target=130.0, parameters=p).reason == rules.EXIT_STOP


# --- the replay check ------------------------------------------------------------------------------

def logged_trades(s, count, rng):
    """Trade-log rows made by the reference simulator, in the log's column names."""
    rows = []
    times = list(s.times_ts)
    tries = 0
    while len(rows) < count and tries < 500:
        tries += 1
        entry_i = int(rng.choice(s.decision_indices[:20]))
        entry = float(s.open[entry_i])
        stop = entry * (1 - rng.uniform(0.005, 0.02))
        target = entry + rng.uniform(2, 5) * (entry - stop)
        want = reference_exit(times, s.open, s.high, entry_i, stop, target)
        if want is None:
            continue
        j, px, reason = want
        rows.append({"position_id": len(rows) + 1, "entry_time": times[entry_i].isoformat(), "entry_price": entry,
                     "initial_stop": stop, "target": target, "exit_time": times[j].isoformat(), "exit_price": px,
                     "exit_reason": reason, "gross_r": (px - entry) / (entry - stop)})
    return rows


def test_replay_reproduces_every_logged_exit_and_reports_a_tampered_one():
    rng = np.random.default_rng(11)
    n = 16 * 40
    opens = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    s = series_from(opens, highs=opens * 1.002, lows=opens * 0.998)
    rows = logged_trades(s, 12, rng)
    assert len(rows) == 12
    report = b.replay_exits(rows, s)
    assert report.total == 12 and report.reproduced == 12 and report.not_reproduced == []
    assert report.max_abs_gross_r_difference <= b.REPLAY_GROSS_R_TOLERANCE
    assert report.entry_price_differences == ()
    shifted = [dict(r, entry_price=r["entry_price"] * 1.0001) if r["position_id"] == 2 else r for r in rows]
    flagged = b.replay_exits(shifted, s).entry_price_differences
    assert [pid for pid, _ in flagged] == [2] and flagged[0][1] == pytest.approx(1e-4, rel=1e-3)

    rows[3] = dict(rows[3], exit_reason="target" if rows[3]["exit_reason"] != "target" else "stop")
    rows[5] = dict(rows[5], gross_r=rows[5]["gross_r"] + 0.01)
    rows[7] = dict(rows[7], exit_time="2023-12-31T23:45:00")
    report = b.replay_exits(rows, s)
    assert report.total == 12 and report.reproduced == 9  # none dropped silently
    assert sorted(r.position_id for r in report.not_reproduced) == [4, 6, 8]
    assert all(r.why for r in report.not_reproduced)


def test_replay_reports_a_logged_entry_that_is_not_in_the_series():
    s = series_from(np.full(64, 100.0))
    row = {"position_id": 1, "entry_time": "2030-01-01T00:00:00", "entry_price": 100.0, "initial_stop": 98.0,
           "target": 106.0, "exit_time": "2030-01-02T00:00:00", "exit_price": 98.0, "exit_reason": "stop",
           "gross_r": -1.0}
    report = b.replay_exits([row], s)
    assert report.total == 1 and report.reproduced == 0 and "not in the price series" in report.not_reproduced[0].why


# --- an entry at a decision time with no 15m candle (task B08) ----------------------------------------
# A DEX 15m series has no candle for a quarter hour with no swap. The framework prices an entry at decision time T
# with the open of the 4h candle at T: the first swap in [T, T + 4h), which is the open of the first 15m candle at or
# after T inside that 4h candle.

def test_an_entry_at_a_decision_time_with_no_candle_is_placed_on_the_first_candle_of_its_4h_candle():
    opens = np.arange(100.0, 164.0)
    s = series_from(opens, drop=range(16, 21))  # 04:00 to 05:00 missing; 05:15 is the first candle after 04:00
    t = START + pd.Timedelta(hours=4)
    with pytest.raises(KeyError):
        s.index_of(t)  # the exact lookup stays strict
    i, moved = s.entry_index_of(t)
    assert moved and s.times_ts[i] == START + 21 * M15 and s.open[i] == 121.0
    assert s.entry_index_of(START + pd.Timedelta(hours=8)) == (s.index_of(START + pd.Timedelta(hours=8)), False)


def test_an_entry_with_no_candle_in_its_4h_candle_or_off_a_decision_time_is_still_an_error():
    s = series_from(np.full(64, 100.0), drop=range(16, 32))  # the whole 4h candle at 04:00 is missing
    with pytest.raises(KeyError, match="no 15m candle opens"):
        s.entry_index_of(START + pd.Timedelta(hours=4))
    s = series_from(np.full(64, 100.0), drop=(17,))
    with pytest.raises(KeyError, match="not a 4h decision time"):
        s.entry_index_of(START + pd.Timedelta(hours=4, minutes=15))


def drop_entry_candle(s, rows, k):
    """``s`` without the candle row ``k`` entered on, and the rows with row ``k`` logged as the framework logs it there:
    entry time the decision time, entry price the open of the next candle, exit by the simulator from that candle."""
    i0 = s.index_of(rows[k]["entry_time"])
    keep = np.arange(len(s)) != i0
    frame = pd.DataFrame({"open": s.open[keep], "high": s.high[keep], "low": s.low[keep], "close": s.close[keep]},
                         index=s.times_ts[keep])
    gapped = b.PriceSeries.from_frame(frame)
    j = gapped.index_of(s.times_ts[i0 + 1])
    row = dict(rows[k])
    entry = float(gapped.open[j])
    r = b.simulate_long_exit(gapped, j, row["initial_stop"], row["target"], entry_price=entry)
    assert r is not None
    if k + 1 < len(rows):
        assert r.exit_time <= pd.Timestamp(rows[k + 1]["entry_time"])  # still one position at a time
    row.update(entry_price=entry, exit_time=r.exit_time.isoformat(), exit_price=r.exit_price, exit_reason=r.reason,
               gross_r=r.gross_r)
    return gapped, rows[:k] + [row] + rows[k + 1:], s.times_ts[i0 + 1]


def test_a_moved_entry_keeps_the_4h_decision_times_of_the_framework_for_breakeven():
    # The decision at 00:00 has no candle until 00:30, the entry candle; breakeven runs at 04:00, not at 04:30
    opens = np.full(80, 101.0)
    opens[2] = 100.0
    highs = opens.copy()
    highs[5] = 104.5
    opens[17:] = 99.0  # 04:15 opens below entry: after a move at 04:00 this is a breakeven exit
    s = series_from(opens, highs=highs, drop=(0, 1))
    i, moved = s.entry_index_of(START)
    assert moved and s.times_ts[i] == START + 2 * M15
    r = b.simulate_long_exit(s, i, stop=98.0, target=120.0)
    assert r.stop_moves == ((START + pd.Timedelta(hours=4), 100.0),)
    assert r.reason == rules.EXIT_BREAKEVEN and r.exit_time == START + 17 * M15


def test_compare_places_an_entry_with_no_candle_where_the_framework_priced_it_and_counts_it():
    s = walk(12, days=150)
    rows = strategy_rows(s, model())
    gapped, rows, placed_at = drop_entry_candle(s, rows, 0)
    placed = b._placed_from_log(rows[0], gapped)
    assert placed.entry_moved and gapped.times_ts[placed.entry_index] == placed_at
    assert gapped.open[placed.entry_index] == rows[0]["entry_price"]
    assert placed.result.hold == pd.Timestamp(rows[0]["exit_time"]) - pd.Timestamp(rows[0]["entry_time"])
    out = b.compare(rows, gapped, model(), seeds=20, base_seed=1)
    assert out["strategy"]["trades"] == len(rows)  # nothing dropped
    moved = [{"position_id": 1, "entry_time": rows[0]["entry_time"], "placed_at": placed_at.isoformat()}]
    assert out["strategy"]["entries_moved"] == {"count": 1, "trades": moved}
    assert out["replay"]["entries_moved"] == moved
    assert out["replay"]["reproduced"] == out["replay"]["total"] == len(rows)
    assert any("no 15m candle" in w for w in out["warnings"])
    full = b.compare(strategy_rows(s, model()), s, model(), seeds=20, base_seed=1)
    assert full["strategy"]["entries_moved"] == {"count": 0, "trades": []}


# --- metrics ---------------------------------------------------------------------------------------

def test_equity_metrics_by_hand():
    values = np.array([100.0, 110.0, 99.0, 121.0])
    m = b.equity_metrics(values, days=365.0)
    assert m["total_return"] == pytest.approx(0.21)
    assert m["max_drawdown"] == pytest.approx(11 / 110)
    r = values[1:] / values[:-1] - 1
    sharpe = r.mean() / r.std(ddof=1) * math.sqrt(b.PERIODS_PER_YEAR)
    assert m["sharpe"] == pytest.approx(sharpe)
    assert m["annualised_return"] == pytest.approx(0.21)  # 365 days: no scaling
    assert m["calmar"] == pytest.approx(0.21 / (11 / 110))
    assert b.equity_metrics(values, days=182.5)["annualised_return"] == pytest.approx(1.21 ** 2 - 1)


def test_equity_metrics_are_none_where_undefined():
    flat = b.equity_metrics(np.array([100.0, 100.0, 100.0]), days=1.0)
    assert flat["sharpe"] is None and flat["calmar"] is None and flat["max_drawdown"] == 0.0
    rising = b.equity_metrics(np.array([100.0, 101.0, 103.0]), days=1.0)
    assert rising["max_drawdown"] == 0.0 and rising["calmar"] is None and rising["sharpe"] > 0
    one = b.equity_metrics(np.array([100.0]), days=1.0)
    assert one["sharpe"] is None and one["total_return"] == 0.0


def test_percentile_rank_counts_a_tie_as_half_and_the_p_value_is_never_zero():
    values = np.array([1.0, 2.0, 3.0, 4.0])
    assert b.percentile_rank(values, 2.5) == pytest.approx(50.0)
    assert b.percentile_rank(values, 3.0) == pytest.approx(62.5)  # 2 below + half of 1 tie, of 4
    assert b.percentile_rank(values, 10.0) == 100.0 and b.percentile_rank(values, -1.0) == 0.0
    assert b.mc_p_value(values, 10.0) == pytest.approx(1 / 5)  # (1 + 0) / (4 + 1)
    assert b.mc_p_value(values, 3.0) == pytest.approx(3 / 5)  # (1 + 2 at least as good) / 5


def test_distribution_summary_reports_mean_median_and_the_5th_50th_95th_percentiles():
    d = b.distribution(np.arange(101, dtype=float))
    assert d["mean"] == 50.0 and d["median"] == 50.0
    assert (d["p05"], d["p50"], d["p95"]) == (5.0, 50.0, 95.0)


def test_ks_distance_by_hand():
    assert b.ks_distance([1, 2, 3], [1, 2, 3]) == 0.0
    assert b.ks_distance([1, 2], [10, 20]) == 1.0
    assert b.ks_distance([1, 2, 3, 4], [3, 4, 5, 6]) == pytest.approx(0.5)


# --- buy and hold ----------------------------------------------------------------------------------

def test_buy_and_hold_with_no_costs_is_the_price_return():
    opens = np.concatenate([np.linspace(100, 200, 16 * 10), [200.0]])
    s = series_from(opens, closes=np.concatenate([opens[1:], [210.0]]))
    bh = b.buy_and_hold(s, zero_cost_model(), equity=10_000.0)
    assert bh["usd"]["total_return"] == pytest.approx(210.0 / 100.0 - 1)  # last close prices the sale
    assert bh["usd"]["max_drawdown"] == pytest.approx(0.0)
    assert bh["asset"]["total_return"] == pytest.approx(0.0)  # holding the asset leaves its quantity unchanged
    assert bh["entry"]["time"] == START.isoformat()


def test_buy_and_hold_applies_the_cost_model_to_the_entry_and_the_exit():
    s = series_from(np.full(16 * 5 + 1, 100.0))
    m = model(tvl=1_000_000.0)
    fee, gas = 0.0005, 0.05
    c = fee + 2 * 10_000 / 1_000_000 + gas / 10_000  # entry swap on $10,000
    bh = b.buy_and_hold(s, m, equity=10_000.0)
    units = 10_000 * (1 - c) / 100
    value = units * 100
    c_out = fee + 2 * value / 1_000_000 + gas / value
    assert bh["usd"]["total_return"] == pytest.approx(value * (1 - c_out) / 10_000 - 1)
    assert bh["usd"]["total_return"] < 0
    two = b.buy_and_hold(s, m, equity=10_000.0, multiplier=2.0)
    assert two["usd"]["total_return"] < bh["usd"]["total_return"]
    zero = b.buy_and_hold(s, m, equity=10_000.0, multiplier=0.0)
    assert zero["usd"]["total_return"] == pytest.approx(0.0)


def test_buy_and_hold_in_the_asset_has_no_sharpe_or_calmar_and_no_float_noise_drawdown():
    opens = np.concatenate([np.linspace(100, 137, 16 * 7), [140.0]])
    s = series_from(opens)
    free = b.buy_and_hold(s, zero_cost_model(), equity=10_000.0)["asset"]
    assert free["max_drawdown"] == 0.0 and free["total_return"] == pytest.approx(0.0, abs=1e-12)
    assert free["sharpe"] is None and free["calmar"] is None and "constant" in free["note"]
    costly = b.buy_and_hold(s, model(tvl=1_000_000.0), equity=10_000.0)["asset"]
    assert costly["total_return"] < 0 and costly["max_drawdown"] == pytest.approx(-costly["total_return"])
    assert costly["sharpe"] is None and costly["calmar"] is None


def test_a_flat_curve_with_float_noise_has_no_sharpe_and_no_drawdown():
    noisy = 100.0 * (1 + np.array([0.0, 1e-16, -1e-16, 2e-16, 0.0]))
    m = b.equity_metrics(noisy, days=1.0)
    assert m["sharpe"] is None and m["max_drawdown"] == 0.0 and m["calmar"] is None


def test_single_trade_holds_have_no_one_position_rule_and_skip_unresolved_trades():
    s = series_from(np.concatenate([np.full(96 * 5, 100.0), np.full(96 * 5, 90.0)]))
    holds = b.single_trade_holds(s, [b.TradeSpec(0.03, 4.0)], np.random.default_rng(1), 200)
    assert 0 < len(holds) < 200  # entries on the last five days never exit
    assert all(h > 0 for h in holds)


def test_buy_and_hold_drawdown_in_usd_follows_the_marks():
    opens = np.concatenate([np.full(16, 100.0), np.full(16, 150.0), np.full(16, 75.0), np.full(17, 120.0)])
    s = series_from(opens)
    bh = b.buy_and_hold(s, zero_cost_model(), equity=1_000.0)
    assert bh["usd"]["max_drawdown"] == pytest.approx(0.5)
    assert bh["usd"]["total_return"] == pytest.approx(0.2)


# --- account accounting: sizing, costs and compounding ---------------------------------------------

def test_account_trade_pnl_matches_net_r_with_the_cap_and_the_costs():
    s = series_from(np.concatenate([[100.0], np.full(16, 103.0), [106.0], np.full(20, 106.0)]))
    zc = zero_cost_model()
    entry = b.PlacedTrade(entry_index=0, stop=98.0, result=b.simulate_long_exit(s, 0, stop=98.0, target=106.0))
    assert entry.result.reason == rules.EXIT_TARGET
    acct = b.run_account([entry], s, zc, multiplier=1.0, equity=10_000.0)
    # 1% risk over a 2% stop is a 50% notional: 5,000; the move is +6%: +300 = 3R of 100
    assert acct.trades[0]["notional"] == pytest.approx(5_000.0)
    assert acct.trades[0]["net_r"] == pytest.approx(3.0)
    assert acct.final_equity == pytest.approx(10_300.0)
    # a 0.5% stop wants 200% notional: capped at 1x equity
    tight = b.PlacedTrade(entry_index=0, stop=99.5, result=b.simulate_long_exit(s, 0, stop=99.5, target=101.5))
    capped = b.run_account([tight], s, zc, multiplier=1.0, equity=10_000.0)
    assert capped.trades[0]["notional"] == pytest.approx(10_000.0) and capped.trades[0]["capped"]


def test_net_r_follows_the_cost_multiplier_and_the_stop_penalty():
    s = series_from(np.concatenate([[100.0], np.full(16, 99.0), [97.0], np.full(20, 97.0)]))
    m = model(tvl=10_000_000.0)
    placed = b.PlacedTrade(0, 98.0, b.simulate_long_exit(s, 0, stop=98.0, target=110.0))
    assert placed.result.reason == rules.EXIT_STOP
    r0 = b.run_account([placed], s, m, 0.0, 10_000.0).trades[0]["net_r"]
    r1 = b.run_account([placed], s, m, 1.0, 10_000.0).trades[0]["net_r"]
    r2 = b.run_account([placed], s, m, 2.0, 10_000.0).trades[0]["net_r"]
    assert r0 == pytest.approx(-1.5)  # fills at 97: (97 - 100) / 2
    assert (r0 - r1) == pytest.approx(r1 - r2) and r1 < r0
    notional = 5_000.0
    cost = 2 * 0.0005 + 2 * (2 * notional / 10_000_000.0) + 2 * 0.05 / notional + 0.001  # fee, impact, gas, penalty
    assert (r0 - r1) == pytest.approx(cost / 0.02)


def test_account_curve_marks_an_open_position_to_market():
    opens = np.concatenate([np.full(16, 100.0), np.full(16, 110.0), np.full(16, 90.0), [131.0, 131.0]])
    s = series_from(opens)
    placed = b.PlacedTrade(0, 80.0, b.simulate_long_exit(s, 0, stop=80.0, target=130.0), 130.0)
    assert placed.result.reason == rules.EXIT_TARGET and placed.result.exit_index == 48
    acct = b.run_account([placed], s, zero_cost_model(), 0.0, 10_000.0, curve=True)
    # a 20% stop: notional 10,000 x 1% / 20% = 500. Marks at 00:00, 04:00, 08:00, 12:00 and the end of the series
    assert len(acct.curve) == len(s.decision_indices) + 1 == 5
    assert acct.curve[0] == pytest.approx(10_000.0)
    assert acct.curve[1] == pytest.approx(10_000.0 + 500 * 0.10)  # price 110
    assert acct.curve[2] == pytest.approx(10_000.0 - 500 * 0.10)  # price 90
    assert acct.curve[3] == pytest.approx(10_000.0 + 500 * 0.31)  # closed at 131
    assert acct.curve[4] == pytest.approx(acct.final_equity)


# --- random entry ----------------------------------------------------------------------------------

def walk(seed, days=60, drift=0.0, vol=0.003):
    rng = np.random.default_rng(seed)
    n = 96 * days
    opens = 100 * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    spread = np.abs(rng.normal(0, 0.002, n))
    return series_from(opens, highs=opens * (1 + spread), lows=opens * (1 - spread))


SPECS = [b.TradeSpec(0.02, 3.0), b.TradeSpec(0.03, 4.0), b.TradeSpec(0.015, 2.5)]


def test_same_seed_gives_the_same_result_and_a_different_seed_does_not():
    s = walk(1)
    one = b.random_entry_run(5, s, model(), SPECS, 4)
    two = b.random_entry_run(5, s, model(), SPECS, 4)
    three = b.random_entry_run(6, s, model(), SPECS, 4)
    assert one.placed == two.placed and one.mean_net_r == two.mean_net_r
    assert [p.entry_index for p in one.placed] != [p.entry_index for p in three.placed]


def test_each_run_has_the_requested_number_of_trades_on_decision_times_and_never_overlaps():
    s = walk(2, days=120)
    decisions = set(s.decision_indices.tolist())
    for seed in range(40):
        run = b.random_entry_run(seed, s, model(), SPECS, 6)
        assert len(run.placed) == 6
        spans = sorted((p.entry_index, p.result.exit_index) for p in run.placed)
        assert all(i in decisions for i, _ in spans)
        for (_, exit_a), (entry_b, _) in zip(spans, spans[1:]):
            assert exit_a <= entry_b  # one open position at a time: a new entry may follow the exit tick
        assert all(p.result is not None for p in run.placed)


def test_each_trade_takes_its_stop_and_target_from_the_strategy_distribution():
    s = walk(3, days=120)
    run = b.random_entry_run(9, s, model(), SPECS, 8)
    allowed = {(sp.stop_distance, sp.target_r) for sp in SPECS}
    for p in run.placed:
        entry = s.open[p.entry_index]
        distance = (entry - p.stop) / entry
        target_r = (p.target - entry) / (entry - p.stop)
        assert any(math.isclose(distance, d) and math.isclose(target_r, r) for d, r in allowed)


def test_a_long_in_a_falling_market_always_loses_and_in_a_rising_market_hits_its_target():
    down = series_from(100 * np.exp(-0.0008 * np.arange(16 * 60)))
    run = b.random_entry_run(1, down, zero_cost_model(), SPECS, 5)
    assert all(p.result.reason == rules.EXIT_STOP for p in run.placed)
    assert run.mean_net_r[0] < -1.0  # every stop fill is at or past the stop; gaps make it worse
    up = series_from(100 * np.exp(0.0008 * np.arange(16 * 60)))
    run = b.random_entry_run(1, up, zero_cost_model(), SPECS, 5)
    assert all(p.result.reason == rules.EXIT_TARGET for p in run.placed)
    assert run.mean_net_r[0] > 2.4


def test_a_window_that_cannot_hold_the_trades_is_an_error_not_a_thinner_run():
    s = walk(4, days=4)
    with pytest.raises(b.WindowTooCrowded):
        b.random_entry_run(1, s, model(), [b.TradeSpec(0.02, 3.0)], 40, max_draws=200)


def test_trades_the_cost_model_cannot_price_are_redrawn():
    s = walk(5, days=60)
    late = model(start=START + pd.Timedelta(days=20), days=200)  # no TVL sample before day 21
    run = b.random_entry_run(3, s, late, SPECS, 5)
    first_priced = START + pd.Timedelta(days=21)
    assert all(s.times_ts[p.entry_index] >= first_priced for p in run.placed)
    assert run.draws["unpriced"] > 0


def test_unresolved_trades_are_redrawn_and_counted():
    # flat, then one drop on day 15, then flat: entries on the last five days never exit before the series ends
    s = series_from(np.concatenate([np.full(96 * 15, 100.0), np.full(96 * 5, 90.0)]))
    runs = [b.random_entry_run(seed, s, model(), [b.TradeSpec(0.03, 4.0)], 1) for seed in range(12)]
    assert sum(r.draws["unresolved"] for r in runs) > 0
    assert all(len(r.placed) == 1 and r.placed[0].result.reason == rules.EXIT_STOP for r in runs)


def test_costs_lower_net_r_in_proportion_to_the_multiplier():
    s = walk(7, days=90)
    run = b.random_entry_run(3, s, model(tvl=5_000_000.0), SPECS, 5)
    g = np.mean([p.result.gross_r for p in run.placed])
    assert run.mean_net_r[0] == pytest.approx(g)
    assert run.mean_net_r[0] > run.mean_net_r[1] > run.mean_net_r[2]
    assert (run.mean_net_r[0] - run.mean_net_r[1]) == pytest.approx(run.mean_net_r[1] - run.mean_net_r[2], rel=0.05)


# --- the comparison --------------------------------------------------------------------------------

def strategy_rows(s, m, count=6):
    """Trades as the trade log would hold them, produced by the same exit simulator, one after another."""
    rows = []
    free_from = 0
    for k in range(count):
        entry_i = int(s.decision_indices[s.decision_indices >= max(free_from, 3 + 11 * k)][0])
        entry = float(s.open[entry_i])
        stop = entry * 0.98
        target = entry + 3 * (entry - stop)
        r = b.simulate_long_exit(s, entry_i, stop=stop, target=target)
        if r is None:
            break
        free_from = r.exit_index
        rows.append({"position_id": k + 1, "entry_time": s.times_ts[entry_i].isoformat(), "entry_price": entry,
                     "initial_stop": stop, "target": target,
                     "exit_time": r.exit_time.isoformat(), "exit_price": r.exit_price, "exit_reason": r.reason,
                     "gross_r": r.gross_r, "stop_distance": 0.02, "target_r": 3.0, "net_r_1x": 0.1,
                     "notional_usd": 5000.0, "unpriced_reason": ""})
    return rows


def test_compare_is_reproducible_for_a_fixed_base_seed_over_1000_seeds():
    assert b.N_SEEDS == 1000
    s = walk(8, days=150, drift=0.00002)
    rows = strategy_rows(s, model())
    assert len(rows) >= 4
    a = b.compare(rows, s, model(), seeds=b.N_SEEDS, base_seed=123)
    c = b.compare(rows, s, model(), seeds=b.N_SEEDS, base_seed=123)
    other = b.compare(rows, s, model(), seeds=b.N_SEEDS, base_seed=124)
    assert json.dumps(a, sort_keys=True) == json.dumps(c, sort_keys=True)
    assert json.dumps(a, sort_keys=True) != json.dumps(other, sort_keys=True)
    assert a["random_entry"]["seeds"] == 1000 and a["random_entry"]["base_seed"] == 123
    assert a["strategy"]["trades"] == len(rows)


def test_compare_reports_every_figure_the_task_asks_for():
    s = walk(9, days=150, drift=0.00002)
    rows = strategy_rows(s, model())
    out = b.compare(rows, s, model(), seeds=50, base_seed=1)
    for mult in ("0x", "1x", "2x"):
        mean_r = out["random_entry"]["mean_net_r"][mult]
        assert set(mean_r) >= {"mean", "median", "p05", "p50", "p95", "strategy", "strategy_percentile", "p_value"}
        assert set(out["random_entry"]["total_return"][mult]) >= {"mean", "p05", "p50", "p95", "strategy"}
        assert set(out["buy_and_hold"]["usd"][mult]) >= {"total_return", "max_drawdown", "sharpe", "calmar"}
        assert set(out["buy_and_hold"]["asset"][mult]) >= {"total_return", "max_drawdown", "sharpe", "calmar"}
        assert set(out["strategy"]["usd"][mult]) >= {"total_return", "max_drawdown", "sharpe", "calmar"}
    hold = out["random_entry"]["holding_time"]
    assert set(hold) >= {"strategy_median_hours", "random_median_hours", "ks_distance", "strategy_mean_hours",
                         "random_mean_hours", "ks_critical_5pct", "random_single_trade_median_hours"}
    assert out["random_entry"]["passes_p95"] in (True, False)
    cost = out["random_entry"]["cost_r_per_trade_1x"]
    assert cost["strategy"] > 0 and cost["random_mean"] > 0  # the same model charges both sides
    assert out["replay"]["total"] == len(rows)
    assert out["limits"]  # the stated limits travel with the numbers


def test_compare_with_too_few_trades_says_so():
    s = walk(10, days=60)
    out = b.compare(strategy_rows(s, model(), count=2)[:1], s, model(), seeds=20, base_seed=1)
    assert any("trades" in w for w in out["warnings"])


def test_compare_excludes_trades_the_cost_model_could_not_price_and_open_trades():
    s = walk(11, days=150)
    rows = strategy_rows(s, model())
    rows[0] = dict(rows[0], unpriced_reason="LiquidityUnavailable: no usable pool liquidity")
    rows.append(dict(rows[1], position_id=99, exit_reason=rules.EXIT_OPEN))
    out = b.compare(rows, s, model(), seeds=20, base_seed=1)
    assert out["strategy"]["trades"] == len(rows) - 2
    assert out["strategy"]["excluded"] == {"unpriced": 1, "open_at_end": 1}
