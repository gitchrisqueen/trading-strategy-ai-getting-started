"""Stop overshoot of variant V1 (task B05a): where each stop exit filled, and why past the stop

B05 (docs/v1-trades.md) found that most V1 stop exits realised worse than -1.05R. The framework
checks a stop at the open of each 15m candle of the execution pool, and fills at that open. This
module measures, for each exit at the initial stop:

- the 15m candle whose open triggered the stop, the fill, and the overshoot in R
  (stop minus fill, over the entry minus the stop);
- whether 15m candles were missing just before that candle (a gap in the series), and whether the
  candle before it already traded through the stop (its low at or below the stop) while opening
  above it, so the fill waited for the next open;
- a sensitivity, clearly not the backtest: the same trade filled at the first 1m open at or below
  the stop, on the same pool's 1m candles. The difference is the part of the overshoot that comes
  from checking only every 15 minutes; what is left at 1m is price moving through the stop between
  two swaps a minute apart, or a gap in the 1m series.

The stop rule is not changed. Pure functions run without the framework; ``main`` fetches the
candles through the framework's data client (needs TRADING_STRATEGY_API_KEY in the environment):

    TRADING_STRATEGY_API_KEY=<key> .venv/bin/python -m strategies.supply_demand_v1.stop_overshoot \\
        --trades docs/results/b05/<run>-limit-trades.csv --out docs/results/b05/<name>.csv
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

from .v1_rules import EXIT_STOP

M15 = pd.Timedelta(minutes=15)
M1 = pd.Timedelta(minutes=1)
PRICE_POOL = "0xc31e54c7a869b9fcbecc14363cf510d1c41fa443"  # the execution proxy (v1_backtest.DEFAULT_POOLS)


def stop_exits(log: pd.DataFrame) -> pd.DataFrame:
    """Rows of a trade log that exited at the initial stop (``stop``; not breakeven or trail)."""
    return log[log["exit_reason"] == EXIT_STOP]


def first_open_at_or_below(candles: pd.DataFrame, since: pd.Timestamp, stop: float) -> Optional[pd.Timestamp]:
    """Open time of the first candle that opened at or after ``since`` with its open at or below ``stop``."""
    rows = candles.loc[(candles.index >= pd.Timestamp(since)) & (candles["open"] <= stop)]
    return rows.index[0] if len(rows) else None


def fine_fill(m1: pd.DataFrame, entry_time: pd.Timestamp, trigger: pd.Timestamp,
              stop: float) -> Optional[Tuple[pd.Timestamp, float]]:
    """Sensitivity: (time, open) of the first 1m candle from entry to the 15m trigger open (inclusive)
    whose open is at or below the stop, or None when there is none in the 1m series."""
    rows = m1.loc[(m1.index >= pd.Timestamp(entry_time)) & (m1.index <= pd.Timestamp(trigger))]
    rows = rows[rows["open"] <= stop]
    if rows.empty:
        return None
    return rows.index[0], float(rows["open"].iloc[0])


def analyse_stop(trade: Dict, m15: pd.DataFrame, m1: Optional[pd.DataFrame] = None) -> Dict:
    """One stop exit: the trigger candle, the gap before it, the overshoot, and the 1m sensitivity."""
    entry, stop = float(trade["entry_price"]), float(trade["initial_stop"])
    risk = entry - stop
    entry_time, exit_time = pd.Timestamp(trade["entry_time"]), pd.Timestamp(trade["exit_time"])
    trigger = first_open_at_or_below(m15, entry_time, stop)
    out = {"position_id": trade.get("position_id"), "entry_mode": trade.get("entry_mode"),
           "entry_time": entry_time.isoformat(), "exit_time": exit_time.isoformat(), "entry_price": entry,
           "initial_stop": stop, "exit_price": float(trade["exit_price"]), "gross_r": float(trade["gross_r"]),
           "trigger_time": trigger.isoformat() if trigger is not None else None,
           "trigger_matches_log": trigger == exit_time}
    if trigger is None:
        return out
    fill = float(m15.loc[trigger, "open"])
    before = m15.loc[m15.index < trigger]
    previous = before.iloc[-1] if len(before) else None
    missing = int((trigger - before.index[-1]) / M15) - 1 if len(before) else None
    out.update({
        "trigger_open": fill,
        "overshoot_r": (stop - fill) / risk,
        "missing_15m_before": missing,
        "previous_time": before.index[-1].isoformat() if previous is not None else None,
        "previous_open": float(previous["open"]) if previous is not None else None,
        "previous_low": float(previous["low"]) if previous is not None else None,
        "previous_close": float(previous["close"]) if previous is not None else None,
        "crossed_inside_previous": bool(previous is not None and previous["low"] <= stop < previous["open"]),
        "jump_r": (float(previous["close"]) - fill) / risk if previous is not None else None,
    })
    if m1 is not None:
        fine = fine_fill(m1, entry_time, trigger, stop)
        out["fill_1m_time"] = fine[0].isoformat() if fine else None
        out["fill_1m"] = fine[1] if fine else None
        out["overshoot_1m_r"] = (stop - fine[1]) / risk if fine else None
        if fine:
            before_1m = m1.loc[m1.index < fine[0]]
            out["missing_1m_before"] = int((fine[0] - before_1m.index[-1]) / M1) - 1 if len(before_1m) else None
    return out


def summarise(rows: Sequence[Dict], threshold_r: float = 0.05) -> Dict:
    """Distribution and split of the overshoot over stop exits.

    ``sampling_share`` is the share of the 15m overshoot that the 1m sensitivity removes, over the
    trades that have a 1m fill: (15m overshoot - 1m overshoot) / 15m overshoot.
    """
    rows = [r for r in rows if r.get("overshoot_r") is not None]
    over = pd.Series([r["overshoot_r"] for r in rows], dtype=float)
    with_1m = [r for r in rows if r.get("overshoot_1m_r") is not None]
    o15 = sum(r["overshoot_r"] for r in with_1m)
    o1 = sum(r["overshoot_1m_r"] for r in with_1m)
    after_gap = [r for r in rows if (r.get("missing_15m_before") or 0) > 0]
    return {
        "stops": len(rows),
        "past_threshold": int((over > threshold_r).sum()),
        "threshold_r": threshold_r,
        "overshoot_r_total": float(over.sum()),
        "overshoot_r_mean": float(over.mean()) if len(over) else None,
        "quantiles_r": ({"min": float(over.min()), "p25": float(over.quantile(0.25)), "median": float(over.median()),
                         "p75": float(over.quantile(0.75)), "max": float(over.max())} if len(over) else None),
        "with_missing_15m_before": len(after_gap),
        "overshoot_r_after_missing_15m": float(sum(r["overshoot_r"] for r in after_gap)),
        "crossed_inside_previous": sum(1 for r in rows if r.get("crossed_inside_previous")),
        "with_1m": len(with_1m),
        "overshoot_r_15m_on_1m_trades": float(o15),
        "overshoot_r_1m": float(o1),
        "sampling_share": (o15 - o1) / o15 if o15 > 0 else None,
    }


# ---------------------------------------------------------------------------
# Run command (needs the framework's data client)
# ---------------------------------------------------------------------------

def _fetch(client, pair_id: int, bucket, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    df = client.fetch_candles_by_pair_ids({pair_id}, bucket, start_time=start.to_pydatetime(),
                                          end_time=end.to_pydatetime())
    frame = df.set_index("timestamp")[["open", "high", "low", "close"]].sort_index()
    frame.index = pd.DatetimeIndex(frame.index)
    return frame[~frame.index.duplicated()]


def main(argv: Optional[Sequence[str]] = None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--trades", required=True, nargs="+", help="trade-log CSV files")
    ap.add_argument("--out", required=True, help="CSV of one row per stop exit; the summary goes next to it (.json)")
    args = ap.parse_args(argv)

    import warnings

    warnings.simplefilter("ignore")
    from tradingstrategy.client import Client
    from tradingstrategy.timebucket import TimeBucket

    api_key = os.environ.get("TRADING_STRATEGY_API_KEY")
    if not api_key:
        raise SystemExit("Set TRADING_STRATEGY_API_KEY in the environment.")
    cache = Path(os.environ["TS_CACHE_PATH"]) if os.environ.get("TS_CACHE_PATH") else None
    client = Client.create_live_client(api_key=api_key, cache_path=cache, settings_path=None)
    del api_key
    pairs = client.fetch_pair_universe().to_pandas()
    pair_id = int(pairs[pairs.address.str.lower() == PRICE_POOL].iloc[0]["pair_id"])

    rows: List[Dict] = []
    summaries = {}
    for path in args.trades:
        log = pd.read_csv(path)
        mode_rows = []
        for _, t in stop_exits(log).iterrows():
            start, end = pd.Timestamp(t["entry_time"]), pd.Timestamp(t["exit_time"]) + M15
            m15 = _fetch(client, pair_id, TimeBucket.m15, start - pd.Timedelta(days=1), end)
            m1 = _fetch(client, pair_id, TimeBucket.m1, start, end)
            row = analyse_stop(t.to_dict(), m15, m1)
            row["trade_log"] = Path(path).name
            mode_rows.append(row)
        summaries[Path(path).name] = summarise(mode_rows)
        rows += mode_rows
    out = Path(args.out)
    pd.DataFrame(rows).to_csv(out, index=False)
    out.with_suffix(".json").write_text(json.dumps(summaries, indent=2) + "\n")
    print(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
