"""Append-only trial ledger for the V1 backtests (task B05, minimal; task B07 extends it)

Every backtest run is one trial, and every trial is one JSON line, whatever its result. The design
follows the sister repo's ledger (https://github.com/gitchrisqueen/trading-app/blob/master/docs/eval-trials.md)
in a reduced form:

- One file per writer (``<writer>.jsonl``); each line is one JSON object with sorted keys.
- Each line carries ``prev``, the sha256 of the previous line's bytes (64 zeros for the first),
  and ``seq``, its line number from 1. ``verify`` re-reads the chain and fails on any edited,
  removed or reordered line.
- ``params`` and ``param_hash``: the full parameter set and a hash of it that ignores the window,
  so one parameter set run on two windows keeps one hash.
- No local paths: a record holding an absolute path (``/home/...``, ``/Users/...``, ``/tmp/...``,
  ``C:\\...``, ``~/...``) is refused before it is written. The repo is public.

Not in this minimal form (left for B07): a ``started`` record written before the run (here the one
line is written when the run ends, in a ``finally`` block, so a failed run is recorded but a killed
process leaves no line), repeat detection, and amend records. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List

ZERO_HASH = "0" * 64
RECORD_VERSION = 1
_LOCAL_PATH = re.compile(r"(?:^|[\s\"'(\[=,:;|>&*!#])(?:/(?:home|Users|root|tmp|opt|var|private|mnt)/|~/|[A-Za-z]:\\)")


class LedgerError(ValueError):
    pass


def canonical(value: Any) -> str:
    """Compact JSON with sorted keys: the form that is hashed and written."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def param_hash(params: Dict[str, Any]) -> str:
    """sha256 of the canonical JSON of a parameter set (the window is not part of it)."""
    return sha256_text(canonical(params))


def find_local_paths(value: Any, where: str = "record") -> List[str]:
    """Fields (dotted names) whose text, or key, holds an absolute local path."""
    found = []
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and _LOCAL_PATH.search(k):
                found.append(f"{where}.<key>")
            found += find_local_paths(v, f"{where}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            found += find_local_paths(v, f"{where}[{i}]")
    elif isinstance(value, str) and _LOCAL_PATH.search(value):
        found.append(where)
    return found


def redact(text: str) -> str:
    """Free text a run produced (an error message) with each local path replaced by ``<local-path>``."""
    return re.sub(r"(?:/(?:home|Users|root|tmp|opt|var|private|mnt)/|~/|[A-Za-z]:\\)\S*", "<local-path>", text)


def read_lines(path: Path) -> List[str]:
    path = Path(path)
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").split("\n") if line]


def verify(path: Path) -> List[Dict[str, Any]]:
    """Read and check the chain; return the records. Raises LedgerError on a broken chain."""
    records = []
    prev = ZERO_HASH
    for n, line in enumerate(read_lines(path), start=1):
        try:
            record = json.loads(line)
        except json.JSONDecodeError as e:
            raise LedgerError(f"line {n} is not JSON: {e}") from None
        if record.get("prev") != prev:
            raise LedgerError(f"line {n}: prev does not match the hash of line {n - 1}")
        if record.get("seq") != n:
            raise LedgerError(f"line {n}: seq is {record.get('seq')}")
        if line != canonical(record):
            raise LedgerError(f"line {n} is not in canonical form (edited by hand?)")
        prev = sha256_text(line)
        records.append(record)
    return records


def append(path: Path, record: Dict[str, Any]) -> Dict[str, Any]:
    """Append one record after verifying the file; returns the record as written."""
    path = Path(path)
    existing = verify(path)
    lines = read_lines(path)
    record = dict(record)
    for reserved in ("prev", "seq", "v"):
        if reserved in record:
            raise LedgerError(f"{reserved!r} is set by the ledger")
    record["v"] = RECORD_VERSION
    record["seq"] = len(existing) + 1
    record["prev"] = sha256_text(lines[-1]) if lines else ZERO_HASH
    bad = find_local_paths(record)
    if bad:
        raise LedgerError(f"refusing a record with a local path in {', '.join(bad)}")
    line = canonical(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    return record
