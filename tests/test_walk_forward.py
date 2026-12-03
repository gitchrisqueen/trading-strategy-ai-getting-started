"""Walk-forward runner for V1 (task B07): the pre-registration, the holdout lock, the selection rule,
the statistics and the runner's ledger, all on synthetic data with known answers.

No Trading Strategy framework, no network, no key, and no real test fold: the real fold configuration is
exercised only through a fake backtester that returns synthetic trades.
"""

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from strategies.supply_demand_v1 import baselines as b
from strategies.supply_demand_v1 import decision_funnel as df
from strategies.supply_demand_v1 import holdout, trial_ledger
from strategies.supply_demand_v1 import walk_forward as wf
from strategies.supply_demand_v1.dex_cost_model import DexCostModel, DexCostParams, LiquiditySeries

T = pd.Timestamp


# --- the pre-registration -------------------------------------------------------------------------

# The dates of the issue comment "Design fixed for this task before any test fold is read" (issue #50),
# typed here by hand from the comment, so a later edit of the file fails this test
ISSUE_FOLDS = [
    ("2024-06-11", "2024-09-10", False),
    ("2024-09-11", "2024-12-10", False),
    ("2024-12-11", "2025-03-10", False),
    ("2025-03-11", "2025-06-10", False),
    ("2025-06-11", "2025-09-10", False),
    ("2025-09-11", "2025-12-02", True),
]


def test_the_pre_registration_holds_the_dates_parameter_sets_rule_and_seeds_of_the_issue_comment():
    config, sha = wf.load_config(wf.PREREG_PATH)
    assert sha == wf.sha256_file(wf.PREREG_PATH) and len(sha) == 64
    assert config["kind"] == "pre-registered"
    assert config["source"].endswith("/issues/50#issuecomment-7373005919")
    assert config["priced_window_start"] == "2023-06-11"
    assert config["train_start"] == "2023-06-11" and config["anchored"] is True
    assert config["holdout_start"] == "2025-12-03"
    assert [(f["test_start"], f["test_end"], f["short"]) for f in config["folds"]] == ISSUE_FOLDS
    assert [f["fold"] for f in config["folds"]] == [1, 2, 3, 4, 5, 6]
    assert config["parameter_sets"] == [{"name": "limit", "entry_mode": "limit"},
                                        {"name": "confirmation", "entry_mode": "confirmation"}]
    sel = config["selection"]
    assert (sel["on"], sel["metric"], sel["min_train_trades"]) == ("train", "mean_net_r_1x", 10)
    assert sel["fewer_than_min_in_either_mode"] == "limit" and sel["tie"] == "limit"
    assert config["reported_series"] == ["selected", "limit", "confirmation"]
    stats = config["statistics"]
    assert stats["cost_multipliers"] == [0, 1, 2]
    assert stats["bootstrap"] == {"of": "per-trade net R", "resamples": 10000, "level": 0.95, "method": "percentile",
                                  "seed": 50}
    assert stats["random_entry"] == {"seeds": 1000, "base_seed": 49}
    assert stats["max_drawdown_risk_pct"] == 0.01


def test_the_pre_registered_folds_are_anchored_contiguous_and_every_one_ends_before_the_holdout():
    config, _ = wf.load_config(wf.PREREG_PATH)
    folds = wf.validate_config(config, wf.PREREG_PATH)
    assert len(folds) == 6
    for f in folds:
        assert f.train.start == T("2023-06-11")  # anchored
        assert f.train.end == f.test.start  # training stops where the test fold starts: no overlap
        assert f.test.end <= holdout.HOLDOUT_START
        holdout.check_window(f.train.start, f.train.end)
        holdout.check_window(f.test.start, f.test.end)
    assert folds[0].test.start == T("2024-06-11") and folds[0].train.end == T("2024-06-11")
    for a, c in zip(folds, folds[1:]):
        assert a.test.end == c.test.start  # contiguous
    assert folds[-1].test.end == T("2025-12-03") == holdout.HOLDOUT_START  # the last fold stops at the holdout
    assert folds[-1].short and not any(f.short for f in folds[:-1])


def test_the_demo_configuration_lies_inside_the_window_already_seen():
    config, _ = wf.load_config(wf.DEMO_PATH)
    folds = wf.validate_config(config, wf.DEMO_PATH)
    assert config["kind"] == "demo"
    assert all(f.train.start >= T("2023-06-11") and f.test.end <= wf.SEEN_END for f in folds)
    assert wf.SEEN_END == T("2024-06-10")


# --- the holdout lock -----------------------------------------------------------------------------

def test_the_holdout_starts_on_2025_12_03_and_a_window_touching_it_is_refused():
    assert holdout.HOLDOUT_START == T("2025-12-03")
    holdout.check_window(T("2023-06-11"), T("2025-12-03"))  # half-open: stops just before the holdout
    for start, end in [("2023-06-11", "2025-12-03 00:00:01"), ("2025-12-03", "2025-12-10"),
                       ("2026-01-01", "2026-02-01"), ("2025-09-11", "2026-12-03")]:
        with pytest.raises(holdout.HoldoutError, match="final holdout"):
            holdout.check_window(T(start), T(end))
    with pytest.raises(SystemExit):  # a HoldoutError stops a run
        holdout.check_window(T("2025-12-03"), T("2025-12-04"))


def test_loaded_data_that_reaches_the_holdout_is_refused():
    holdout.check_times(pd.date_range("2025-11-30", "2025-12-02 23:45", freq="15min"))
    holdout.check_times([])
    with pytest.raises(holdout.HoldoutError, match="2025-12-03"):
        holdout.check_times(pd.date_range("2025-12-02", "2025-12-03", freq="15min"))
    with pytest.raises(holdout.HoldoutError):
        holdout.check_times(pd.DatetimeIndex(["2025-12-03 00:00"], tz="UTC"))


def test_the_backtest_and_its_data_loaders_refuse_the_holdout_before_loading_anything():
    from strategies.supply_demand_v1 import v1_backtest as v

    with pytest.raises(holdout.HoldoutError):
        v.check_window(T("2023-06-11"), T("2025-12-04"))
    with pytest.raises(holdout.HoldoutError):  # client None: the lock fires before any call to it
        v.load_universe(None, v.DEFAULT_POOLS, T("2025-09-11"), T("2025-12-04"))
    with pytest.raises(holdout.HoldoutError):
        v.load_signal_candles(v.DEFAULT_POOLS, Path("unused"), T("2017-08-01"), T("2025-12-04"))
    with pytest.raises(holdout.HoldoutError):
        v.load_liquidity(None, 1, T("2025-12-04"))


def test_there_is_no_override_of_the_holdout():
    import inspect

    from strategies.supply_demand_v1 import run_walk_forward as cli

    for module in (holdout, wf, cli):
        text = inspect.getsource(module).lower()
        assert "os.environ" not in text or module is cli  # the CLI reads only the API key and the cache path
        assert "--holdout" not in text and "allow_holdout" not in text and "skip_holdout" not in text


def _config(**changes):
    config, _ = wf.load_config(wf.DEMO_PATH)
    config = json.loads(json.dumps(config))
    config.update(changes)
    return config


def test_a_demo_configuration_that_reads_past_the_seen_window_is_refused():
    config = _config(folds=[{"fold": 1, "test_start": "2024-03-11", "test_end": "2024-06-10", "short": False}])
    with pytest.raises(wf.ConfigError, match="seen"):
        wf.validate_config(config, wf.DEMO_PATH)


def test_a_configuration_touching_the_holdout_or_moving_it_is_refused():
    late = _config(kind="pre-registered",
                   folds=[{"fold": 1, "test_start": "2025-09-11", "test_end": "2025-12-03", "short": True}])
    with pytest.raises(holdout.HoldoutError):
        wf.validate_config(late, wf.PREREG_PATH)
    with pytest.raises(wf.ConfigError, match="holdout"):
        wf.validate_config(_config(holdout_start="2026-06-01"), wf.DEMO_PATH)


def test_only_the_committed_pre_registration_file_may_be_a_pre_registered_run(tmp_path):
    config, _ = wf.load_config(wf.PREREG_PATH)
    copy = tmp_path / "walk_forward_prereg.json"
    copy.write_text(json.dumps(config))
    with pytest.raises(wf.ConfigError, match="pre-registered"):
        wf.validate_config(config, copy)
    with pytest.raises(wf.ConfigError, match="kind"):
        wf.validate_config(_config(kind="exploratory"), wf.DEMO_PATH)


@pytest.mark.parametrize("change, match", [
    ({"parameter_sets": [{"name": "limit", "entry_mode": "limit"}]}, "parameter sets"),
    ({"parameter_sets": [{"name": "limit", "entry_mode": "limit"},
                         {"name": "confirmation", "entry_mode": "confirmation"},
                         {"name": "limit2", "entry_mode": "limit"}]}, "parameter sets"),
    ({"train_start": "2023-07-01"}, "train_start"),
    ({"folds": [{"fold": 1, "test_start": "2023-12-11", "test_end": "2024-03-10", "short": False},
                {"fold": 2, "test_start": "2024-03-12", "test_end": "2024-06-09", "short": True}]}, "contiguous"),
    ({"folds": []}, "fold"),
])
def test_a_configuration_that_breaks_the_design_is_refused(change, match):
    with pytest.raises(wf.ConfigError, match=match):
        wf.validate_config(_config(**change), wf.DEMO_PATH)


# --- the selection rule ---------------------------------------------------------------------------

def summary(trades, mean_1x, unpriced=0):
    return {"trades": trades, "unpriced": unpriced, "mean_r_net_1x": mean_1x}


@pytest.mark.parametrize("limit, confirmation, expected", [
    (summary(12, 0.2), summary(15, 0.5), "confirmation"),
    (summary(12, 0.6), summary(15, 0.5), "limit"),
    (summary(12, 0.5), summary(15, 0.5), "limit"),  # a tie: limit
    (summary(9, 0.1), summary(30, 2.0), "limit"),  # fewer than 10 training trades in one mode: limit
    (summary(30, 0.1), summary(9, 2.0), "limit"),
    (summary(12, 0.1, unpriced=3), summary(30, 2.0), "limit"),  # 9 priced trades: the mean rests on 9
    (summary(10, 0.1), summary(10, 0.2), "confirmation"),  # exactly 10 in each is enough
    (summary(0, None), summary(0, None), "limit"),
])
def test_selection_picks_the_higher_training_mean_net_r_at_1x_with_limit_as_the_fallback(limit, confirmation, expected):
    mode, why = wf.select_mode({"limit": limit, "confirmation": confirmation}, min_trades=10, default="limit")
    assert mode == expected and why


# --- the statistics -------------------------------------------------------------------------------

def trade(entry, net_1x, exit_reason="target", gross=None, cost=0.1, unpriced=False):
    """A trade-log row with the columns the statistics read; net R at m x = gross - m x cost."""
    gross = net_1x + cost if gross is None else gross
    priced = not unpriced
    return {"entry_time": T(entry).isoformat(), "exit_time": (T(entry) + pd.Timedelta(hours=8)).isoformat(),
            "exit_reason": exit_reason, "gross_r": gross,
            "net_r_0x": gross if priced else None, "net_r_1x": net_1x if priced else None,
            "net_r_2x": (gross - 2 * cost) if priced else None,
            "unpriced_reason": "" if priced else "LiquidityUnavailable"}


def test_trade_statistics_by_hand():
    rows = [trade("2024-07-01", 2.9, "target"), trade("2024-07-05", -1.1, "stop"),
            trade("2024-07-09", -0.1, "breakeven_stop"), trade("2024-07-12", 0.5, "open_at_end"),
            trade("2024-07-20", 0.0, "stop", unpriced=True)]
    s = wf.trade_stats(rows, days=91.0)
    assert s["trades"] == 4 and s["priced"] == 3 and s["unpriced"] == 1 and s["open_at_end"] == 1
    assert s["win_rate_net_1x"] == pytest.approx(1 / 3)
    assert s["mean_net_r"]["1x"] == pytest.approx((2.9 - 1.1 - 0.1) / 3)
    assert s["mean_net_r"]["0x"] == pytest.approx((3.0 - 1.0 + 0.0) / 3)
    assert s["mean_net_r"]["2x"] == pytest.approx((2.8 - 1.2 - 0.2) / 3)
    assert s["exits"] == {"target": 1, "stop": 2, "breakeven_stop": 1}


def test_trade_statistics_of_a_fold_with_no_trades_are_explicit_not_missing():
    s = wf.trade_stats([], days=91.0)
    assert s["trades"] == 0 and s["priced"] == 0 and s["win_rate_net_1x"] is None
    assert s["mean_net_r"] == {"0x": None, "1x": None, "2x": None} and s["exits"] == {}


def test_bootstrap_of_a_constant_is_that_constant():
    out = wf.bootstrap_mean_interval([0.7] * 12, resamples=10_000, level=0.95, seed=50)
    assert out["n"] == 12 and out["mean"] == pytest.approx(0.7)
    assert out["low"] == pytest.approx(0.7) and out["high"] == pytest.approx(0.7)


def test_bootstrap_of_two_trades_by_hand():
    # Resampling {-1, +1} twice gives a mean of -1, 0 or +1 with probability 1/4, 1/2, 1/4, so the 2.5th and
    # 97.5th percentiles of 10,000 resampled means are -1 and +1
    out = wf.bootstrap_mean_interval([-1.0, 1.0], resamples=10_000, level=0.95, seed=50)
    assert out["low"] == -1.0 and out["high"] == 1.0 and out["mean"] == 0.0
    share_zero = out["resampled_share_equal_to_mean"]
    assert share_zero == pytest.approx(0.5, abs=0.02)


def test_bootstrap_of_a_large_normal_sample_matches_the_normal_interval():
    rng = np.random.default_rng(7)
    values = rng.normal(0.3, 2.0, 400)
    out = wf.bootstrap_mean_interval(values, resamples=10_000, level=0.95, seed=50)
    se = values.std(ddof=1) / math.sqrt(len(values))
    assert out["low"] == pytest.approx(values.mean() - 1.96 * se, abs=0.25 * se)
    assert out["high"] == pytest.approx(values.mean() + 1.96 * se, abs=0.25 * se)


def test_bootstrap_is_fixed_by_its_seed_and_records_its_settings():
    values = [2.0, -1.0, -1.2, 0.4, 3.1, -1.0, -0.9]
    a = wf.bootstrap_mean_interval(values, resamples=10_000, level=0.95, seed=50)
    c = wf.bootstrap_mean_interval(values, resamples=10_000, level=0.95, seed=50)
    d = wf.bootstrap_mean_interval(values, resamples=10_000, level=0.95, seed=51)
    assert a == c and (a["low"], a["high"]) != (d["low"], d["high"])
    assert (a["resamples"], a["level"], a["seed"], a["method"]) == (10_000, 0.95, 50, "percentile")
    assert a["low"] <= a["mean"] <= a["high"]


def test_bootstrap_of_no_trades_is_empty_not_zero():
    out = wf.bootstrap_mean_interval([], resamples=10_000, level=0.95, seed=50)
    assert out["n"] == 0 and out["mean"] is None and out["low"] is None and out["high"] is None


def funnel(by_month):
    f = df.Funnel()
    for month, counts in by_month.items():
        for reason, n in counts.items():
            for _ in range(n):
                f.record(T(month + "-15"), reason)
    return f.summary()


def test_funnels_of_several_folds_add_up_in_total_by_month_and_by_year():
    a = funnel({"2024-06": {df.ENTERED: 1, df.CURVE_HIGH: 5}, "2024-07": {df.NO_TRIGGER: 3}})
    c = funnel({"2024-07": {df.ENTERED: 2, df.CURVE_HIGH: 1}, "2025-01": {df.CURVE_UNKNOWN: 4}})
    merged = wf.merge_funnels([a, c])
    assert merged["decisions"] == 16
    assert merged["total"][df.ENTERED] == 3 and merged["total"][df.CURVE_HIGH] == 6
    assert merged["table_wait"] == 10
    assert merged["by_month"]["2024-07"] == {df.NO_TRIGGER: 3, df.ENTERED: 2, df.CURVE_HIGH: 1}
    assert list(merged["total"]) == list(df.REASONS)
    years = wf.funnel_by_year([a, c])
    assert years["2024"]["decisions"] == 12 and years["2025"]["decisions"] == 4
    assert wf.merge_funnels([])["decisions"] == 0


# --- baselines per fold: what happens when they cannot run ----------------------------------------

START = T("2024-01-01")


def series_from(opens):
    opens = np.asarray(opens, dtype=float)
    idx = pd.date_range(START, periods=len(opens), freq="15min")
    frame = pd.DataFrame({"open": opens, "high": opens, "low": opens, "close": opens}, index=idx)
    return b.PriceSeries.from_frame(frame)


def cost_model(start=START - pd.Timedelta(days=30), days=400):
    stamps = [(start + pd.Timedelta(days=i)).to_pydatetime() for i in range(days)]
    return DexCostModel(DexCostParams(pool_fee_bps=5.0), LiquiditySeries(stamps, [50_000_000.0] * days))


def walk(seed, days=60):
    rng = np.random.default_rng(seed)
    return series_from(100 * np.exp(np.cumsum(rng.normal(0.00002, 0.003, 96 * days))))


def logged(s, count):
    """Trades as the trade log holds them, made by the baselines' own exit simulator, one after another."""
    rows, free_from = [], 0
    for k in range(count):
        entry_i = int(s.decision_indices[s.decision_indices >= max(free_from, 3 + 11 * k)][0])
        entry = float(s.open[entry_i])
        stop, target = entry * 0.98, entry * 1.06
        r = b.simulate_long_exit(s, entry_i, stop=stop, target=target)
        if r is None:
            break
        free_from = r.exit_index
        rows.append({"position_id": k + 1, "entry_time": s.times_ts[entry_i].isoformat(), "entry_price": entry,
                     "initial_stop": stop, "target": target, "exit_time": r.exit_time.isoformat(),
                     "exit_price": r.exit_price, "exit_reason": r.reason, "gross_r": r.gross_r, "net_r_0x": r.gross_r,
                     "net_r_1x": r.gross_r - 0.1, "net_r_2x": r.gross_r - 0.2, "unpriced_reason": ""})
    return rows


def test_a_fold_with_no_trades_is_reported_as_such_with_buy_and_hold_still_computed():
    s = walk(1, days=20)
    out = wf.baseline_block([], s, cost_model(), seeds=20, base_seed=49)
    assert out["status"] == "no_trades"
    assert out["random_entry_percentile_1x"] is None
    assert out["buy_and_hold"]["usd"]["1x"]["total_return"] is not None
    assert out["strategy"] is None


def test_a_fold_too_crowded_for_random_trades_still_reports_the_strategy_figures(monkeypatch):
    s = walk(2, days=60)
    rows = logged(s, 4)

    def crowded(*a, **k):
        raise b.WindowTooCrowded("could not place trade 3 of 4")

    monkeypatch.setattr(b, "compare", crowded)
    out = wf.baseline_block(rows, s, cost_model(), seeds=20, base_seed=49)
    assert out["status"] == "too_crowded" and "could not place" in out["message"]
    assert out["random_entry_percentile_1x"] is None
    assert out["strategy"]["trades"] == 4
    assert out["strategy"]["usd"]["1x"]["max_drawdown"] >= 0.0
    assert out["buy_and_hold"]["usd"]["1x"]["total_return"] is not None


def test_a_baselines_value_error_is_reported_not_dropped(monkeypatch):
    s = walk(3, days=60)
    rows = logged(s, 3)

    def bad(*a, **k):
        raise ValueError("the trade log holds no priced closed trade")

    monkeypatch.setattr(b, "compare", bad)
    out = wf.baseline_block(rows, s, cost_model(), seeds=20, base_seed=49)
    assert out["status"] == "value_error" and "no priced closed trade" in out["message"]


def test_a_fold_with_an_entry_at_a_decision_time_with_no_candle_runs_and_counts_the_move():
    s = walk(5, days=150)
    rows = logged(s, 6)
    t0 = pd.Timestamp(rows[0]["entry_time"])
    i0 = s.index_of(t0)
    keep = np.arange(len(s)) != i0
    frame = pd.DataFrame({"open": s.open[keep], "high": s.high[keep], "low": s.low[keep], "close": s.close[keep]},
                         index=s.times_ts[keep])
    gapped = b.PriceSeries.from_frame(frame)  # no swap in the 15 minutes at the first entry's decision time
    j = gapped.index_of(s.times_ts[i0 + 1])
    r = b.simulate_long_exit(gapped, j, rows[0]["initial_stop"], rows[0]["target"],
                             entry_price=float(gapped.open[j]))
    assert r is not None and r.exit_time <= pd.Timestamp(rows[1]["entry_time"])
    rows[0] = dict(rows[0], entry_price=float(gapped.open[j]), exit_time=r.exit_time.isoformat(),
                   exit_price=r.exit_price, exit_reason=r.reason, gross_r=r.gross_r)
    out = wf.baseline_block(rows, gapped, cost_model(), seeds=20, base_seed=49)
    assert out["status"] == "ok" and out["strategy"]["trades"] == len(rows)
    assert out["strategy"]["entries_moved"]["count"] == 1
    assert out["replay"] == {"reproduced": len(rows), "total": len(rows)}
    account = wf._strategy_account(rows, gapped, cost_model())
    assert account["trades"] == len(rows) and account["entries_moved"]["count"] == 1


def test_baselines_on_real_synthetic_trades_give_the_percentile_and_the_drawdown_at_1pct_risk():
    s = walk(4, days=150)
    rows = logged(s, 6)
    assert len(rows) >= 4
    out = wf.baseline_block(rows, s, cost_model(), seeds=50, base_seed=49)
    assert out["status"] == "ok"
    full = b.compare(rows, s, cost_model(), seeds=50, base_seed=49)
    assert out["random_entry_percentile_1x"] == full["random_entry"]["mean_net_r"]["1x"]["strategy_percentile"]
    assert out["strategy"]["usd"]["1x"]["max_drawdown"] == full["strategy"]["usd"]["1x"]["max_drawdown"]
    assert out["buy_and_hold"]["usd"] == full["buy_and_hold"]["usd"]
    assert b.V1_DEFAULTS.risk_pct == 0.01  # the drawdown is at 1% risk per trade


# --- the runner, with a fake backtester -----------------------------------------------------------

class FakeBacktester:
    """Synthetic trades per (mode, window); records every window it was asked for."""

    pairs = ["synthetic"]

    def __init__(self, train_trades=None, fail_on=None):
        self.calls = []
        self.train_trades = train_trades or {"limit": 12, "confirmation": 12}
        self.fail_on = fail_on
        self.series = walk(11, days=200)

    def params(self, mode):
        return {"entry_mode": mode, "risk_pct": 0.01}

    def run(self, mode, window):
        holdout.check_window(window.start, window.end)  # what the real data path does
        self.calls.append((mode, window))
        if self.fail_on == (mode, window.start, window.end):
            raise RuntimeError("synthetic failure")
        is_train = window.start == T("2023-06-11")
        n = self.train_trades[mode] if is_train else 3
        bonus = 0.5 if mode == "confirmation" else 0.0
        rows = [trade(window.start + pd.Timedelta(days=2 * i + 1), 0.2 + bonus + 0.1 * (i % 3 - 1)) for i in range(n)]
        f = df.Funnel()
        for row in rows:
            f.record(T(row["entry_time"]), df.ENTERED)
        f.record(window.start, df.CURVE_HIGH)
        return rows, {"trades": n, "unpriced": 0, "mean_r_net_1x": float(np.mean([r["net_r_1x"] for r in rows]))
                      if rows else None, "funnel": f.summary()}

    def baseline_inputs(self, window):
        return self.series, cost_model(start=T("2023-01-01"), days=1500)


def run(tmp_path, backtester=None, config_path=None, **kw):
    path = config_path or wf.PREREG_PATH
    config, sha = wf.load_config(path)
    kw.setdefault("purpose", "unit test")
    return wf.run_walk_forward(config, path, sha, backtester or FakeBacktester(), ledger_dir=tmp_path / "trials",
                               writer="unit", out_dir=tmp_path / "out", git={"commit": "0" * 40, "dirty": False},
                               baseline_runner=lambda rows, window, seeds, base_seed: {"status": "skipped"}, **kw)


def test_the_runner_trains_both_modes_before_each_test_fold_and_never_asks_for_the_holdout(tmp_path):
    fake = FakeBacktester()
    run(tmp_path, fake)
    folds = wf.validate_config(wf.load_config(wf.PREREG_PATH)[0], wf.PREREG_PATH)
    expected = []
    for f in folds:
        expected += [("limit", f.train), ("confirmation", f.train), ("limit", f.test), ("confirmation", f.test)]
    assert fake.calls == expected
    assert all(w.end <= holdout.HOLDOUT_START for _, w in fake.calls)


def test_every_backtest_is_one_ledger_line_and_the_count_of_sets_comes_from_the_ledger(tmp_path):
    result = run(tmp_path)
    records = trial_ledger.verify(tmp_path / "trials" / "unit.jsonl")
    run_lines = [r for r in records if r["role"] == "run"]
    backtests = [r for r in records if r["role"] in ("train", "test")]
    assert [r["status"] for r in run_lines] == ["started", "finished"]
    assert len(backtests) == 6 * 4
    assert {(r["fold"], r["role"], r["entry_mode"]) for r in backtests} == {
        (k, role, mode) for k in range(1, 7) for role in ("train", "test") for mode in ("limit", "confirmation")}
    for r in backtests:
        assert r["param_hash"] == trial_ledger.param_hash({"entry_mode": r["entry_mode"], "risk_pct": 0.01})
        assert set(r["window"]) == {"start", "end"} and r["walk_forward"]["config_sha256"] == result["config"]["sha256"]
        assert r["trade_log"]["sha256"]
    assert result["parameter_sets_tried"]["this_run"] == 2
    assert wf.count_parameter_sets(records, run_id=result["run_id"]) == 2
    assert run_lines[-1]["parameter_sets_tried"]["this_run"] == 2


def test_the_summary_records_the_configuration_hash_and_the_three_series(tmp_path):
    result = run(tmp_path)
    assert result["config"]["sha256"] == wf.sha256_file(wf.PREREG_PATH)
    assert result["config"]["path"] == "strategies/supply_demand_v1/walk_forward_prereg.json"
    assert set(result["series"]) == {"selected", "limit", "confirmation"}
    sel = result["series"]["selected"]
    assert len(sel["folds"]) == 6 and all(f["mode"] == "confirmation" for f in sel["folds"])
    assert result["selection"][0]["mode"] == "confirmation" and result["selection"][0]["train"]["confirmation"]
    pooled = sel["pooled"]
    assert pooled["stats"]["trades"] == 18 and pooled["includes"]["folds"] == [1, 2, 3, 4, 5, 6]
    assert pooled["bootstrap"]["1x"]["resamples"] == 10_000 and pooled["bootstrap"]["1x"]["seed"] == 50
    assert set(sel["years"]) == {"2024", "2025"}
    saved = json.loads(Path(result["summary_path"]).read_text())
    assert saved["config"]["sha256"] == result["config"]["sha256"]


def test_fewer_than_ten_training_trades_select_limit_and_say_why(tmp_path):
    result = run(tmp_path, FakeBacktester(train_trades={"limit": 12, "confirmation": 9}))
    assert all(s["mode"] == "limit" and "fewer than 10" in s["why"] for s in result["selection"])


def test_a_second_run_of_the_same_design_is_refused_unless_a_reason_is_recorded(tmp_path):
    run(tmp_path)
    with pytest.raises(wf.RerunRefused, match="already"):
        run(tmp_path)
    result = run(tmp_path, rerun_reason="the first run was killed by the host")
    records = trial_ledger.verify(tmp_path / "trials" / "unit.jsonl")
    started = [r for r in records if r["role"] == "run" and r["status"] == "started"]
    assert len(started) == 2 and started[-1]["walk_forward"]["rerun_reason"] == "the first run was killed by the host"
    assert started[-1]["walk_forward"]["previous_runs"]
    assert result["rerun_reason"]


def test_a_failed_backtest_is_recorded_and_the_run_marked_failed(tmp_path):
    fake = FakeBacktester(fail_on=("confirmation", T("2023-06-11"), T("2024-09-11")))
    with pytest.raises(RuntimeError):
        run(tmp_path, fake)
    records = trial_ledger.verify(tmp_path / "trials" / "unit.jsonl")
    failed = [r for r in records if r["status"] == "failed"]
    assert [(r["role"], r.get("fold")) for r in failed] == [("train", 2), ("run", None)]
    assert failed[0]["error"]["name"] == "RuntimeError" and failed[0]["param_hash"]
    assert wf.count_parameter_sets(records) == 2


def test_the_demo_runs_on_its_own_configuration_and_is_labelled(tmp_path):
    result = run(tmp_path, config_path=wf.DEMO_PATH)
    assert result["config"]["kind"] == "demo" and "not a result" in result["label"]
    assert len(result["series"]["limit"]["folds"]) == 2


def test_without_a_baseline_runner_each_fold_and_the_pooled_span_get_the_baselines_on_their_own_window(
        tmp_path, monkeypatch):
    seen = []

    def block(rows, series, model, seeds, base_seed):
        seen.append((len(rows), seeds, base_seed))
        return {"status": "recorded"}

    fake = FakeBacktester()
    asked = []
    original = fake.baseline_inputs
    fake.baseline_inputs = lambda window: asked.append(window) or original(window)
    monkeypatch.setattr(wf, "baseline_block", block)
    config, sha = wf.load_config(wf.DEMO_PATH)
    result = wf.run_walk_forward(config, wf.DEMO_PATH, sha, fake, ledger_dir=tmp_path / "trials", writer="unit",
                                 out_dir=tmp_path / "out", purpose="unit test", git={"commit": "0" * 40})
    folds = wf.validate_config(config, wf.DEMO_PATH)
    pooled = wf.Window(folds[0].test.start, folds[-1].test.end)
    assert asked == [folds[0].test, folds[1].test, pooled] * 3  # three series: selected, limit, confirmation
    assert all(s == 1000 and base == 49 for _, s, base in seen)
    assert result["series"]["limit"]["pooled"]["baselines"] == {"status": "recorded"}


def test_the_command_refuses_loaded_data_at_or_after_the_window_it_was_loaded_for():
    from strategies.supply_demand_v1 import run_walk_forward as cli

    cli._before(pd.date_range("2024-03-01", "2024-03-10 23:45", freq="15min"), T("2024-03-11"), "15m candles")
    with pytest.raises(SystemExit, match="window end"):
        cli._before(pd.date_range("2024-03-01", "2024-03-11", freq="15min"), T("2024-03-11"), "15m candles")
    assert cli.LOAD_MARGIN == pd.Timedelta(seconds=1)


# --- review round 1: the pinned hash, reruns by name, the gate, the sensitivities --------------------

PINNED = "995d94893764715e053dd7e60e301f804647126fd0a736c38923e94484b8c288"


def test_the_pre_registration_bytes_are_pinned():
    assert wf.sha256_file(wf.PREREG_PATH) == PINNED == wf.PREREG_SHA256, (
        "walk_forward_prereg.json changed: the design was changed after it was fixed; see the amendment history in "
        "docs/v1-walk-forward.md")


def test_an_edited_pre_registration_is_refused_even_by_one_byte(tmp_path, monkeypatch):
    edited = tmp_path / "walk_forward_prereg.json"
    edited.write_bytes(wf.PREREG_PATH.read_bytes().replace(b"Fixed before", b"Fixed  before"))
    monkeypatch.setattr(wf, "PREREG_PATH", edited.resolve())
    config, _ = wf.load_config(edited)
    with pytest.raises(wf.ConfigError, match="sha256"):
        wf.validate_config(config, edited)


def test_a_second_pre_registered_run_is_refused_even_when_the_file_bytes_differ(tmp_path):
    run(tmp_path)
    assert wf.previous_runs(tmp_path / "trials", "0" * 64, "pre-registered", "v1-walk-forward")
    assert not wf.previous_runs(tmp_path / "trials", "0" * 64)  # matched by name and kind, not by bytes
    assert not wf.previous_runs(tmp_path / "trials", "0" * 64, "demo", "v1-walk-forward")


def test_a_configuration_name_cannot_leave_the_output_folder():
    with pytest.raises(wf.ConfigError, match="name"):
        wf.validate_config(_config(name="../../elsewhere"), wf.DEMO_PATH)


def test_the_primary_series_is_the_selected_one_pooled():
    config, _ = wf.load_config(wf.PREREG_PATH)
    assert config["primary"]["series"] == "selected" and config["primary"]["scope"] == "pooled"
    assert [g["item"] for g in config["gate"]] == [1, 2, 3, 4, 5, 6]
    assert all(g["rule"] for g in config["gate"])  # every item has a computable rule
    with pytest.raises(wf.ConfigError, match="primary"):
        wf.validate_config(_config(primary={"series": "limit", "scope": "pooled"}), wf.DEMO_PATH)


def _metrics(sharpe, calmar, drawdown, ret):
    return {"sharpe": sharpe, "calmar": calmar, "max_drawdown": drawdown, "total_return": ret}


def _loyo(*lows):
    return {str(2024 + i): {"trades": 10, "mean_net_r": {"1x": 0.3 if low > 0 else -0.1},
                            "bootstrap_1x": {"low": low}} for i, low in enumerate(lows)}


def _series(trades, mean_1x, low, mean_2x, passes, drawdown, strat=None, hold=None, loyo=None):
    return {"selected": {"pooled": {
        "stats": {"priced": trades, "mean_net_r": {"0x": None, "1x": mean_1x, "2x": mean_2x}},
        "bootstrap": {"1x": {"low": low}},
        "baselines": {"status": "ok", "passes_p95": passes, "random_entry_percentile_1x": 97.0,
                      "strategy": {"usd": {"1x": {**(strat or _metrics(None, None, drawdown, 0.1)),
                                                  "max_drawdown": drawdown}}},
                      "buy_and_hold": {"usd": {"1x": hold or _metrics(1.0, 2.0, 0.3, 0.5)}}},
        "leave_one_year_out": loyo if loyo is not None else _loyo(0.1, 0.1)}}}


def test_the_gate_applies_the_fixed_rules_and_never_passes_an_undefined_item():
    config, _ = wf.load_config(wf.PREREG_PATH)
    good = {g["item"]: g["status"] for g in wf.gate_check(
        config, _series(120, 0.4, 0.05, 0.1, True, 0.12, strat=_metrics(1.5, 1.0, 0.12, 0.2)))}
    assert good == {1: "pass", 2: "pass", 3: "pass", 4: "pass", 5: "pass", 6: "pass"}
    bad = {g["item"]: g["status"] for g in wf.gate_check(
        config, _series(29, 0.4, -0.2, -0.1, False, 0.25, strat=_metrics(0.5, 1.0, 0.25, 0.2), loyo=_loyo(0.1, -0.2)))}
    assert bad == {1: "fail", 2: "fail", 3: "fail", 4: "fail", 5: "fail", 6: "fail"}
    none = wf._clean(_series(0, None, None, None, None, None, loyo={}))
    none["selected"]["pooled"]["baselines"] = {"status": "no_trades", "strategy": None}
    empty = {g["item"]: g["status"] for g in wf.gate_check(config, none)}
    assert empty == {1: "not_computed", 2: "not_computed", 3: "not_computed", 4: "fail", 5: "not_computed",
                     6: "fail"}


@pytest.mark.parametrize("strat, hold, expected", [
    (_metrics(1.2, 0.5, 0.3, 0.1), _metrics(1.0, 2.0, 0.3, 0.5), True),  # higher Sharpe
    (_metrics(0.5, 2.5, 0.3, 0.1), _metrics(1.0, 2.0, 0.3, 0.5), True),  # higher Calmar
    (_metrics(0.5, 1.0, 0.15, 0.25), _metrics(1.0, 2.0, 0.3, 0.5), True),  # half the drawdown, half the return
    (_metrics(0.5, 1.0, 0.15, 0.24), _metrics(1.0, 2.0, 0.3, 0.5), False),  # return not comparable
    (_metrics(0.5, 1.0, 0.16, 0.4), _metrics(1.0, 2.0, 0.3, 0.5), False),  # drawdown not materially lower
    (_metrics(None, None, 0.1, -0.05), _metrics(None, None, 0.4, -0.2), True),  # B&H fell: same return or better
    (_metrics(None, None, 0.0, 0.0), _metrics(None, None, 0.0, 0.1), None),  # nothing comparable
])
def test_gate_item_3_reads_risk_adjusted_against_buy_and_hold(strat, hold, expected):
    assert wf.beats_buy_and_hold(strat, hold)[0] is expected


def test_gate_item_6_needs_item_1_to_hold_without_any_one_year():
    assert wf.no_single_year(_loyo(0.1, 0.2))[0] is True
    assert wf.no_single_year(_loyo(0.1, -0.01))[0] is False
    assert wf.no_single_year(_loyo(0.1))[0] is False  # one year with trades: it carries the result
    assert wf.no_single_year({})[0] is False


def test_open_at_end_trades_are_a_separate_descriptive_figure():
    rows = [trade("2024-07-01", 2.9, "target"), trade("2024-07-05", -1.1, "stop"),
            trade("2024-07-12", 0.5, "open_at_end"), trade("2024-07-20", 0.0, "stop", unpriced=True)]
    s = wf.trade_stats(rows, days=91.0)
    assert s["mean_net_r"]["1x"] == pytest.approx(0.9)  # closed priced only
    sens = s["open_at_end_sensitivity"]
    assert sens["trades"] == 3 and sens["open_at_end"] == 1
    assert sens["mean_net_r"]["1x"] == pytest.approx((2.9 - 1.1 + 0.5) / 3)


def test_leave_one_year_out_drops_each_year_in_turn():
    rows = [trade("2024-07-01", 1.0), trade("2024-08-01", 3.0), trade("2025-02-01", -1.0)]
    out = wf.leave_one_year_out(rows, {"resamples": 1000, "level": 0.95, "seed": 50})
    assert out["2024"]["trades"] == 1 and out["2024"]["mean_net_r"]["1x"] == pytest.approx(-1.0)
    assert out["2025"]["trades"] == 2 and out["2025"]["mean_net_r"]["1x"] == pytest.approx(2.0)
    assert out["2025"]["bootstrap_1x"]["n"] == 2


def test_the_run_summary_carries_the_gate_and_the_primary_series(tmp_path):
    result = run(tmp_path)
    assert result["primary"]["series"] == "selected"
    assert [g["item"] for g in result["gate"]] == [1, 2, 3, 4, 5, 6]
    assert result["gate"][3]["status"] == "fail"  # 18 synthetic trades, below 100
    assert set(result["series"]["selected"]["pooled"]["leave_one_year_out"]) == {"2024", "2025"}


def test_the_run_itself_refuses_a_second_run_of_the_same_design_with_other_bytes(tmp_path):
    run(tmp_path, config_path=wf.DEMO_PATH)
    edited = tmp_path / "demo-edited.json"
    edited.write_bytes(wf.DEMO_PATH.read_bytes().replace(b"A mechanics check", b"A  mechanics check"))
    with pytest.raises(wf.RerunRefused, match="already"):
        run(tmp_path, config_path=edited)
