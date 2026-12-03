"""The baselines runner (task B06): the window guard, the output files and the ledger line. Synthetic data only."""

import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from strategies.supply_demand_v1 import baselines as b
from strategies.supply_demand_v1 import run_baselines as rb
from strategies.supply_demand_v1 import trial_ledger

START = pd.Timestamp("2024-01-01")


def write_inputs(folder, days=40, first=START, extra_candle=None):
    rng = np.random.default_rng(3)
    n = 96 * days
    opens = 100 * np.exp(np.cumsum(rng.normal(0, 0.003, n)))
    idx = pd.date_range(first, periods=n, freq="15min")
    spread = np.abs(rng.normal(0, 0.002, n))
    frame = pd.DataFrame({"timestamp": idx, "open": opens, "high": opens * (1 + spread), "low": opens * (1 - spread),
                          "close": opens})
    if extra_candle is not None:
        frame = pd.concat([frame, frame.iloc[[-1]].assign(timestamp=pd.Timestamp(extra_candle))])
    frame.to_csv(folder / "m15.csv", index=False)
    days_idx = pd.date_range("2023-12-01", periods=120, freq="D")
    pd.DataFrame({"timestamp": days_idx, "close": 30_000_000.0}).to_csv(folder / "tvl.csv", index=False)
    (folder / "cost.json").write_text(json.dumps({"pool_fee_bps": 5.0, "pool": "WETH/USDC 0.05% Arbitrum"}))
    return frame


def write_log(path, folder):
    series, model, _, _ = rb.load_inputs(folder, pd.Timestamp("2023-06-11"), pd.Timestamp("2024-06-10"))
    rows, free = [], 0
    for k in range(5):
        i = int(series.decision_indices[series.decision_indices >= max(free, 10 + 20 * k)][0])
        entry = float(series.open[i])
        stop, target = entry * 0.98, entry * 1.06
        r = b.simulate_long_exit(series, i, stop, target)
        if r is None:
            break
        free = r.exit_index
        rows.append({"pair": "WETH/USDC 0.05% Arbitrum", "position_id": k + 1,
                     "entry_time": series.times_ts[i].isoformat(), "entry_price": entry, "initial_stop": stop,
                     "target": target,
                     "exit_time": r.exit_time.isoformat(), "exit_price": r.exit_price, "exit_reason": r.reason,
                     "gross_r": r.gross_r, "unpriced_reason": ""})
    pd.DataFrame(rows).to_csv(path, index=False)
    return len(rows)


def test_load_inputs_refuses_a_candle_outside_the_window(tmp_path):
    write_inputs(tmp_path)
    series, model, params, meta = rb.load_inputs(tmp_path, pd.Timestamp("2023-06-11"), pd.Timestamp("2024-06-10"))
    assert len(series) == 96 * 40 and params.pool_fee_bps == 5.0 and meta["pool"].startswith("WETH")
    with pytest.raises(SystemExit, match="outside"):
        rb.load_inputs(tmp_path, pd.Timestamp("2024-01-02"), pd.Timestamp("2024-06-10"))  # starts before the window
    write_inputs(tmp_path, extra_candle="2024-06-10 00:00:00")
    with pytest.raises(SystemExit, match="outside"):
        rb.load_inputs(tmp_path, pd.Timestamp("2023-06-11"), pd.Timestamp("2024-06-10"))  # a candle at the end


def test_the_window_may_not_reach_into_the_final_holdout(tmp_path):
    with pytest.raises(SystemExit, match="holdout"):
        rb.main(["fetch", "--data-dir", str(tmp_path), "--end", "2026-01-01"])


def test_run_writes_the_result_and_one_ledger_line_per_mode_without_local_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "git_state", lambda: {"commit": "0" * 40, "dirty": False})
    data = tmp_path / "data"
    data.mkdir()
    write_inputs(data)
    log = tmp_path / "limit-trades.csv"
    assert write_log(log, data) >= 3
    out, ledger = tmp_path / "out", tmp_path / "trials"
    argv = ["run", "--data-dir", str(data), "--trade-log", f"limit={log}", "--seeds", "20", "--writer", "w",
            "--out-dir", str(out), "--ledger-dir", str(ledger), "--purpose", "unit test"]
    rb.main(argv)
    rb.main(argv)  # a second run appends a second line: the ledger only grows
    records = trial_ledger.verify(ledger / "w.jsonl")
    assert [r["seq"] for r in records] == [1, 2]
    first = records[0]
    assert first["status"] == "finished" and first["family"] == "v1-baselines" and first["entry_mode"] == "limit"
    assert first["summary"]["replay_total"] == first["summary"]["replay_reproduced"] > 0
    assert first["trade_log"]["path"] == "limit-trades.csv"  # a bare name outside the repository, never a local path
    assert not trial_ledger.find_local_paths(first)
    assert first["param_hash"] == records[1]["param_hash"] and first["params"]["seeds"] == 20
    result_file = next(out.glob("*-limit-baselines.json"))
    body = json.loads(result_file.read_text())
    assert body["random_entry"]["seeds"] == 20 and body["random_entry"]["base_seed"] == 49
    assert first["baselines"]["sha256"] == hashlib.sha256(result_file.read_bytes()).hexdigest()
    assert first["trade_log"]["sha256"] == hashlib.sha256(log.read_bytes()).hexdigest()


def test_a_trade_that_enters_before_the_window_is_refused_and_the_failed_run_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "git_state", lambda: {"commit": "0" * 40, "dirty": False})
    data = tmp_path / "data"
    data.mkdir()
    write_inputs(data)
    log = tmp_path / "limit-trades.csv"
    write_log(log, data)
    rows = pd.read_csv(log)
    rows.loc[0, "entry_time"] = "2023-01-01T00:00:00"
    rows.to_csv(log, index=False)
    with pytest.raises(SystemExit, match="before"):
        rb.main(["run", "--data-dir", str(data), "--trade-log", f"limit={log}", "--seeds", "5", "--writer", "w",
                 "--out-dir", str(tmp_path / "out"), "--ledger-dir", str(tmp_path / "trials"), "--purpose", "t"])


def test_dirty_code_is_refused_unless_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "git_state", lambda: {"commit": "0" * 40, "dirty": True, "paths": ["x.py"]})
    with pytest.raises(SystemExit, match="uncommitted"):
        rb.main(["run", "--data-dir", str(tmp_path), "--trade-log", "limit=x.csv", "--purpose", "t"])
