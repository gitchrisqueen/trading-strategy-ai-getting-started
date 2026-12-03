"""Decision funnel of variant V1 (task B05a): one reason per 4h decision, counted by month

The funnel says, for every decision, why no trade was taken, or that one was. These tests run
without the Trading Strategy framework.
"""

import inspect

import numpy as np
import pandas as pd
import pytest

from strategies.supply_demand_v1 import decision_funnel as f
from strategies.supply_demand_v1 import v1_rules as r
from strategies.supply_demand_v1.types import EntryMode

from test_v1_rules import T, bar_row, candles, good_zones, params, row, touch_m15, zone


def decide(rw, m15=None, price=100.5, equity=10_000, position=None, p=None, traded=()):
    m15 = touch_m15() if m15 is None else m15
    return r.decide_cycle(T, rw, m15, price, equity, equity, position, p or params(), traded)


# --- the counter -----------------------------------------------------------------

def test_funnel_counts_by_month_and_adds_up_to_the_decisions():
    funnel = f.Funnel()
    funnel.record(pd.Timestamp("2024-02-29 20:00"), f.CURVE_UNKNOWN)
    funnel.record(pd.Timestamp("2024-03-01 00:00"), f.CURVE_UNKNOWN)
    funnel.record(pd.Timestamp("2024-03-01 04:00"), f.ENTERED)
    funnel.record(pd.Timestamp("2024-03-01 08:00"), f.POSITION_OPEN)
    assert funnel.decisions == 4
    assert funnel.totals() == {f.CURVE_UNKNOWN: 2, f.ENTERED: 1, f.POSITION_OPEN: 1}
    assert funnel.by_month() == {"2024-02": {f.CURVE_UNKNOWN: 1},
                                 "2024-03": {f.CURVE_UNKNOWN: 1, f.ENTERED: 1, f.POSITION_OPEN: 1}}
    assert sum(funnel.totals().values()) == funnel.decisions
    assert sum(sum(m.values()) for m in funnel.by_month().values()) == funnel.decisions
    funnel.check()


def test_funnel_refuses_an_unknown_reason_and_a_missing_one():
    funnel = f.Funnel()
    with pytest.raises(ValueError):
        funnel.record(T, "something_else")
    with pytest.raises(ValueError):
        funnel.record(T, "")
    assert funnel.decisions == 0


def test_funnel_check_fails_when_the_counts_do_not_add_up():
    funnel = f.Funnel()
    funnel.record(T, f.ENTERED)
    funnel.decisions = 2  # a decision that was never given a reason
    with pytest.raises(AssertionError):
        funnel.check()


def test_funnel_summary_lists_every_reason_in_gate_order():
    funnel = f.Funnel()
    funnel.record(T, f.NO_TRIGGER)
    funnel.record(T, f.ENTERED)
    out = funnel.summary()
    assert out["decisions"] == 2
    assert list(out["total"]) == list(f.REASONS)
    assert out["total"][f.NO_TRIGGER] == 1 and out["total"][f.CURVE_HIGH] == 0
    assert out["by_month"] == {"2023-09": {f.NO_TRIGGER: 1, f.ENTERED: 1}}
    assert out["table_wait"] == 0
    assert f.REASONS[-1] == f.ENTERED and len(set(f.REASONS)) == len(f.REASONS)


def test_table_wait_is_split_by_its_cause():
    assert f.table_wait_reason("unknown", "up") == f.CURVE_UNKNOWN
    assert f.table_wait_reason("unknown", "unknown") == f.CURVE_UNKNOWN
    assert f.table_wait_reason("low", "unknown") == f.TREND_UNKNOWN
    assert f.table_wait_reason("high", "up") == f.CURVE_HIGH
    assert f.table_wait_reason("HIGH", "down") == f.CURVE_HIGH
    assert f.table_wait_reason("equilibrium", "down") == f.EQUILIBRIUM_DOWNTREND
    assert set(f.TABLE_WAIT) == {f.CURVE_UNKNOWN, f.TREND_UNKNOWN, f.CURVE_HIGH, f.EQUILIBRIUM_DOWNTREND}


# --- one reason per decision, from decide_cycle ------------------------------------

def test_reason_when_a_position_is_open():
    pos = r.OpenPosition(T - pd.Timedelta(hours=8), 100.0, 98.0, 98.0)
    assert decide(row(zones=good_zones()), position=pos).reason == f.POSITION_OPEN


def test_reason_with_no_row_or_no_demand_zone():
    assert decide(None).reason == f.NO_INDICATOR_ROW
    assert decide(row(zones=[zone("supply", 110.0, 112.0, touches=0)])).reason == f.NO_DEMAND_ZONE
    assert decide(row(zones=[])).reason == f.NO_DEMAND_ZONE


@pytest.mark.parametrize("curve,trend,reason", [
    ("unknown", "up", f.CURVE_UNKNOWN),
    ("low", "unknown", f.TREND_UNKNOWN),
    ("high", "up", f.CURVE_HIGH),
    ("high", "sideways", f.CURVE_HIGH),
    ("equilibrium", "down", f.EQUILIBRIUM_DOWNTREND),
])
def test_reason_when_the_table_says_wait(curve, trend, reason):
    assert decide(row(curve, trend, good_zones())).reason == reason


def test_reason_when_no_trigger_fired():
    no_touch = candles([[101, 102, 100.5, 101]], "2023-09-01 07:45")
    assert decide(row(zones=good_zones()), m15=no_touch).reason == f.NO_TRIGGER
    assert decide(row(zones=good_zones()), m15=candles([], T)).reason == f.NO_TRIGGER


def test_reason_when_the_zone_was_traded():
    key = r.zone_key(good_zones()[0])
    assert decide(row(zones=good_zones()), traded={key}).reason == f.ZONE_ALREADY_TRADED


def test_reason_when_the_score_is_low_with_and_without_an_opposing_supply_zone():
    stale = [zone(touches=3), zone("supply", 110.0, 112.0, touches=0)]
    assert decide(row(zones=stale)).reason == f.SCORE_BELOW_MINIMUM
    # A fresh, strong, short-based demand zone with no fresh supply above: the profit zone scores 0,
    # so the most it can score is 3 + 2 + 2 = 7, under the minimum of 8 (the opposing-zone filter)
    alone = [zone(touches=1), zone("supply", 110.0, 112.0, touches=2)]
    d = decide(row(zones=alone))
    assert d.reason == f.NO_OPPOSING_SUPPLY
    assert d.skipped == {f.NO_OPPOSING_SUPPLY: 1}


def test_screen_counts_setups_removed_by_the_opposing_zone_filter_per_zone():
    zones = [zone(touches=1), zone(proximal=100.2, distal=98.5, touches=1, base_start="2023-08-21T00:00:00")]
    s = r.screen_entries(T, row(zones=zones), touch_m15(), params())
    assert s.signals == [] and s.skipped == {"no_opposing_supply": 2}


def test_reason_when_a_bar_is_partial():
    zones = good_zones()
    zones[0]["partial"] = True
    assert decide(row(zones=zones)).reason == f.PARTIAL_DATA
    assert decide(row(zones=good_zones(), curve_partial=True)).reason == f.PARTIAL_DATA


def test_reason_when_the_signal_cannot_be_planned():
    assert decide(row(zones=good_zones()), price=97.0).reason == f.FILL_AT_OR_BELOW_STOP
    assert decide(row(zones=good_zones()), equity=0).reason == f.NO_SIZE


def test_reason_when_a_trade_is_taken():
    d = decide(row(zones=good_zones()))
    assert d.plan is not None and d.reason == f.ENTERED


def test_confirmation_mode_reasons():
    p = params(entry_mode=EntryMode.CONFIRMATION)
    assert decide(row(zones=good_zones(), **bar_row(101.0, 99.5, 101.5)), p=p).reason == f.ENTERED
    assert decide(row(zones=good_zones(), **bar_row(101.0, 100.5, 101.5)), p=p).reason == f.NO_TRIGGER


def test_the_zone_that_got_furthest_names_the_decision():
    # One zone not touched, one touched but already traded: the traded one got further
    far = zone(proximal=95.0, distal=94.0, touches=1, base_start="2023-08-10T00:00:00")
    zones = good_zones() + [far]
    key = r.zone_key(zones[0])
    d = decide(row(zones=zones), traded={key})
    assert d.reason == f.ZONE_ALREADY_TRADED
    # A touched zone with a low score beats an untouched one
    stale = [zone(touches=3), far, zone("supply", 110.0, 112.0, touches=0)]
    assert decide(row(zones=stale)).reason == f.SCORE_BELOW_MINIMUM


def test_a_low_score_with_an_opposing_zone_outranks_one_without():
    # Two touched zones fail on score: one had a fresh supply zone above, one did not
    low_with = zone(touches=3)
    alone = zone(proximal=111.0, distal=109.0, touches=1, base_start="2023-08-25T00:00:00")
    zones = [low_with, alone, zone("supply", 110.0, 112.0, touches=0)]
    m15 = candles([[111.5, 111.5, 99.5, 111.2]], "2023-09-01 07:45")  # touches both, closes above both
    d = decide(row(zones=zones), m15=m15)
    assert d.skipped == {f.SCORE_BELOW_MINIMUM: 1, f.NO_OPPOSING_SUPPLY: 1}
    assert d.reason == f.SCORE_BELOW_MINIMUM


# --- the funnel only observes --------------------------------------------------------

@pytest.mark.parametrize("mode", [EntryMode.LIMIT, EntryMode.CONFIRMATION])
def test_every_decision_of_a_long_run_has_exactly_one_known_reason(mode):
    from test_mtf_indicators import H4, random_frame
    from test_v1_no_lookahead import m15_from, row_at, rows_of

    rng = np.random.default_rng(11)
    four_hour = random_frame(rng, 700, 1000.0)
    m15 = m15_from(four_hour, rng)
    p = params(entry_mode=mode, min_setup_score=4.0)
    rows = rows_of(four_hour)
    funnel = f.Funnel()
    traded, position, entries = set(), None, 0
    for i, t in enumerate(four_hour.index[300:690] + H4):
        d = r.decide_cycle(t, row_at(rows, t), m15, float(m15.loc[t, "open"]), 1e4, 1e4, position, p, traded)
        funnel.record(t, d.reason)
        assert (d.reason == f.ENTERED) == (d.plan is not None)
        if d.plan is not None:
            entries += 1
            traded.add(r.zone_key(d.signal.zone))
            position = r.OpenPosition(t, d.plan.fill, d.plan.stop, d.plan.stop)
        elif position is not None and i % 7 == 0:
            position = None  # a stand-in for an exit
    funnel.check()
    assert funnel.decisions == 390
    assert entries >= 2, "the scenario must contain entries"
    assert funnel.totals()[f.ENTERED] == entries


# --- reviewer note from PR #67 ----------------------------------------------------

def test_pool_fee_bps_is_annotated_with_what_it_returns():
    from strategies.supply_demand_v1 import v1_backtest

    assert inspect.signature(v1_backtest.pool_fee_bps).return_annotation == "Tuple[float, int]"


# The screen as B05 merged it (commit 1882bf1), before the funnel: a frozen copy, so a test can show
# that the funnel changed no signal. Do not edit it to follow later rule changes.
def b05_screen_signals(t, row, m15, parameters, traded=(), step=r.H4):
    from strategies.supply_demand_v1.strategy_core import decide_entry
    from strategies.supply_demand_v1.types import Action

    if row is None or row.get("curve") is None:
        return []
    zones = row.get("zones") or []
    traded = set(traded)
    mode = EntryMode(parameters.entry_mode)
    window = r.m15_window(m15, t, step) if mode == EntryMode.LIMIT else None
    atr = row.get("atr")
    signals = []
    for z in zones:
        if z["zone_type"] != "demand":
            continue
        action, _ = decide_entry("demand", row["curve"], row["trend"], 10.0, parameters)
        if action != Action.BUY:
            continue
        fired = r.limit_touch(window, z) if mode == EntryMode.LIMIT else r.confirmation_trigger(row, z, t, step)
        if not fired or r.zone_key(z) in traded:
            continue
        breakdown = r.score_breakdown(z, zones, atr, parameters)
        _, entry = decide_entry("demand", row["curve"], row["trend"], breakdown["total"], parameters)
        if entry is None or z.get("partial") or row.get("curve_partial") or row.get("trend_partial"):
            continue
        signals.append((r.zone_key(z), breakdown["total"], r.stop_price(z, atr, parameters), z["proximal"]))
    signals.sort(key=lambda s: (-s[1], -s[3]))
    return signals


@pytest.mark.parametrize("mode", [EntryMode.LIMIT, EntryMode.CONFIRMATION])
@pytest.mark.parametrize("min_score", [4.0, 8.0])
def test_the_funnel_changes_no_signal_of_the_b05_screen(mode, min_score):
    from test_mtf_indicators import H4, random_frame
    from test_v1_no_lookahead import m15_from, row_at, rows_of

    rng = np.random.default_rng(11)
    four_hour = random_frame(rng, 700, 1000.0)
    m15 = m15_from(four_hour, rng)
    p = params(entry_mode=mode, min_setup_score=min_score)
    rows = rows_of(four_hour)
    traded, seen = set(), 0
    for t in four_hour.index[300:690] + H4:
        rw = row_at(rows, t)
        now = [(r.zone_key(s.zone), s.breakdown["total"], s.stop, s.zone["proximal"])
               for s in r.screen_entries(t, rw, m15, p, traded).signals]
        assert now == b05_screen_signals(t, rw, m15, p, traded), t
        seen += len(now)
        if now:
            traded.add(now[0][0])
    if min_score == 4.0:
        assert seen >= 3, "the scenario must contain signals"


# --- the committed rerun: the funnel changed no trade -------------------------------

def test_the_funnel_rerun_reproduced_the_b05_trade_logs_byte_for_byte():
    import json
    from pathlib import Path

    trials = Path(__file__).resolve().parents[1] / "strategies" / "supply_demand_v1" / "trials"

    def lines(name):
        return [json.loads(x) for x in (trials / name).read_text().splitlines() if x.strip()]

    b05 = {r["entry_mode"]: r for r in lines("b05-decide-trades-v1.jsonl") if r["seq"] in (3, 4)}
    b05a = {r["entry_mode"]: r for r in lines("b05a-decision-funnel.jsonl") if r["seq"] in (1, 2)}
    assert set(b05) == set(b05a) == {"limit", "confirmation"}
    for mode in b05:
        old, new = b05[mode], b05a[mode]
        assert new["status"] == "finished" and new["window"] == old["window"]
        assert new["param_hash"] == old["param_hash"]
        assert new["trade_log"]["sha256"] == old["trade_log"]["sha256"], mode
        funnel = new["summary"]["funnel"]
        assert sum(funnel["total"].values()) == funnel["decisions"] == new["summary"]["cycles"]
        assert funnel["total"][f.ENTERED] == new["summary"]["trades"] + new["summary"]["open_at_end"]
        assert sum(sum(m.values()) for m in funnel["by_month"].values()) == funnel["decisions"]
