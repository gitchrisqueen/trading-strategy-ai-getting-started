"""Anchored walk-forward for variant V1: the design, the selection rule and the statistics (task B07)

The plan (docs/plans/supply-demand-dex-backtest-plan.md, sections 5 and 6) judges V1 only on out-of-sample
results. The design was fixed in issue #50 before any test fold was read, and is committed as a
pre-registration file, ``walk_forward_prereg.json``. This module reads that file, checks it, and runs it
through a backtester it is given; ``run_walk_forward`` (the CLI, ``run_walk_forward.py``) gives it the
framework backtest of task B05. See docs/v1-walk-forward.md.

- Folds are anchored: training always starts 2023-06-11 and ends where the test fold starts. Windows are
  half-open, ``[start, end)``; the file's dates are inclusive days, so a fold ending 2024-09-10 ends at
  2024-09-11 00:00.
- Two parameter sets, and no more: entry mode ``limit`` and ``confirmation``, everything else at the V1
  defaults.
- Selection per fold, on training only: the mode with the higher mean net R at 1x costs. Fewer than 10
  priced training trades in either mode, or a tie: ``limit``.
- Every backtest is one line in the trial ledger (role ``train`` or ``test``, the fold, the window, the
  parameter-set hash), between a ``started`` and a ``finished`` (or ``failed``) line for the whole run.
  The count of parameter sets tried is read back from the ledger.
- The holdout lock (``holdout``) refuses any window that touches 2025-12-03. A configuration of kind
  ``demo`` must lie inside the in-sample window already read by B05 (before 2024-06-10); one of kind
  ``pre-registered`` must be the committed file itself. A second run of the same configuration is refused
  unless a reason is given, and the reason is recorded.

The statistics are pure functions (numpy and pandas); the module imports without the framework.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import math
import re
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

import numpy as np
import pandas as pd

from . import baselines, decision_funnel, holdout, trial_ledger, v1_rules as rules

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PREREG_PATH = HERE / "walk_forward_prereg.json"
DEMO_PATH = HERE / "walk_forward_demo.json"
# sha256 of the committed pre-registration: a pre-registered run refuses a file with any other bytes. Changing the
# design means changing this constant in the same commit, which review and the unit tests see.
PREREG_SHA256 = "995d94893764715e053dd7e60e301f804647126fd0a736c38923e94484b8c288"
SEEN_END = pd.Timestamp("2024-06-10")  # B05's window end (exclusive): the in-sample data already read
PRICED_START = pd.Timestamp("2023-06-11")
FAMILY = "v1-long-demand"  # the backtest family of task B05; one parameter set keeps one hash across tasks
RUN_FAMILY = "v1-walk-forward"
MODES = ("limit", "confirmation")
MULTIPLIER_KEYS = ("0x", "1x", "2x")
KINDS = ("pre-registered", "demo")
LABELS = {
    "pre-registered": "Pre-registered anchored walk-forward: the out-of-sample run of the design in issue #50.",
    "demo": "Mechanics check inside the in-sample window already read by B05: not a result and not out of sample.",
}
DAY = pd.Timedelta(days=1)


class ConfigError(SystemExit):
    """The configuration is not the design: a run stops."""


class RerunRefused(SystemExit):
    """The ledger already holds a run of this configuration and no reason for another was given."""


@dataclass(frozen=True)
class Window:
    start: pd.Timestamp
    end: pd.Timestamp  # exclusive

    def as_dict(self) -> Dict[str, str]:
        return {"start": self.start.isoformat(), "end": self.end.isoformat()}

    @property
    def days(self) -> float:
        return float((self.end - self.start) / DAY)


@dataclass(frozen=True)
class Fold:
    fold: int
    train: Window
    test: Window
    short: bool


# ---------------------------------------------------------------------------
# The configuration
# ---------------------------------------------------------------------------

def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_config(path: Path) -> Tuple[Dict[str, Any], str]:
    """The configuration and the sha256 of the file's bytes (what a run records)."""
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")), sha256_file(path)


def shown_path(path: Path) -> str:
    """A path as a record shows it: relative to the repository, or the bare file name (the repo is public)."""
    path = Path(path).resolve()
    return str(path.relative_to(REPO)) if path.is_relative_to(REPO) else path.name


def _day(value: str, what: str) -> pd.Timestamp:
    t = pd.Timestamp(value)
    if t != t.normalize() or t.tzinfo is not None:
        raise ConfigError(f"{what} must be a calendar day (YYYY-MM-DD), got {value!r}")
    return t


def validate_config(config: Mapping[str, Any], path: Path) -> List[Fold]:
    """Check a configuration against the design of issue #50 and return its folds."""
    kind = config.get("kind")
    if kind not in KINDS:
        raise ConfigError(f"kind must be one of {KINDS}, got {kind!r}")
    if kind == "pre-registered" and Path(path).resolve() != PREREG_PATH:
        raise ConfigError(f"a pre-registered run reads only {shown_path(PREREG_PATH)}, not {Path(path).name}")
    if kind == "pre-registered" and sha256_file(path) != PREREG_SHA256:
        raise ConfigError(f"{shown_path(PREREG_PATH)} does not have the pre-registered sha256 {PREREG_SHA256}: the "
                          "design was changed after it was fixed")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", str(config.get("name", ""))):
        raise ConfigError("name must be letters, digits, '.', '_' or '-' (it names the output folder)")
    if config.get("primary") != {**(config.get("primary") or {}), "series": "selected", "scope": "pooled"}:
        raise ConfigError("primary must be the selected series, pooled")
    if [g.get("item") for g in config.get("gate") or []] != [1, 2, 3, 4, 5, 6]:
        raise ConfigError("gate must list plan section 6 items 1 to 6")
    if _day(config.get("holdout_start", ""), "holdout_start") != holdout.HOLDOUT_START:
        raise ConfigError(f"holdout_start must be {holdout.HOLDOUT_START.date()}: a configuration cannot move the "
                          "holdout")
    train_start = _day(config.get("train_start", ""), "train_start")
    priced_start = _day(config.get("priced_window_start", ""), "priced_window_start")
    if train_start != PRICED_START or priced_start != PRICED_START:
        raise ConfigError(f"train_start and priced_window_start must be {PRICED_START.date()} (anchored folds)")
    if config.get("anchored") is not True:
        raise ConfigError("the design is anchored walk-forward: anchored must be true")
    sets = config.get("parameter_sets") or []
    if [(s.get("name"), s.get("entry_mode"), len(s)) for s in sets] != [(m, m, 2) for m in MODES]:
        raise ConfigError(f"the design has two parameter sets, entry mode {MODES[0]!r} and {MODES[1]!r}, and no more")
    sel = config.get("selection") or {}
    if (sel.get("on"), sel.get("metric"), sel.get("min_train_trades"), sel.get("fewer_than_min_in_either_mode"),
            sel.get("tie")) != ("train", "mean_net_r_1x", 10, "limit", "limit"):
        raise ConfigError("selection must be: on train, mean_net_r_1x, min_train_trades 10, limit when fewer, "
                          "limit on a tie")
    stats = config.get("statistics") or {}
    if stats.get("max_drawdown_risk_pct") != baselines.V1_DEFAULTS.risk_pct:
        raise ConfigError(f"max_drawdown_risk_pct must be the V1 risk per trade, {baselines.V1_DEFAULTS.risk_pct}")
    if stats.get("cost_multipliers") != [0, 1, 2]:
        raise ConfigError("cost_multipliers must be [0, 1, 2]")
    raw = config.get("folds") or []
    if not raw:
        raise ConfigError("a configuration needs at least one fold")
    folds: List[Fold] = []
    for k, item in enumerate(raw, start=1):
        if item.get("fold") != k:
            raise ConfigError(f"folds must be numbered from 1 in order; item {k} says {item.get('fold')!r}")
        start = _day(item["test_start"], f"fold {k} test_start")
        end = _day(item["test_end"], f"fold {k} test_end") + DAY  # inclusive day to exclusive end
        if folds and start != folds[-1].test.end:
            raise ConfigError(f"fold {k} starts {start.date()}: test folds must be contiguous "
                              f"(fold {k - 1} ends {(folds[-1].test.end - DAY).date()})")
        if not start < end or start <= train_start:
            raise ConfigError(f"fold {k}: test window {start.date()} to {(end - DAY).date()} is empty or not after "
                              "training starts")
        fold = Fold(k, Window(train_start, start), Window(start, end), bool(item.get("short", False)))
        holdout.check_window(fold.train.start, fold.train.end, f"fold {k} training window")
        holdout.check_window(fold.test.start, fold.test.end, f"fold {k} test window")
        if kind == "demo" and fold.test.end > SEEN_END:
            raise ConfigError(f"a demo stays inside the window already seen (before {SEEN_END.date()}); fold {k} "
                              f"ends {(fold.test.end - DAY).date()}")
        folds.append(fold)
    return folds


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------

def priced_count(summary: Mapping[str, Any]) -> int:
    """Closed trades the cost model priced: the trades the mean net R rests on."""
    return int(summary.get("trades") or 0) - int(summary.get("unpriced") or 0)


def select_mode(train: Mapping[str, Mapping[str, Any]], min_trades: int = 10,
                default: str = "limit") -> Tuple[str, str]:
    """The mode to test on a fold, from the training summaries of both modes, and why."""
    counts = {m: priced_count(train[m]) for m in MODES}
    few = [m for m in MODES if counts[m] < min_trades]
    if few:
        return default, (f"fewer than {min_trades} priced training trades in {', '.join(few)} "
                         f"({', '.join(f'{m} {counts[m]}' for m in MODES)}): {default}")
    means = {m: float(train[m]["mean_r_net_1x"]) for m in MODES}
    best = max(means.values())
    leaders = [m for m in MODES if means[m] == best]
    if len(leaders) > 1:
        return default, f"tie at mean net R {best:.6g} at 1x: {default}"
    other = next(m for m in MODES if m != leaders[0])
    return leaders[0], (f"higher training mean net R at 1x: {leaders[0]} {means[leaders[0]]:.6g} against "
                        f"{other} {means[other]:.6g}")


# ---------------------------------------------------------------------------
# Statistics (pure)
# ---------------------------------------------------------------------------

def _mean(values: Sequence[float]) -> Optional[float]:
    return float(np.mean(values)) if len(values) else None


def priced_trades(rows: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """Closed trades with a net R: what every net figure is computed on (as ``v1_rules.summarise``)."""
    return [r for r in rows if r["exit_reason"] != rules.EXIT_OPEN and r.get("net_r_1x") is not None]


def trade_stats(rows: Sequence[Mapping[str, Any]], days: float) -> Dict[str, Any]:
    """Trade count, win rate, mean net R at 0x, 1x and 2x and exits by reason, from trade-log rows.

    The counts, the win rate (net R at 1x above 0), the exits and the 1x and 2x means come from
    ``v1_rules.summarise``; only the 0x mean is added here. Open and unpriced trades are counted, never used.
    """
    s = rules.summarise(rows, days)
    priced = priced_trades(rows)
    return {"trades": s["trades"], "priced": len(priced), "unpriced": s["unpriced"], "open_at_end": s["open_at_end"],
            "trades_per_month": s["trades_per_month"], "win_rate_net_1x": s["win_rate_net_1x"],
            "mean_r_gross": s["mean_r_gross"],
            "mean_net_r": {"0x": _mean([float(r["net_r_0x"]) for r in priced]), "1x": s["mean_r_net_1x"],
                           "2x": s["mean_r_net_2x"]},
            "exits": dict(s["exits"]), "days": days,
            "open_at_end_sensitivity": open_marked_means(rows)}


def open_marked_means(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Descriptive only: mean net R with trades still open at the window's end included, marked at the end price
    (the trade log prices them with the cost model, exit not charged as a stop). Unpriced trades stay out."""
    used = [r for r in rows if r.get("net_r_1x") is not None]
    return {"trades": len(used), "open_at_end": sum(1 for r in used if r["exit_reason"] == rules.EXIT_OPEN),
            "mean_net_r": {k: _mean([float(r[f"net_r_{k}"]) for r in used]) for k in MULTIPLIER_KEYS}}


def bootstrap_mean_interval(values: Sequence[float], resamples: int, level: float, seed: int) -> Dict[str, Any]:
    """Percentile bootstrap interval of the mean: ``resamples`` resamples of the values with replacement, each the
    size of the sample, from ``numpy.random.default_rng(seed)``; the interval is the (1 - level) / 2 and
    (1 + level) / 2 percentiles of the resampled means (numpy's default linear interpolation)."""
    v = np.asarray(list(values), dtype=float)
    out: Dict[str, Any] = {"n": int(len(v)), "resamples": resamples, "level": level, "seed": seed,
                           "method": "percentile", "mean": None, "low": None, "high": None}
    if len(v) == 0:
        return out
    rng = np.random.default_rng(seed)
    means = np.empty(resamples)
    chunk = max(1, 2_000_000 // len(v))
    for i in range(0, resamples, chunk):
        k = min(chunk, resamples - i)
        means[i:i + k] = v[rng.integers(0, len(v), size=(k, len(v)))].mean(axis=1)
    tail = (1.0 - level) / 2.0 * 100.0
    low, high = np.percentile(means, [tail, 100.0 - tail])
    out.update(mean=float(v.mean()), low=float(low), high=float(high),
               resampled_share_equal_to_mean=float(np.mean(np.isclose(means, v.mean()))))
    return out


def bootstrap_block(rows: Sequence[Mapping[str, Any]], spec: Mapping[str, Any]) -> Dict[str, Any]:
    """The bootstrap interval of per-trade net R at each cost multiplier, with the same seed for each."""
    priced = priced_trades(rows)
    return {key: bootstrap_mean_interval([float(r[f"net_r_{key}"]) for r in priced], spec["resamples"],
                                         spec["level"], spec["seed"]) for key in MULTIPLIER_KEYS}


def merge_funnels(funnels: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Several decision-funnel summaries (``decision_funnel.Funnel.summary``) added up, in the same form."""
    months: Dict[str, Counter] = {}
    for f in funnels:
        for month, counts in f.get("by_month", {}).items():
            months.setdefault(month, Counter()).update(counts)
    total: Counter = Counter()
    for counts in months.values():
        total.update(counts)
    decisions = sum(int(f.get("decisions", 0)) for f in funnels)
    if sum(total.values()) != decisions:
        raise ValueError(f"the funnels hold {sum(total.values())} reasons for {decisions} decisions")
    return {"decisions": decisions, "total": {r: total.get(r, 0) for r in decision_funnel.REASONS},
            "table_wait": sum(total.get(r, 0) for r in decision_funnel.TABLE_WAIT),
            "by_month": {m: dict(months[m]) for m in sorted(months)}}


def funnel_by_year(funnels: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The merged funnel split by calendar year of the decision."""
    merged = merge_funnels(funnels)
    years: Dict[str, Dict[str, Any]] = {}
    for month, counts in merged["by_month"].items():
        years.setdefault(month[:4], {"decisions": 0, "by_month": {}})
        years[month[:4]]["by_month"][month] = counts
        years[month[:4]]["decisions"] += sum(counts.values())
    return {y: merge_funnels([years[y]]) for y in sorted(years)}


def _baseline_trades(rows: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """The trades ``baselines.compare`` uses: closed, with no ``unpriced_reason``."""
    return [r for r in rows if r["exit_reason"] != rules.EXIT_OPEN and baselines._is_blank(r.get("unpriced_reason"))]


def _strategy_account(rows: Sequence[Mapping[str, Any]], series: baselines.PriceSeries,
                      model) -> Optional[Dict[str, Any]]:
    """The strategy's account on its priced closed trades, as ``baselines.compare`` computes it (1% risk)."""
    priced = _baseline_trades(rows)
    if not priced:
        return None
    placed = [baselines._placed_from_log(r, series) for r in priced]
    days = float((series.end_time - series.times_ts[series.decision_indices[0]]) / DAY)
    usd = {}
    for key, m in zip(baselines.MULTIPLIER_KEYS, baselines.MULTIPLIERS):
        acct = baselines.run_account(placed, series, model, m, curve=True)
        usd[key] = baselines.equity_metrics(acct.curve, days)
    return {"trades": len(placed), "usd": usd, "entries_moved": baselines.entries_moved(priced, placed, series)}


def _buy_and_hold(series: baselines.PriceSeries, model) -> Dict[str, Any]:
    try:
        bh = {key: baselines.buy_and_hold(series, model, multiplier=m)
              for key, m in zip(baselines.MULTIPLIER_KEYS, baselines.MULTIPLIERS)}
    except Exception as e:  # reported, never dropped
        return {"status": type(e).__name__, "message": str(e)[:300]}
    return {"status": "ok", "usd": {k: v["usd"] for k, v in bh.items()},
            "asset": {k: v["asset"] for k, v in bh.items()}, "entry": bh["1x"]["entry"], "exit": bh["1x"]["exit"]}


def baseline_block(rows: Sequence[Mapping[str, Any]], series: baselines.PriceSeries, model, seeds: int,
                   base_seed: int) -> Dict[str, Any]:
    """Random-entry percentile, buy-and-hold and the strategy's drawdown at 1% risk over one span.

    ``status`` says what was computed: ``ok`` (``baselines.compare`` ran); ``no_trades`` (no priced closed trade,
    so no random-entry run: the random baseline is defined by the strategy's trade count); ``too_crowded``
    (``WindowTooCrowded``: the span cannot hold that many random trades); ``value_error`` or another exception's
    name (with its message). Buy-and-hold, and the strategy's own account when it has trades, are computed in
    every case, so a fold is never silently missing.
    """
    out: Dict[str, Any] = {"status": "ok", "message": "", "seeds": seeds, "base_seed": base_seed,
                           "random_entry_percentile": {k: None for k in MULTIPLIER_KEYS},
                           "random_entry_percentile_1x": None, "p_value_1x": None, "passes_p95": None}
    if not _baseline_trades(rows):
        out.update(status="no_trades", message="no priced closed trade in the span", strategy=None,
                   buy_and_hold=_buy_and_hold(series, model))
        return out
    try:
        result = baselines.compare(rows, series, model, seeds=seeds, base_seed=base_seed)
    except baselines.WindowTooCrowded as e:
        out.update(status="too_crowded", message=str(e))
    except ValueError as e:
        out.update(status="value_error", message=str(e))
    except Exception as e:  # reported, never dropped
        out.update(status=type(e).__name__, message=str(e)[:300])
    else:
        mean_r = result["random_entry"]["mean_net_r"]
        out.update(random_entry_percentile={k: mean_r[k]["strategy_percentile"] for k in MULTIPLIER_KEYS},
                   random_entry_percentile_1x=mean_r["1x"]["strategy_percentile"], p_value_1x=mean_r["1x"]["p_value"],
                   random_p95_1x=mean_r["1x"]["p95"], passes_p95=result["random_entry"]["passes_p95"],
                   strategy={"trades": result["strategy"]["trades"], "usd": result["strategy"]["usd"],
                             "excluded": result["strategy"]["excluded"],
                             "entries_moved": result["strategy"]["entries_moved"]},
                   buy_and_hold={"status": "ok", **result["buy_and_hold"]},
                   replay={"reproduced": result["replay"]["reproduced"], "total": result["replay"]["total"]},
                   warnings=result["warnings"], detail=result)
        return out
    out["strategy"] = _strategy_account(rows, series, model)
    out["buy_and_hold"] = _buy_and_hold(series, model)
    return out


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------

def ledger_records(ledger_dir: Path) -> List[Tuple[str, Dict[str, Any]]]:
    """Every record of every ledger file in the folder, verified, as (file name, record)."""
    out = []
    for path in sorted(Path(ledger_dir).glob("*.jsonl")):
        out += [(path.name, r) for r in trial_ledger.verify(path)]
    return out


def previous_runs(ledger_dir: Path, config_sha: str, kind: Optional[str] = None,
                  name: Optional[str] = None) -> List[str]:
    """``file:seq`` of every earlier run of this configuration the ledgers hold (its ``started`` lines): the same
    file bytes, or, whatever the bytes, the same configuration ``name`` and ``kind`` (an edited copy of the
    pre-registration is still the same design)."""
    out = []
    for file, r in ledger_records(ledger_dir):
        w = r.get("walk_forward", {})
        same = w.get("config_sha256") == config_sha or (
            kind is not None and name is not None and w.get("kind") == kind and w.get("name") == name)
        if r.get("role") == "run" and r.get("status") == "started" and same:
            out.append(f"{file}:{r['seq']}")
    return out


def count_parameter_sets(records: Sequence[Mapping[str, Any]], run_id: Optional[str] = None,
                         family: str = FAMILY) -> int:
    """Distinct parameter-set hashes among the backtest lines (of one run, or of every run of the family)."""
    return len({r["param_hash"] for r in records
                if r.get("family") == family and r.get("param_hash") and r.get("role", "backtest") != "run"
                and (run_id is None or r.get("walk_forward", {}).get("run_id") == run_id)})


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

class Backtester(Protocol):
    pairs: Sequence[str]

    def params(self, mode: str) -> Dict[str, Any]: ...

    def run(self, mode: str, window: Window) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]: ...

    def baseline_inputs(self, window: Window) -> Tuple[baselines.PriceSeries, Any]: ...


def _clean(value):
    return json.loads(json.dumps(baselines._clean(value), default=str))


def _years(rows, windows: Sequence[Window], funnels, spec) -> Dict[str, Any]:
    by_year: Dict[str, List] = {}
    for r in rows:
        by_year.setdefault(str(pd.Timestamp(r["entry_time"]).year), []).append(r)
    funnel_years = funnel_by_year(funnels)
    out = {}
    for year in sorted(set(by_year) | set(funnel_years)):
        y0, y1 = pd.Timestamp(f"{year}-01-01"), pd.Timestamp(f"{int(year) + 1}-01-01")
        days = sum(max(0.0, float((min(w.end, y1) - max(w.start, y0)) / DAY)) for w in windows)
        out[year] = {"stats": trade_stats(by_year.get(year, []), days),
                     "bootstrap": bootstrap_block(by_year.get(year, []), spec),
                     "funnel": funnel_years.get(year, merge_funnels([]))}
    return out


def series_report(name: str, fold_runs: Sequence[Dict[str, Any]], spec: Mapping[str, Any], pooled_window: Window,
                  baseline_runner) -> Dict[str, Any]:
    """Per fold, per year and pooled figures of one series (each fold: its mode's test log and funnel)."""
    boot = spec["bootstrap"]
    seeds, base_seed = spec["random_entry"]["seeds"], spec["random_entry"]["base_seed"]
    folds = []
    for f in fold_runs:
        folds.append({"fold": f["fold"], "mode": f["mode"], "short": f["short"], "window": f["window"].as_dict(),
                      "stats": trade_stats(f["rows"], f["window"].days), "bootstrap": bootstrap_block(f["rows"], boot),
                      "funnel": f["funnel"], "baselines": baseline_runner(f["rows"], f["window"], seeds, base_seed)})
    rows = [r for f in fold_runs for r in f["rows"]]
    funnels = [f["funnel"] for f in fold_runs]
    pooled = {"window": pooled_window.as_dict(), "stats": trade_stats(rows, sum(f["window"].days for f in fold_runs)),
              "bootstrap": bootstrap_block(rows, boot), "funnel": merge_funnels(funnels),
              "baselines": baseline_runner(rows, pooled_window, seeds, base_seed),
              "includes": {
                  "folds": [f["fold"] for f in fold_runs],
                  "folds_with_no_priced_trade": [f["fold"] for f in fold_runs if not priced_trades(f["rows"])],
                  "short_folds": [f["fold"] for f in fold_runs if f["short"]],
                  "note": ("Every fold is included, with no trade where it had none. Net figures use priced closed "
                           "trades only; open_at_end and unpriced trades are counted and left out. A fold whose "
                           "baselines could not run does not change the pooled baselines, which are computed on the "
                           "whole out-of-sample span with the pooled trades.")}}
    pooled["leave_one_year_out"] = leave_one_year_out(rows, boot)
    return {"series": name, "folds": folds,
            "years": _years(rows, [f["window"] for f in fold_runs], funnels, boot), "pooled": pooled}


def leave_one_year_out(rows: Sequence[Mapping[str, Any]], spec: Mapping[str, Any]) -> Dict[str, Any]:
    """Pooled trade count, mean net R and bootstrap interval with each calendar year of entry (of a priced trade)
    left out in turn: the input to plan section 6 item 6."""
    years = sorted({str(pd.Timestamp(r["entry_time"]).year) for r in priced_trades(rows)})
    out = {}
    for year in years:
        rest = [r for r in rows if str(pd.Timestamp(r["entry_time"]).year) != year]
        priced = priced_trades(rest)
        out[year] = {"trades": len(priced), "mean_net_r": {k: _mean([float(r[f"net_r_{k}"]) for r in priced])
                                                           for k in MULTIPLIER_KEYS},
                     "bootstrap_1x": bootstrap_mean_interval([float(r["net_r_1x"]) for r in priced],
                                                             spec["resamples"], spec["level"], spec["seed"])}
    return out


def beats_buy_and_hold(strategy: Optional[Mapping[str, Any]],
                       hold: Optional[Mapping[str, Any]]) -> Tuple[Optional[bool], Dict[str, Any]]:
    """Gate item 3 by the rule in the pre-registration: higher Sharpe, or higher Calmar, or at most half the max
    drawdown with at least half the total return (at least the same return when buy-and-hold's is not positive).
    A comparison with an undefined figure does not count; None when no comparison can be made."""
    inputs = {"strategy": strategy, "buy_and_hold": hold}
    if not strategy or not hold:
        return None, inputs
    checks = []
    for key in ("sharpe", "calmar"):
        a, b = strategy.get(key), hold.get(key)
        if a is not None and b is not None:
            checks.append(a > b)
    dd_s, dd_h = strategy.get("max_drawdown"), hold.get("max_drawdown")
    r_s, r_h = strategy.get("total_return"), hold.get("total_return")
    if None not in (dd_s, dd_h, r_s, r_h) and dd_h > 0:
        enough = r_s >= (0.5 * r_h if r_h > 0 else r_h)
        checks.append(dd_s <= 0.5 * dd_h and enough)
    return (any(checks) if checks else None), inputs


def no_single_year(left_out: Mapping[str, Mapping[str, Any]]) -> Tuple[Optional[bool], Dict[str, Any]]:
    """Gate item 6 by the rule in the pre-registration: item 1 at 1x still holds with any one year left out."""
    inputs = {y: {"trades": v["trades"], "mean_net_r_1x": v["mean_net_r"]["1x"],
                  "bootstrap_low_1x": v["bootstrap_1x"]["low"]} for y, v in left_out.items()}
    if len(left_out) < 2:
        return False, inputs
    ok = all(v["trades"] >= 1 and v["mean_net_r_1x"] is not None and v["mean_net_r_1x"] > 0
             and v["bootstrap_low_1x"] is not None and v["bootstrap_low_1x"] > 0 for v in inputs.values())
    return ok, inputs


def gate_check(config: Mapping[str, Any], series: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Plan section 6 on the primary series (selected, pooled), by the rules the configuration fixes.

    Each item is ``pass``, ``fail``, ``not_computed`` (an input is missing, for example the baselines did not
    run) or ``undefined`` (no rule was fixed before the run: never a pass)."""
    pooled = series[config["primary"]["series"]]["pooled"]
    stats, boot, base = pooled["stats"], pooled["bootstrap"], pooled["baselines"]
    m1, m2, low = stats["mean_net_r"]["1x"], stats["mean_net_r"]["2x"], boot["1x"]["low"]
    strategy = base.get("strategy") or {}
    drawdown = (strategy.get("usd") or {}).get("1x", {}).get("max_drawdown")
    values = {
        1: (None if None in (m1, m2, low) else (m1 > 0 and low > 0 and m2 >= 0),
            {"mean_net_r_1x": m1, "bootstrap_low_1x": low, "mean_net_r_2x": m2}),
        2: (base.get("passes_p95"), {"random_entry_percentile_1x": base.get("random_entry_percentile_1x"),
                                     "baselines_status": base.get("status")}),
        4: (stats["priced"] >= 100, {"priced_trades": stats["priced"]}),
        5: (None if drawdown is None else drawdown <= 0.20, {"max_drawdown_1x": drawdown}),
        3: beats_buy_and_hold((strategy.get("usd") or {}).get("1x"),
                              ((base.get("buy_and_hold") or {}).get("usd") or {}).get("1x")),
        6: no_single_year(pooled.get("leave_one_year_out") or {}),
    }
    out = []
    for item in config["gate"]:
        k = item["item"]
        if item.get("rule") is None:
            out.append({"item": k, "status": "undefined", "rule": None})
            continue
        ok, inputs = values[k]
        status = "not_computed" if ok is None else ("pass" if ok else "fail")
        out.append({"item": k, "status": status, "rule": item["rule"], "inputs": inputs})
    return out


def run_walk_forward(config: Mapping[str, Any], config_path: Path, config_sha: str, backtester: Backtester,
                     ledger_dir: Path, writer: str, out_dir: Path, purpose: str, git: Mapping[str, Any],
                     rerun_reason: Optional[str] = None,
                     baseline_runner: Optional[Callable[..., Dict[str, Any]]] = None,
                     now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC)) -> Dict[str, Any]:
    """Run every fold of a checked configuration, record every backtest, and write the summary."""
    folds = validate_config(config, config_path)
    if sha256_file(config_path) != config_sha:
        raise ConfigError("the configuration file changed after it was read")
    ledger_dir, out_dir = Path(ledger_dir), Path(out_dir)
    earlier = previous_runs(ledger_dir, config_sha, config["kind"], config["name"])
    if earlier and not (rerun_reason and rerun_reason.strip()):
        raise RerunRefused(f"the ledger already holds a run of this configuration ({', '.join(earlier)}); "
                           "a second run needs --rerun-reason, which is recorded")
    if baseline_runner is None:
        def baseline_runner(rows, window, seeds, base_seed):
            series, model = backtester.baseline_inputs(window)
            return baseline_block(rows, series, model, seeds, base_seed)

    stamp = now().strftime("%Y%m%dT%H%M%SZ")
    run_id = f"{config['name']}-{stamp}"
    ledger_path = ledger_dir / f"{writer}.jsonl"
    run_dir = out_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    shown_config = shown_path(config_path)
    whole = Window(folds[0].train.start, folds[-1].test.end)
    wf_base = {"run_id": run_id, "config": shown_config, "config_sha256": config_sha, "kind": config["kind"],
               "name": config["name"]}
    base = {"family": FAMILY, "purpose": purpose, "git": dict(git), "writer": writer, "pairs": list(backtester.pairs)}
    trial_ledger.append(ledger_path, _clean({
        **base, "family": RUN_FAMILY, "time": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "role": "run",
        "status": "started", "window": whole.as_dict(),
        "walk_forward": {**wf_base, "folds": len(folds), "parameter_sets": list(MODES),
                         "rerun_reason": rerun_reason or None, "previous_runs": earlier}}))
    params = {m: backtester.params(m) for m in MODES}
    hashes = {m: trial_ledger.param_hash(params[m]) for m in MODES}
    backtests = 0

    def backtest(fold: Fold, role: str, mode: str, window: Window, selected: Optional[bool] = None):
        nonlocal backtests
        record = {**base, "time": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "role": role, "fold": fold.fold,
                  "entry_mode": mode, "window": window.as_dict(), "params": params[mode], "param_hash": hashes[mode],
                  "status": "failed", "stage": "backtest",
                  "walk_forward": {**wf_base, "short": fold.short, **({} if selected is None else
                                                                      {"selected": selected})}}
        began = time.time()
        backtests += 1
        try:
            rows, summary = backtester.run(mode, window)
            stem = run_dir / f"fold{fold.fold}-{role}-{mode}"
            pd.DataFrame(rows).to_csv(f"{stem}-trades.csv", index=False)
            Path(f"{stem}-summary.json").write_text(json.dumps(_clean(summary), indent=2) + "\n")
            log = Path(f"{stem}-trades.csv")
            record.update(status="finished", stage="done", summary=summary,
                          trade_log={"path": shown_path(log), "sha256": sha256_file(log)})
            return rows, summary
        except BaseException as e:
            record["error"] = {"name": type(e).__name__, "message": trial_ledger.redact(str(e))[:500]}
            raise
        finally:
            record["wall_seconds"] = round(time.time() - began, 1)
            trial_ledger.append(ledger_path, _clean(record))

    try:
        selection, fold_runs = [], {name: [] for name in ("selected", *MODES)}
        for fold in folds:
            train = {m: backtest(fold, "train", m, fold.train)[1] for m in MODES}
            mode, why = select_mode(train, config["selection"]["min_train_trades"],
                                    config["selection"]["fewer_than_min_in_either_mode"])
            selection.append({"fold": fold.fold, "mode": mode, "why": why, "train_window": fold.train.as_dict(),
                              "train": {m: {"trades": train[m].get("trades"), "priced": priced_count(train[m]),
                                            "mean_net_r_1x": train[m].get("mean_r_net_1x")} for m in MODES}})
            for m in MODES:
                rows, summary = backtest(fold, "test", m, fold.test, selected=(m == mode))
                run = {"fold": fold.fold, "mode": m, "short": fold.short, "window": fold.test, "rows": rows,
                       "funnel": summary.get("funnel") or merge_funnels([])}
                fold_runs[m].append(run)
                if m == mode:
                    fold_runs["selected"].append(run)
        pooled_window = Window(folds[0].test.start, folds[-1].test.end)
        spec = config["statistics"]
        series = {name: series_report(name, runs, spec, pooled_window, baseline_runner)
                  for name, runs in fold_runs.items()}
        records = trial_ledger.verify(ledger_path)
        family_records = [r for _, r in ledger_records(ledger_dir)]
        tried = {"this_run": count_parameter_sets(records, run_id=run_id),
                 "family_all_ledgers": count_parameter_sets(family_records),
                 "hashes": {m: hashes[m] for m in MODES}}
        result = _clean({
            "run_id": run_id, "label": LABELS[config["kind"]], "purpose": purpose, "git": dict(git),
            "config": {"path": shown_config, "sha256": config_sha, "kind": config["kind"], "source": config["source"]},
            "holdout_start": holdout.HOLDOUT_START.isoformat(), "rerun_reason": rerun_reason or None,
            "folds": [{"fold": f.fold, "train": f.train.as_dict(), "test": f.test.as_dict(), "short": f.short}
                      for f in folds],
            "selection": selection, "parameter_sets_tried": tried, "backtests": backtests,
            "primary": config["primary"], "gate": gate_check(config, series),
            "ledger": {"file": shown_path(ledger_path)}, "series": series})
        summary_path = run_dir / "walk-forward-summary.json"
        summary_path.write_text(json.dumps(result, indent=2) + "\n")
        result["summary_path"] = str(summary_path)
    except BaseException as e:
        trial_ledger.append(ledger_path, _clean({
            **base, "family": RUN_FAMILY, "time": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "role": "run",
            "status": "failed", "window": whole.as_dict(), "walk_forward": wf_base, "backtests": backtests,
            "error": {"name": type(e).__name__, "message": trial_ledger.redact(str(e))[:500]}}))
        raise
    trial_ledger.append(ledger_path, _clean({
        **base, "family": RUN_FAMILY, "time": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "role": "run",
        "status": "finished", "window": whole.as_dict(), "walk_forward": wf_base, "backtests": backtests,
        "parameter_sets_tried": tried,
        "summary": {"path": shown_path(summary_path), "sha256": sha256_file(summary_path)}}))
    return result
