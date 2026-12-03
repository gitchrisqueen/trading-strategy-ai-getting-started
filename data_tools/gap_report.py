"""Coverage and gap statistics for a candle series.

Used by ``notebooks/supply-demand/data-smoke.ipynb`` and covered by
``tests/test_gap_report.py``. It needs only pandas, so it runs without the
Trading Strategy framework or an API key.

A gap is a run of consecutive missing candles measured against a regular
grid that starts at the first timestamp and steps by the candle length.
"""

from dataclasses import asdict, dataclass
from typing import Iterable, List

import pandas as pd


@dataclass(frozen=True)
class Gap:
    """One run of missing candles."""

    first_missing: pd.Timestamp
    last_missing: pd.Timestamp
    missing_candles: int
    length: pd.Timedelta


@dataclass(frozen=True)
class CoverageSummary:
    """First and last timestamp, candle count and gap totals of one series."""

    first: pd.Timestamp
    last: pd.Timestamp
    candles: int
    expected_candles: int
    gap_count: int
    missing_candles: int
    gap_total_length: pd.Timedelta
    longest_gap: pd.Timedelta
    off_grid_candles: int

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def span_years(self) -> float:
        return (self.last - self.first).total_seconds() / (365.25 * 86400)


def _to_index(timestamps: Iterable) -> pd.DatetimeIndex:
    index = pd.DatetimeIndex(pd.to_datetime(list(timestamps) if not isinstance(timestamps, pd.Index) else timestamps))
    if index.tz is not None:
        index = index.tz_convert("UTC").tz_localize(None)
    return index.unique().sort_values()


def find_gaps(timestamps: Iterable, freq: str) -> List[Gap]:
    """List the runs of missing candles between the first and last timestamp.

    :param timestamps: candle open times, in any order, duplicates allowed
    :param freq: candle length as a pandas offset alias, for example ``"4h"`` or ``"15min"``
    """
    index = _to_index(timestamps)
    if len(index) < 2:
        return []
    step = pd.Timedelta(freq)
    grid = pd.date_range(index[0], index[-1], freq=step)
    missing = grid.difference(index)
    if len(missing) == 0:
        return []
    gaps: List[Gap] = []
    run_start = previous = missing[0]
    count = 1
    for ts in missing[1:]:
        if ts - previous == step:
            count += 1
        else:
            gaps.append(Gap(run_start, previous, count, count * step))
            run_start, count = ts, 1
        previous = ts
    gaps.append(Gap(run_start, previous, count, count * step))
    return gaps


def summarize_coverage(timestamps: Iterable, freq: str) -> CoverageSummary:
    """Summarise one candle series. Raises ValueError on an empty series."""
    index = _to_index(timestamps)
    if len(index) == 0:
        raise ValueError("empty series: no candles to summarise")
    step = pd.Timedelta(freq)
    grid = pd.date_range(index[0], index[-1], freq=step)
    gaps = find_gaps(index, freq)
    return CoverageSummary(
        first=index[0],
        last=index[-1],
        candles=len(index),
        expected_candles=len(grid),
        gap_count=len(gaps),
        missing_candles=sum(g.missing_candles for g in gaps),
        gap_total_length=sum((g.length for g in gaps), pd.Timedelta(0)),
        longest_gap=max((g.length for g in gaps), default=pd.Timedelta(0)),
        off_grid_candles=len(index.difference(grid)),
    )
