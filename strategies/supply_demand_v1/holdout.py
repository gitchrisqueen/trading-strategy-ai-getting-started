"""The final holdout lock for variant V1 (task B07)

The plan (docs/plans/supply-demand-dex-backtest-plan.md, section 5) keeps the last 12 months as a final
holdout that no run reads before the go/no-go report. Issue #50 fixed its start: 2025-12-03, 00:00 UTC.
This module is the one place that date lives. It has no override: no flag, environment variable or
argument moves it.

Windows are half-open, ``[start, end)``: a window whose ``end`` is 2025-12-03 00:00 stops before the
holdout and is allowed; one whose ``end`` is later, or whose ``start`` is on or after it, is refused.
The backtest (``v1_backtest``), the baselines (``run_baselines``) and the walk-forward runner
(``walk_forward``) call ``check_window`` before they load anything, and ``check_times`` on what they
loaded.

Standard library and pandas only: it imports without the Trading Strategy framework.
"""

from __future__ import annotations

from typing import Iterable

import pandas as pd

HOLDOUT_START = pd.Timestamp("2025-12-03")  # UTC, naive; fixed in issue #50, never moved by a run


class HoldoutError(SystemExit):
    """A window or a loaded series touches the final holdout. A ``SystemExit``, so a run stops."""


def _naive(t) -> pd.Timestamp:
    t = pd.Timestamp(t)
    return t.tz_convert("UTC").tz_localize(None) if t.tzinfo is not None else t


def check_window(start, end, what: str = "window") -> None:
    """Refuse a half-open window ``[start, end)`` that touches the final holdout."""
    start, end = _naive(start), _naive(end)
    if start >= HOLDOUT_START or end > HOLDOUT_START:
        raise HoldoutError(f"{what} {start.isoformat()} to {end.isoformat()} touches the final holdout, which starts "
                           f"{HOLDOUT_START.date()}: refused (there is no override)")


def check_times(times: Iterable, what: str = "data") -> None:
    """Refuse loaded data that holds any timestamp on or after the holdout start."""
    index = pd.DatetimeIndex(pd.to_datetime(list(times)))
    if len(index) == 0:
        return
    if index.tz is not None:
        index = index.tz_convert("UTC").tz_localize(None)
    latest = index.max()
    if latest >= HOLDOUT_START:
        raise HoldoutError(f"{what} holds a timestamp ({latest.isoformat()}) on or after the final holdout start "
                           f"{HOLDOUT_START.date()}: refused (there is no override)")
