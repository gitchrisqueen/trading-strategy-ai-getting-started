"""Run the V1 baselines on a committed trade log and record the run in the trial ledger (task B06)

Two steps, so the second needs neither the framework nor a key:

    # 1. fetch: framework environment and an API key in the environment (never in a file). Writes the 15m candles
    #    of the execution pool for the window and the cost pool's daily TVL to --data-dir.
    DATA="$(mktemp -d)"
    TRADING_STRATEGY_API_KEY=<key> BASE_BINANCE_API_URL=https://data-api.binance.vision \\
        .venv/bin/python -m strategies.supply_demand_v1.run_baselines fetch --data-dir "$DATA"

    # 2. run: pure Python. Reads those files and one trade log per entry mode, writes one JSON file per mode and
    #    appends one ledger line per mode.
    .venv/bin/python -m strategies.supply_demand_v1.run_baselines run --data-dir "$DATA" \\
        --trade-log limit=<trade log csv> --trade-log confirmation=<trade log csv> --purpose "<why this run>"

Window guard: by default nothing after 2024-06-10 is requested or read, whatever the trade log says; --end may
move it, but never into the final 12 months. The fetch asks the
API for the window only and cuts the result to it; ``run`` refuses a candle file that holds a candle outside it.
See docs/v1-baselines.md.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

import pandas as pd

from . import baselines, trial_ledger
from .dex_cost_model import DexCostModel, DexCostParams, LiquiditySeries
from .v1_backtest import DEFAULT_POOLS, REPO, TVL_FLOOR_USD, check_window, git_state

DEFAULT_START = "2023-06-11"
DEFAULT_END = "2024-06-10"
TVL_START = "2023-05-01"  # a TVL sample from before the window is read only as the one current at a time inside it
DEFAULT_OUT_DIR = REPO / "docs" / "results" / "b06"
DEFAULT_LEDGER_DIR = Path(__file__).resolve().parent / "trials"
FAMILY = "v1-baselines"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fetch(args) -> None:
    """Download the window's 15m candles and the cost pool's TVL. Needs the framework environment."""
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    check_window(start, end)
    api_key = os.environ.get("TRADING_STRATEGY_API_KEY")
    if not api_key:
        raise SystemExit("Set TRADING_STRATEGY_API_KEY in the environment.")
    from tradingstrategy.client import Client
    from tradingstrategy.timebucket import TimeBucket
    from tradingstrategy.transport.cache import OHLCVCandleType

    from .v1_backtest import pair_rows, pool_fee_bps

    cache_path = Path(os.environ["TS_CACHE_PATH"]) if os.environ.get("TS_CACHE_PATH") else None
    client = Client.create_live_client(api_key=api_key, cache_path=cache_path, settings_path=None)
    del api_key
    out = Path(args.data_dir)
    out.mkdir(parents=True, exist_ok=True)
    pool = DEFAULT_POOLS[0]
    pair_id = int(pair_rows(client, [pool]).iloc[0]["pair_id"])
    fee_bps, cost_pair_id = pool_fee_bps(client, pool.cost_pool)
    candles = client.fetch_candles_by_pair_ids([pair_id], TimeBucket.m15, start_time=start.to_pydatetime(),
                                               end_time=end.to_pydatetime())
    frame = candles.reset_index(drop=True)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"])
    frame = frame[(frame["timestamp"] >= start) & (frame["timestamp"] < end)]
    frame = frame.sort_values("timestamp").drop_duplicates("timestamp")[["timestamp", "open", "high", "low", "close"]]
    frame.to_csv(out / "m15.csv", index=False)
    tvl = client.fetch_tvl_by_pair_ids([cost_pair_id], TimeBucket.d1, pd.Timestamp(TVL_START).to_pydatetime(),
                                       end.to_pydatetime(), query_type=OHLCVCandleType.tvl_v1)
    tvl = tvl.reset_index(drop=True)
    tvl["timestamp"] = pd.to_datetime(tvl["timestamp"])
    tvl = tvl[(tvl["close"] >= TVL_FLOOR_USD) & (tvl["timestamp"] < end)].sort_values("timestamp")
    tvl[["timestamp", "close"]].to_csv(out / "tvl.csv", index=False)
    (out / "cost.json").write_text(json.dumps({"pool_fee_bps": fee_bps, "pool": pool.name, "start": start.isoformat(),
                                               "end": end.isoformat()}, indent=2) + "\n")
    print(f"15m candles: {len(frame)} from {frame['timestamp'].min()} to {frame['timestamp'].max()}; "
          f"TVL samples: {len(tvl)}; pool fee {fee_bps} bps")
    print(f"data dir: {out.resolve()}")


def load_inputs(data_dir: Path, start: pd.Timestamp, end: pd.Timestamp):
    """The price series and the cost model from the files ``fetch`` wrote. Refuses a candle outside the window."""
    data_dir = Path(data_dir)
    meta = json.loads((data_dir / "cost.json").read_text())
    frame = pd.read_csv(data_dir / "m15.csv", parse_dates=["timestamp"]).set_index("timestamp").sort_index()
    if frame.index.min() < start or frame.index.max() >= end:
        raise SystemExit(f"the candle file holds candles outside {start.date()} to {end.date()}: refusing it")
    series = baselines.PriceSeries.from_frame(frame)
    tvl = pd.read_csv(data_dir / "tvl.csv", parse_dates=["timestamp"])
    if tvl["timestamp"].max() >= end:
        raise SystemExit("the TVL file holds a sample on or after the window end: refusing it")
    liquidity = LiquiditySeries([t.to_pydatetime() for t in tvl["timestamp"]], [float(v) for v in tvl["close"]])
    cost_params = DexCostParams(pool_fee_bps=float(meta["pool_fee_bps"]))
    return series, DexCostModel(cost_params, liquidity), cost_params, meta


def headline(result: Dict[str, Any]) -> Dict[str, Any]:
    r = result["random_entry"]["mean_net_r"]["1x"]
    bh = result["buy_and_hold"]["usd"]["1x"]
    rep = result["replay"]
    return {"trades": result["strategy"]["trades"], "strategy_mean_net_r_1x": r["strategy"],
            "random_p05": r["p05"], "random_p50": r["p50"], "random_p95": r["p95"],
            "strategy_percentile_1x": r["strategy_percentile"], "p_value_1x": r["p_value"],
            "passes_p95": result["random_entry"]["passes_p95"], "buy_and_hold_usd_return_1x": bh["total_return"],
            "buy_and_hold_usd_max_drawdown_1x": bh["max_drawdown"], "replay_reproduced": rep["reproduced"],
            "replay_total": rep["total"]}


def run(args) -> None:
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    check_window(start, end)
    git = git_state()
    if git["dirty"] and not args.allow_dirty:
        raise SystemExit(f"uncommitted changes in {git['paths']}: commit first, or pass --allow-dirty (recorded)")
    logs: Dict[str, Path] = {}
    for item in args.trade_log:
        mode, _, path = item.partition("=")
        if mode not in ("limit", "confirmation") or not path:
            raise SystemExit(f"--trade-log wants limit=<csv> or confirmation=<csv>, got {item!r}")
        logs[mode] = Path(path)
    writer = args.writer or subprocess.run(["git", "-C", str(REPO), "rev-parse", "--abbrev-ref", "HEAD"],
                                           capture_output=True, text=True, check=True).stdout.strip()
    writer = "".join(c if c.isalnum() or c in "._-" else "-" for c in writer)
    ledger_path = Path(args.ledger_dir) / f"{writer}.jsonl"
    trial_ledger.verify(ledger_path)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    series, model, cost_params, meta = load_inputs(Path(args.data_dir), start, end)
    data = {"m15_sha256": sha256_file(Path(args.data_dir) / "m15.csv"),
            "tvl_sha256": sha256_file(Path(args.data_dir) / "tvl.csv"), "candles": len(series)}
    stamp = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for mode, path in logs.items():
        rows = pd.read_csv(path).to_dict("records")
        if rows and min(pd.Timestamp(r["entry_time"]) for r in rows) < start:
            raise SystemExit(f"{path.name}: a trade enters before {start.date()}")
        params = {"seeds": args.seeds, "base_seed": args.base_seed, "starting_equity": baselines.START_EQUITY,
                  "costs": dataclasses.asdict(cost_params), "multipliers": list(baselines.MULTIPLIERS),
                  "breakeven_at_r": baselines.V1_DEFAULTS.breakeven_at_r, "risk_pct": baselines.V1_DEFAULTS.risk_pct,
                  "max_notional_equity": baselines.V1_DEFAULTS.max_notional_equity,
                  "trail_mode": baselines.V1_DEFAULTS.trail_mode, "periods_per_year": baselines.PERIODS_PER_YEAR,
                  "max_draws": baselines.MAX_DRAWS, "pool": meta["pool"]}
        record = {"time": stamp, "family": FAMILY, "purpose": args.purpose, "git": git, "writer": writer,
                  "entry_mode": mode, "window": {"start": start.isoformat(), "end": end.isoformat()},
                  "pairs": [meta["pool"]], "params": params, "param_hash": trial_ledger.param_hash(params),
                  "data": data, "status": "failed", "stage": "compare"}
        try:
            result = baselines.compare(rows, series, model, seeds=args.seeds, base_seed=args.base_seed)
            result["trade_log_rows"] = len(rows)
            stem = f"{writer}-{stamp.replace(':', '').replace('-', '')}-{mode}"
            out_path = out_dir / f"{stem}-baselines.json"
            out_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
            record.update(status="finished", stage="done", summary=headline(result),
                          trade_log={"path": _shown(path), "sha256": sha256_file(path)},
                          baselines={"path": _shown(out_path), "sha256": sha256_file(out_path)})
            print(f"\n== {mode}: {json.dumps(headline(result), indent=2)}")
            for w in result["warnings"]:
                print("warning:", w)
        except BaseException as e:
            record["error"] = {"name": type(e).__name__, "message": trial_ledger.redact(str(e))[:500]}
            raise
        finally:
            written = trial_ledger.append(ledger_path, json.loads(json.dumps(record, default=str)))
            print(f"ledger line {written['seq']} ({record['status']}) in {ledger_path.name}")


def _shown(path: Path) -> str:
    """A path as the record shows it: relative to the repository, or the bare file name."""
    path = Path(path).resolve()
    return str(path.relative_to(REPO)) if path.is_relative_to(REPO) else path.name


def main(argv: Optional[Sequence[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    f = sub.add_parser("fetch", help="download the window's candles and TVL (framework and API key)")
    f.add_argument("--data-dir", required=True)
    f.add_argument("--start", default=DEFAULT_START)
    f.add_argument("--end", default=DEFAULT_END)
    f.set_defaults(func=fetch)
    r = sub.add_parser("run", help="run the baselines on trade logs (pure Python)")
    r.add_argument("--data-dir", required=True)
    r.add_argument("--trade-log", action="append", required=True, help="limit=<csv> or confirmation=<csv>")
    r.add_argument("--start", default=DEFAULT_START)
    r.add_argument("--end", default=DEFAULT_END)
    r.add_argument("--seeds", type=int, default=baselines.N_SEEDS)
    r.add_argument("--base-seed", type=int, default=baselines.BASE_SEED)
    r.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    r.add_argument("--ledger-dir", default=str(DEFAULT_LEDGER_DIR))
    r.add_argument("--writer", default=None, help="ledger file name (default: the branch name)")
    r.add_argument("--purpose", required=True, help="why this run (no paths, no secrets)")
    r.add_argument("--allow-dirty", action="store_true", help="run on uncommitted code (recorded)")
    r.set_defaults(func=run)
    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main(sys.argv[1:])
