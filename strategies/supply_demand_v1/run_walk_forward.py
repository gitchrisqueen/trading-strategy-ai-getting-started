"""Run the V1 walk-forward of a configuration file through the framework backtest (task B07)

The design, the selection rule and the statistics are in ``walk_forward`` (pure); this module gives it the
backtest of task B05 (``v1_backtest.run_one``: the same ``decide_trades``, trade log, funnel and cost model)
and the price series the baselines need. A plain loop over the two parameter sets, not the framework's grid
search: ``run_one`` keeps each run's trade log and funnel in a closure, which grid search's worker processes
would not return, and the design has two sets only. See docs/v1-walk-forward.md.

Needs the framework environment (docs/environment.md) and TRADING_STRATEGY_API_KEY in the environment (never in
a file). From the repository root, the demonstration (inside the window already seen; a mechanics check):

    TRADING_STRATEGY_API_KEY=<key> BASE_BINANCE_API_URL=https://data-api.binance.vision \\
        .venv/bin/python -m strategies.supply_demand_v1.run_walk_forward \\
        --config strategies/supply_demand_v1/walk_forward_demo.json --out-dir "$(mktemp -d)" --purpose "<why>"

The pre-registered run (task B08 only) is the same command with
``--config strategies/supply_demand_v1/walk_forward_prereg.json``. Nothing in this command moves the holdout.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

import pandas as pd

from . import baselines, holdout, trial_ledger, v1_backtest, walk_forward as wf
from .types import EntryMode

DEFAULT_LOG_DIR = wf.REPO / "docs" / "results" / "walk-forward"
LOAD_MARGIN = pd.Timedelta(seconds=1)  # signals and TVL are requested up to a window's end less this
UNIVERSE_LEAD = pd.Timedelta(days=7)  # as v1_backtest: candles from a week before the first window


@dataclass
class _Data:
    universe: Any
    signal_dir: Path
    costs: Dict[int, Any]
    pool_names: Dict[int, str]
    m15: Dict[int, pd.DataFrame]


class FrameworkBacktester:
    """``walk_forward.Backtester`` on the framework: one data load per window end, reused by every window ending
    there. No data at or after a window's end reaches a backtest (candles that open at the end are dropped, signals
    and TVL are requested up to one second before it), so a window ending at the holdout start uses nothing in it."""

    def __init__(self, client, pools, work_dir: Path, history_start: pd.Timestamp, initial_cash: float):
        self.client, self.pools, self.work = client, tuple(pools), Path(work_dir)
        self.history_start, self.initial_cash = history_start, initial_cash
        self.pairs = [p.name for p in self.pools]
        self._data: Dict[pd.Timestamp, _Data] = {}
        self._fees = {p.cost_pool: v1_backtest.pool_fee_bps(client, p.cost_pool) for p in self.pools}
        self.cost_params = v1_backtest.DexCostParams(pool_fee_bps=self._fees[self.pools[-1].cost_pool][0])

    def params(self, mode: str) -> Dict[str, Any]:
        """The ledger's parameter set for a mode, as ``v1_backtest`` records it (so the hash matches B05's)."""
        _, values = v1_backtest.parameters_class(EntryMode(mode), "{base}.parquet", self.initial_cash)
        return v1_backtest.ledger_params(values, self.cost_params, self.pools)

    def _load(self, end: pd.Timestamp) -> _Data:
        if end in self._data:
            return self._data[end]
        start = wf.PRICED_START - UNIVERSE_LEAD
        holdout.check_window(start, end, "data window")
        load_end = end - LOAD_MARGIN
        universe = v1_backtest.load_universe(self.client, self.pools, start, end, drop_end_candles=True)
        _before(universe.data_universe.candles.df["timestamp"], end, "4h candles")
        _before(universe.backtest_stop_loss_candles.df["timestamp"], end, "15m candles")
        signal_dir = self.work / f"signals-{end:%Y%m%d}"
        signal_dir.mkdir(parents=True, exist_ok=True)
        for base, frame in v1_backtest.load_signal_candles(self.pools, signal_dir, self.history_start,
                                                           load_end).items():
            _before(frame.index, end, f"{base} signal candles")
        costs, names = {}, {}
        for pair in universe.iterate_pairs():
            pool = next(p for p in self.pools if p.price_pool == pair.pool_address.lower())
            fee_bps, cost_pair_id = self._fees[pool.cost_pool]
            liquidity = v1_backtest.load_liquidity(self.client, cost_pair_id, load_end)
            _before(liquidity._stamps, end, "TVL samples")
            costs[pair.internal_id] = v1_backtest.DexCostModel(v1_backtest.DexCostParams(pool_fee_bps=fee_bps),
                                                               liquidity)
            names[pair.internal_id] = pool.name
        data = _Data(universe, signal_dir, costs, names, v1_backtest.m15_frames(universe))
        self._data[end] = data
        return data

    def run(self, mode: str, window: wf.Window):
        holdout.check_window(window.start, window.end, "backtest window")
        data = self._load(window.end)
        log, summary, _ = v1_backtest.run_one(self.client, data.universe, self.pools, data.signal_dir,
                                              self.work / "indicators", EntryMode(mode), window.start, window.end,
                                              self.initial_cash, data.costs, data.pool_names)
        return log, summary

    def baseline_inputs(self, window: wf.Window):
        """15m candles of the execution pool inside the window, and the cost model as of the window's end."""
        if len(self.pools) != 1:
            raise ValueError("the baselines take one pool")
        data = self._load(window.end)
        (pair_id, frame), = data.m15.items()
        frame = frame[(frame.index >= window.start) & (frame.index < window.end)]
        holdout.check_times(frame.index, "baseline candles")
        return baselines.PriceSeries.from_frame(frame), data.costs[pair_id]


def _before(times, end: pd.Timestamp, what: str) -> None:
    """Refuse loaded data at or after the end of the window it was loaded for: every load stays windowed."""
    index = pd.DatetimeIndex(pd.to_datetime(list(times)))
    if index.tz is not None:
        index = index.tz_convert("UTC").tz_localize(None)
    if len(index) and index.max() >= end:
        raise SystemExit(f"{what} reach {index.max().isoformat()}, at or after the window end {end.isoformat()}")


def _writer(name: Optional[str]) -> str:
    writer = name or subprocess.run(["git", "-C", str(wf.REPO), "rev-parse", "--abbrev-ref", "HEAD"],
                                    capture_output=True, text=True, check=True).stdout.strip()
    return "".join(c if c.isalnum() or c in "._-" else "-" for c in writer)


def headline(result: Dict[str, Any]) -> str:
    lines = [result["label"], f"run {result['run_id']}; config sha256 {result['config']['sha256']}"]
    for s in result["selection"]:
        lines.append(f"fold {s['fold']}: {s['mode']} ({s['why']})")
    for name, series in result["series"].items():
        p = series["pooled"]
        ci = p["bootstrap"]["1x"]
        lines.append(f"{name}: {p['stats']['trades']} trades, mean net R 1x {p['stats']['mean_net_r']['1x']}, "
                     f"95% interval {ci['low']} to {ci['high']}, baselines {p['baselines']['status']}")
    lines.append(f"parameter sets tried: {result['parameter_sets_tried']}")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", required=True, help="walk_forward_prereg.json or walk_forward_demo.json")
    ap.add_argument("--out-dir", required=True, help="private folder for candle files and the indicator cache")
    ap.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR), help="trade logs and the summary (in the repo)")
    ap.add_argument("--ledger-dir", default=str(v1_backtest.DEFAULT_LEDGER_DIR))
    ap.add_argument("--writer", default=None, help="ledger file name (default: the branch name)")
    ap.add_argument("--purpose", required=True, help="why this run (no paths, no secrets)")
    ap.add_argument("--rerun-reason", default=None, help="needed, and recorded, when the ledger holds a run of the "
                                                          "same configuration")
    ap.add_argument("--allow-dirty", action="store_true", help="demo only: run on uncommitted code (recorded)")
    args = ap.parse_args(argv)

    config_path = Path(args.config).resolve()
    config, sha = wf.load_config(config_path)
    wf.validate_config(config, config_path)  # before any data is requested
    git = v1_backtest.git_state()
    if git["dirty"] and not (args.allow_dirty and config["kind"] == "demo"):
        raise SystemExit(f"uncommitted changes in {git['paths']}: commit first (--allow-dirty is for the demo only)")
    writer = _writer(args.writer)
    ledger_dir = Path(args.ledger_dir)
    trial_ledger.verify(ledger_dir / f"{writer}.jsonl")
    if wf.previous_runs(ledger_dir, sha, config["kind"], config["name"]) and not args.rerun_reason:
        raise wf.RerunRefused("the ledger already holds a run of this configuration: pass --rerun-reason (recorded)")
    warnings.simplefilter("ignore", FutureWarning)
    warnings.simplefilter("ignore", DeprecationWarning)

    from tradingstrategy.client import Client

    api_key = os.environ.get("TRADING_STRATEGY_API_KEY")
    if not api_key:
        raise SystemExit("Set TRADING_STRATEGY_API_KEY in the environment.")
    cache_path = Path(os.environ["TS_CACHE_PATH"]) if os.environ.get("TS_CACHE_PATH") else None
    client = Client.create_live_client(api_key=api_key, cache_path=cache_path, settings_path=None)
    del api_key
    backtester = FrameworkBacktester(client, v1_backtest.DEFAULT_POOLS, Path(args.out_dir),
                                     pd.Timestamp(config["history_start"]), float(config["initial_cash"]))
    result = wf.run_walk_forward(config, config_path, sha, backtester, ledger_dir, writer, Path(args.log_dir),
                                 args.purpose, git, rerun_reason=args.rerun_reason)
    print(headline(result))
    print(f"summary: {wf.shown_path(Path(result['summary_path']))}")


if __name__ == "__main__":
    main(sys.argv[1:])
