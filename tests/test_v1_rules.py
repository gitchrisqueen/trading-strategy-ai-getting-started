"""Trade rules of variant V1 (task B05): sizing, the cap, breakeven, triggers, stop, target, long only

These run without the Trading Strategy framework.
"""

import datetime as dt
import math

import pandas as pd
import pytest

from strategies.supply_demand_v1 import v1_rules as r
from strategies.supply_demand_v1.dex_cost_model import (
    DexCostModel,
    DexCostParams,
    LiquiditySeries,
    LiquidityUnavailable,
)
from strategies.supply_demand_v1.strategy_core import SupplyDemandParameters
from strategies.supply_demand_v1.types import EntryMode

T = pd.Timestamp("2023-09-01 08:00")


def params(**kw):
    base = dict(long_only=True)
    base.update(kw)
    return SupplyDemandParameters(**base)


def zone(kind="demand", proximal=100.0, distal=98.0, touches=1, base_start="2023-08-20T00:00:00",
         base_len=2, legout_range=6.0, atr_at_base=3.0, partial=False):
    return {"zone_type": kind, "proximal": proximal, "distal": distal, "freshness_touches": touches,
            "base_start_idx": base_start, "base_len": base_len, "legout_range": legout_range,
            "atr_at_base": atr_at_base, "partial": partial}


def candles(rows, start):
    idx = pd.date_range(start, periods=len(rows), freq="15min")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)


# --- parameters --------------------------------------------------------------

def test_spec_values_replace_the_earlier_code_values():
    p = SupplyDemandParameters()
    assert p.risk_pct == 0.01  # spec section 13 default (was 0.02)
    assert p.stop_buffer_pct == 0.002  # plan section 4 floor (was 0.001)
    assert p.stop_buffer_atr == 0.1  # spec 12 item 19
    assert p.max_notional_equity == 1.0
    assert p.trail_mode == "off"
    assert p.breakeven_at_r == 2.0 and p.take_profit_at_r == 3.0


# --- sizing and the cap ---------------------------------------------------------

def test_size_risks_one_percent_of_equity_at_the_stop():
    notional, capped = r.position_notional(10_000, 100.0, 98.0, params())
    assert notional == pytest.approx(5_000)  # 1% of 10,000 over a 2% stop
    assert not capped
    assert notional * (100.0 - 98.0) / 100.0 == pytest.approx(100.0)


def test_size_is_capped_at_one_times_equity():
    notional, capped = r.position_notional(10_000, 100.0, 99.5, params())  # 0.5% stop wants 2x
    assert notional == pytest.approx(10_000)
    assert capped


def test_size_is_capped_at_cash():
    notional, capped = r.position_notional(10_000, 100.0, 98.0, params(), cash=3_000)
    assert notional == pytest.approx(3_000) and capped


def test_size_cap_and_risk_follow_the_parameters():
    notional, capped = r.position_notional(10_000, 100.0, 98.0, params(risk_pct=0.02, max_notional_equity=0.5))
    assert notional == pytest.approx(5_000) and capped


def test_size_refuses_a_stop_at_or_above_the_fill():
    with pytest.raises(ValueError):
        r.position_notional(10_000, 100.0, 100.0, params())
    assert r.position_notional(0, 100.0, 98.0, params()) == (0.0, False)


# --- stop and target ------------------------------------------------------------

def test_stop_buffer_is_the_larger_of_atr_and_percent():
    p = params()
    assert r.stop_buffer(98.0, 3.0, p) == pytest.approx(0.3)  # 0.1 x ATR 3 beats 0.2% x 98 = 0.196
    assert r.stop_buffer(98.0, 1.0, p) == pytest.approx(0.196)
    assert r.stop_buffer(98.0, float("nan"), p) == pytest.approx(0.196)
    assert r.stop_price(zone(), 3.0, p) == pytest.approx(97.7)


def test_target_is_the_opposing_zone_when_three_r_away_else_fixed_three_r():
    p = params()
    assert r.target_price(100.0, 98.0, 107.0, p) == (107.0, "opposing_zone")
    assert r.target_price(100.0, 98.0, 106.0, p) == (106.0, "opposing_zone")  # exactly 3R
    assert r.target_price(100.0, 98.0, 105.0, p) == (pytest.approx(106.0), "fixed_r")
    assert r.target_price(100.0, 98.0, None, p) == (pytest.approx(106.0), "fixed_r")
    with pytest.raises(ValueError):
        r.target_price(100.0, 100.0, None, p)


def test_plan_entry_uses_the_fill_and_the_nearest_fresh_supply_above_it():
    p = params()
    zones = [zone(), zone("supply", 109.0, 111.0, touches=0), zone("supply", 104.0, 105.0, touches=0),
             zone("supply", 103.0, 104.0, touches=2)]  # stale supply is no target
    signal = r.EntrySignal(zones[0], EntryMode.LIMIT, {}, 97.7)
    plan, why = r.plan_entry(signal, 100.5, 10_000, zones, p)
    assert why == ""
    assert plan.target == pytest.approx(100.5 + 3 * 2.8) and plan.target_kind == "fixed_r"  # 104 is < 3R
    assert plan.stop_loss_pct == pytest.approx(97.7 / 100.5)
    assert plan.take_profit_pct == pytest.approx(plan.target / 100.5)
    assert plan.risk_usd == pytest.approx(100.0)
    assert plan.target_r == pytest.approx(3.0)
    assert r.plan_entry(signal, 97.0, 10_000, zones, p) == (None, "fill_at_or_below_stop")
    assert r.plan_entry(signal, 100.5, 0, zones, p) == (None, "no_size")


# --- breakeven ------------------------------------------------------------------

def test_breakeven_moves_the_stop_to_entry_at_two_r():
    p = params()
    assert r.breakeven_stop(100.0, 98.0, 98.0, 104.0, 103.0, p) == 100.0
    assert r.breakeven_stop(100.0, 98.0, 98.0, 103.99, 103.0, p) is None  # 2R not reached
    assert r.breakeven_stop(100.0, 98.0, 100.0, 105.0, 103.0, p) is None  # already moved
    assert r.breakeven_stop(100.0, 98.0, 98.0, 105.0, 100.0, p) is None  # price back at entry: wait
    assert r.breakeven_stop(100.0, 98.0, 98.0, None, 103.0, p) is None
    assert r.breakeven_stop(100.0, 98.0, 98.0, 103.0, 101.0, params(breakeven_at_r=1.0)) == 100.0


def test_excursion_reads_only_candles_closed_by_the_time():
    m15 = candles([[100, 101, 99, 100], [100, 105, 99.5, 104], [104, 110, 90, 95]], "2023-09-01 08:00")
    assert r.excursion(m15, pd.Timestamp("2023-09-01 08:00"), pd.Timestamp("2023-09-01 08:30")) == (99.0, 105.0)
    assert r.excursion(m15, pd.Timestamp("2023-09-01 08:00"), pd.Timestamp("2023-09-01 08:00")) == (None, None)


def test_technical_trail_is_off_by_default_and_moves_only_up():
    zones = [zone(proximal=103.0, distal=102.0, base_start="2023-09-02T00:00:00"),
             zone(proximal=101.0, distal=100.5, base_start="2023-08-01T00:00:00")]  # before entry
    entry_time = pd.Timestamp("2023-09-01 08:00")
    assert r.technical_trail_stop(entry_time, 98.0, 105.0, zones, 1.0, params()) is None
    p = params(trail_mode="technical")
    assert r.technical_trail_stop(entry_time, 98.0, 105.0, zones, 1.0, p) == pytest.approx(102.0 - 0.204)
    assert r.technical_trail_stop(entry_time, 102.5, 105.0, zones, 1.0, p) is None  # would move down
    assert r.technical_trail_stop(entry_time, 98.0, 102.5, zones, 1.0, p) is None  # zone not below price


# --- entry triggers -------------------------------------------------------------

def test_limit_touch_needs_a_low_at_proximal_and_closes_above_distal():
    z = zone()
    window = candles([[101, 102, 100.5, 101], [101, 101, 99.5, 100.2]], "2023-09-01 04:00")
    assert r.limit_touch(window, z)
    no_touch = candles([[101, 102, 100.5, 101]], "2023-09-01 04:00")
    assert not r.limit_touch(no_touch, z)
    broken = candles([[101, 101, 99.5, 100.2], [100, 100, 97.0, 97.5]], "2023-09-01 04:00")
    assert not r.limit_touch(broken, z)
    closed_below = candles([[101, 101, 97.5, 97.9]], "2023-09-01 04:00")  # touched but closed at distal side
    assert not r.limit_touch(closed_below, z)
    assert not r.limit_touch(candles([], "2023-09-01 04:00"), z)


def test_m15_window_is_the_last_cycle_of_closed_candles():
    m15 = candles([[1, 1, 1, 1]] * 40, "2023-09-01 00:00")  # 00:00 to 09:45
    w = r.m15_window(m15, T)
    assert w.index[0] == pd.Timestamp("2023-09-01 04:00") and w.index[-1] == pd.Timestamp("2023-09-01 07:45")
    assert len(w) == 16


def bar_row(close, low, prev, bar_time="2023-09-01T04:00:00"):
    return {"bar_time": bar_time, "bar_close": close, "bar_low": low, "prev_bar_close": prev}


def test_confirmation_is_the_first_four_hour_close_back_above_proximal():
    z = zone()
    assert r.confirmation_trigger(bar_row(101.0, 99.5, 101.5), z, T)  # touched and closed above
    assert r.confirmation_trigger(bar_row(101.0, 100.5, 99.0), z, T)  # previous bar closed inside
    assert not r.confirmation_trigger(bar_row(101.0, 100.5, 101.5), z, T)  # no touch: not "back"
    assert not r.confirmation_trigger(bar_row(99.5, 99.0, 101.5), z, T)  # closed inside
    assert not r.confirmation_trigger(bar_row(101.0, 99.5, 97.0), z, T)  # previous close broke distal
    assert not r.confirmation_trigger(bar_row(101.0, 99.5, 101.5, "2023-09-01T00:00:00"), z, T)  # stale bar
    assert not r.confirmation_trigger({"bar_time": None}, z, T)
    assert r.confirmation_trigger(bar_row(101.0, 99.5, float("nan")), z, T)


# --- the screen: long only, the table, the score, partial data ------------------

def row(curve="low", trend="up", zones=None, **kw):
    out = {"curve": curve, "trend": trend, "atr": 1.0, "zones": zones if zones is not None else [],
           "curve_partial": False, "trend_partial": False}
    out.update(kw)
    return out


def good_zones():
    # Prior visits 0 (freshness 3), strength 2, time 2, profit zone 3 (110 is far above): total 10
    return [zone(touches=1), zone("supply", 110.0, 112.0, touches=0)]


def touch_m15():
    return candles([[101, 101, 99.5, 100.2]], "2023-09-01 07:45")


def test_screen_buys_a_qualifying_demand_zone():
    s = r.screen_entries(T, row(zones=good_zones()), touch_m15(), params())
    assert len(s.signals) == 1
    sig = s.signals[0]
    assert sig.zone["zone_type"] == "demand" and sig.mode == EntryMode.LIMIT
    assert sig.breakdown == {"freshness": 3.0, "strength": 2.0, "time": 2.0, "profit_zone": 3.0, "total": 10.0}
    assert sig.stop == pytest.approx(98.0 - 0.196)


def test_screen_never_buys_supply_zones():
    zones = [zone("supply", 100.0, 102.0, touches=1), zone("supply", 110.0, 112.0, touches=0)]
    m15 = candles([[101, 101.5, 99.5, 100.2]], "2023-09-01 07:45")
    for curve, trend in (("high", "down"), ("high", "up"), ("low", "up")):
        assert r.screen_entries(T, row(curve, trend, zones), m15, params()).signals == []


def test_screen_follows_the_decision_table():
    assert r.screen_entries(T, row("high", "down", good_zones()), touch_m15(), params()).skipped == {
        "table_not_buy": 1}
    assert r.screen_entries(T, row("unknown", "up", good_zones()), touch_m15(), params()).signals == []
    assert len(r.screen_entries(T, row("equilibrium", "sideways", good_zones()), touch_m15(), params()).signals) == 1


def test_screen_counts_a_low_score_and_a_traded_zone():
    stale = [zone(touches=3), zone("supply", 110.0, 112.0, touches=0)]
    assert r.screen_entries(T, row(zones=stale), touch_m15(), params()).skipped == {"score_below_minimum": 1}
    key = r.zone_key(good_zones()[0])
    assert r.screen_entries(T, row(zones=good_zones()), touch_m15(), params(), traded={key}).skipped == {
        "zone_already_traded": 1}


def test_screen_waits_when_a_decision_rests_on_partial_data():
    zones = good_zones()
    zones[0]["partial"] = True
    assert r.screen_entries(T, row(zones=zones), touch_m15(), params()).skipped == {"partial_data": 1}
    for flag in ("curve_partial", "trend_partial"):
        s = r.screen_entries(T, row(zones=good_zones(), **{flag: True}), touch_m15(), params())
        assert s.signals == [] and s.skipped == {"partial_data": 1}


def test_screen_confirmation_mode_reads_the_four_hour_bar():
    p = params(entry_mode=EntryMode.CONFIRMATION)
    rw = row(zones=good_zones(), **bar_row(101.0, 99.5, 101.5))
    assert len(r.screen_entries(T, rw, candles([], T), p).signals) == 1
    rw = row(zones=good_zones(), **bar_row(101.0, 100.5, 101.5))
    assert r.screen_entries(T, rw, touch_m15(), p).signals == []


def test_screen_with_no_row_does_nothing():
    assert r.screen_entries(T, None, touch_m15(), params()).skipped == {"no_indicator_row": 1}


def test_prior_visits_leave_out_the_current_visit():
    assert r.prior_visits(zone(touches=1)) == 0
    assert r.prior_visits(zone(touches=3)) == 2
    assert r.prior_visits(zone(touches=0)) == 0


def test_score_profit_zone_uses_the_buffered_stop():
    p = params()
    # Entry 100, stop 97.7 (ATR 3): risk 2.3. Supply at 106 is 6/2.3 = 2.6R: Good, 1.5
    zones = [zone(), zone("supply", 106.0, 108.0, touches=0)]
    assert r.score_breakdown(zones[0], zones, 3.0, p)["profit_zone"] == 1.5
    assert r.score_breakdown(zones[0], zones[:1], 3.0, p)["profit_zone"] == 0.0
    assert r.strength_score(zone(atr_at_base=0.0), p) == 0.0
    assert r.strength_score(zone(legout_range=3.5), p) == 1.0


# --- R accounting ---------------------------------------------------------------

def test_gross_net_and_excursion_r():
    assert r.gross_r(100.0, 106.0, 98.0) == pytest.approx(3.0)
    assert r.gross_r(100.0, 97.0, 98.0) == pytest.approx(-1.5)  # a stop gapped through
    with pytest.raises(ValueError):
        r.gross_r(100.0, 101.0, 100.0)
    assert r.net_r(3.0, 0.002, 0.02) == pytest.approx(2.9)
    assert r.excursion_r(100.0, 98.0, 99.0, 104.0) == (pytest.approx(-0.5), pytest.approx(2.0))
    assert r.excursion_r(100.0, 98.0, 101.0, 99.0) == (0.0, 0.0)
    assert r.excursion_r(100.0, 98.0, None, None) == (None, None)


def liquidity(start=dt.datetime(2023, 8, 1), days=60, tvl=20_000_000.0):
    stamps = [start + dt.timedelta(days=i) for i in range(days)]
    return LiquiditySeries(stamps, [tvl] * days)


def test_round_trip_parts_match_the_b03_model():
    model = DexCostModel(DexCostParams(pool_fee_bps=5), liquidity())
    entry, exit_ = dt.datetime(2023, 9, 1, 8), dt.datetime(2023, 9, 3, 12)
    for forced, outcome in ((False, "target"), (True, "stop")):
        parts = r.round_trip_costs(model, entry, exit_, 5_000.0, forced)
        assert parts["total"] == pytest.approx(model.round_trip_cost_fraction(entry, exit_, 5_000.0, outcome))
    parts = r.round_trip_costs(model, entry, exit_, 5_000.0, True)
    assert parts["pool_fee"] == pytest.approx(0.001)
    assert parts["price_impact"] == pytest.approx(2 * 2 * 5_000 / 20_000_000)
    assert parts["gas"] == pytest.approx(0.1 / 5_000)
    assert parts["stop_penalty"] == pytest.approx(0.001)
    with pytest.raises(LiquidityUnavailable):
        r.round_trip_costs(model, dt.datetime(2023, 7, 1), exit_, 5_000.0, False)


def test_hand_reconciled_trade_pool_fee_counted_once():
    """One trade by hand: the framework fills at mid x (1 +/- fee); the log's gross R uses mids and
    its net R charges the pool fee once, through the cost model."""
    fee = 0.0005
    entry_mid, exit_mid, stop = 2000.0, 2120.0, 1960.0  # +3R gross on a 2% stop
    notional = 5_000.0
    framework_buy, framework_sell = entry_mid * (1 + fee), exit_mid * (1 - fee)
    qty = notional / framework_buy
    framework_pnl = qty * framework_sell - notional
    gross = r.gross_r(entry_mid, exit_mid, stop)
    assert gross == pytest.approx(3.0)
    fee_only_net = r.net_r(gross, 2 * fee, (entry_mid - stop) / entry_mid)
    risk_usd = notional * (entry_mid - stop) / entry_mid
    # The framework's fee-inclusive P&L and the fee-only net R agree to within the exit-size simplification
    assert framework_pnl / risk_usd == pytest.approx(fee_only_net, abs=0.01)
    assert fee_only_net == pytest.approx(2.95)


def test_summary_counts_unpriced_and_open_trades_apart():
    trades = [
        {"exit_reason": "target", "gross_r": 3.0, "net_r_1x": 2.8, "net_r_2x": 2.6},
        {"exit_reason": "stop", "gross_r": -1.0, "net_r_1x": -1.2, "net_r_2x": -1.4},
        {"exit_reason": "breakeven_stop", "gross_r": 0.0, "net_r_1x": None, "net_r_2x": None},
        {"exit_reason": "open_at_end", "gross_r": 0.5, "net_r_1x": 0.4, "net_r_2x": 0.3},
    ]
    s = r.summarise(trades, 365.25)
    assert s["trades"] == 3 and s["open_at_end"] == 1 and s["unpriced"] == 1
    assert s["trades_per_month"] == pytest.approx(0.25)
    assert s["mean_r_gross"] == pytest.approx(2.0 / 3)
    assert s["mean_r_net_1x"] == pytest.approx(0.8)
    assert s["win_rate_net_1x"] == pytest.approx(0.5)
    assert s["exits"] == {"target": 1, "stop": 1, "breakeven_stop": 1}
    empty = r.summarise([], 30)
    assert empty["trades"] == 0 and empty["mean_r_net_1x"] is None and empty["win_rate_net_1x"] is None
    assert math.isclose(r.summarise([], 0)["trades"], 0)


# --- the framework wiring's pure parts -------------------------------------------

def test_backtest_module_imports_without_the_framework_and_maps_parameters():
    from strategies.supply_demand_v1 import v1_backtest as b

    p = b.rule_parameters({"risk_pct": 0.005, "entry_mode": "confirmation", "distal_span": "entire_structure",
                           "long_only": True, "cycle_duration": "ignored", "initial_cash": 1})
    assert p.risk_pct == 0.005 and EntryMode(p.entry_mode) == EntryMode.CONFIRMATION and p.long_only
    assert b.V1_DEFAULTS.long_only and b.V1_DEFAULTS.risk_pct == 0.01
    assert [pool.price_pool for pool in b.DEFAULT_POOLS] == ["0xc31e54c7a869b9fcbecc14363cf510d1c41fa443"]
    assert [pool.cost_pool for pool in b.DEFAULT_POOLS] == ["0xc6962004f452be9203591991d15f6b388e09e8d0"]


def test_backtest_refuses_the_final_holdout():
    from strategies.supply_demand_v1 import v1_backtest as b

    b.check_window(pd.Timestamp("2023-06-11"), pd.Timestamp("2024-06-10"))
    with pytest.raises(SystemExit, match="holdout"):
        b.check_window(pd.Timestamp("2023-06-11"), pd.Timestamp.now() - pd.Timedelta(days=30))
    with pytest.raises(SystemExit):
        b.check_window(pd.Timestamp("2024-06-10"), pd.Timestamp("2023-06-11"))
