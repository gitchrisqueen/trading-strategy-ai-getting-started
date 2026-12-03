"""The append-only trial ledger (task B05) and the committed ledger files."""

import json
from pathlib import Path

import pytest

from strategies.supply_demand_v1 import trial_ledger as ledger

COMMITTED = Path(__file__).resolve().parents[1] / "strategies" / "supply_demand_v1" / "trials"


def test_append_chains_each_line_to_the_previous(tmp_path):
    path = tmp_path / "w.jsonl"
    a = ledger.append(path, {"time": "2026-12-03T00:00:00Z", "status": "finished", "summary": {"trades": 3}})
    b = ledger.append(path, {"time": "2026-12-03T01:00:00Z", "status": "failed"})
    assert a["seq"] == 1 and a["prev"] == ledger.ZERO_HASH and a["v"] == 1
    lines = path.read_text().splitlines()
    assert b["seq"] == 2 and b["prev"] == ledger.sha256_text(lines[0])
    assert [r["status"] for r in ledger.verify(path)] == ["finished", "failed"]


@pytest.mark.parametrize("damage", ["edit", "delete", "swap"])
def test_verify_fails_on_any_change(tmp_path, damage):
    path = tmp_path / "w.jsonl"
    for i in range(3):
        ledger.append(path, {"time": f"t{i}", "status": "finished"})
    lines = path.read_text().splitlines()
    if damage == "edit":
        lines[1] = lines[1].replace("finished", "failed")
    elif damage == "delete":
        del lines[1]
    else:
        lines[0], lines[1] = lines[1], lines[0]
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ledger.LedgerError):
        ledger.verify(path)


def test_verify_fails_on_a_reformatted_line(tmp_path):
    path = tmp_path / "w.jsonl"
    ledger.append(path, {"time": "t", "status": "finished"})
    record = json.loads(path.read_text())
    path.write_text(json.dumps(record, indent=1).replace("\n", " ") + "\n")
    with pytest.raises(ledger.LedgerError, match="canonical"):
        ledger.verify(path)


@pytest.mark.parametrize("text", ["/home/someone/data.parquet", "out to /tmp/x", "C:\\Users\\a", "~/cache",
                                  "/Users/a/b", "/opt/data"])
def test_records_with_a_local_path_are_refused(tmp_path, text):
    path = tmp_path / "w.jsonl"
    with pytest.raises(ledger.LedgerError, match="local path"):
        ledger.append(path, {"time": "t", "purpose": text})
    with pytest.raises(ledger.LedgerError, match="local path"):
        ledger.append(path, {"time": "t", "nested": {text: 1}})
    assert not path.exists()


def test_relative_paths_and_urls_are_allowed(tmp_path):
    path = tmp_path / "w.jsonl"
    ledger.append(path, {"log": "docs/results/b05/run.csv", "url": "https://github.com/a/b/blob/master/x.md"})
    assert len(ledger.verify(path)) == 1


def test_error_text_is_redacted_before_it_is_recorded(tmp_path):
    text = ledger.redact("No such file: '/home/someone/x.parquet' or C:\\Users\\a\\b nor ~/c, see docs/x.md")
    assert text == "No such file: '<local-path> or <local-path> nor <local-path> see docs/x.md"
    ledger.append(tmp_path / "w.jsonl", {"error": text})


def test_reserved_fields_are_set_by_the_ledger(tmp_path):
    with pytest.raises(ledger.LedgerError):
        ledger.append(tmp_path / "w.jsonl", {"seq": 5})


def test_param_hash_ignores_key_order():
    assert ledger.param_hash({"a": 1, "b": 2}) == ledger.param_hash({"b": 2, "a": 1})
    assert ledger.param_hash({"a": 1}) != ledger.param_hash({"a": 2})


def test_committed_ledgers_verify_and_hold_no_local_path():
    for path in sorted(COMMITTED.glob("*.jsonl")):
        for record in ledger.verify(path):
            assert ledger.find_local_paths(record) == [], path.name
