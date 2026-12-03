"""Unit tests for data_tools.gap_report. Needs only pandas: no API key, no framework."""

import pandas as pd
import pytest

from data_tools.gap_report import find_gaps, summarize_coverage


def grid(start, periods, freq):
    return list(pd.date_range(start, periods=periods, freq=freq))


def test_complete_series_has_no_gaps():
    ts = grid("2024-01-01", 10, "4h")
    assert find_gaps(ts, "4h") == []
    s = summarize_coverage(ts, "4h")
    assert (s.candles, s.expected_candles, s.gap_count, s.missing_candles) == (10, 10, 0, 0)
    assert s.gap_total_length == pd.Timedelta(0)
    assert s.longest_gap == pd.Timedelta(0)
    assert s.first == pd.Timestamp("2024-01-01")
    assert s.last == pd.Timestamp("2024-01-02 12:00")


def test_one_gap_of_two_candles():
    ts = grid("2024-01-01", 10, "4h")
    del ts[3:5]
    gaps = find_gaps(ts, "4h")
    assert len(gaps) == 1
    assert gaps[0].first_missing == pd.Timestamp("2024-01-01 12:00")
    assert gaps[0].last_missing == pd.Timestamp("2024-01-01 16:00")
    assert gaps[0].missing_candles == 2
    assert gaps[0].length == pd.Timedelta("8h")
    s = summarize_coverage(ts, "4h")
    assert (s.candles, s.expected_candles, s.gap_count, s.missing_candles) == (8, 10, 1, 2)
    assert s.gap_total_length == pd.Timedelta("8h")


def test_separate_gaps_are_counted_separately():
    ts = grid("2024-01-01", 12, "15min")
    for i in (9, 5, 4, 1):
        del ts[i]
    s = summarize_coverage(ts, "15min")
    assert s.gap_count == 3
    assert s.missing_candles == 4
    assert s.gap_total_length == pd.Timedelta("1h")
    assert s.longest_gap == pd.Timedelta("30min")


def test_input_order_and_duplicates_do_not_matter():
    ts = grid("2024-01-01", 6, "4h")
    del ts[2]
    shuffled = [ts[3], ts[0], ts[4], ts[2], ts[1], ts[3], ts[4]]
    assert summarize_coverage(shuffled, "4h") == summarize_coverage(ts, "4h")


def test_timezone_aware_input_is_read_as_utc():
    ts = pd.date_range("2024-01-01", periods=4, freq="4h", tz="UTC")
    s = summarize_coverage(ts, "4h")
    assert s.first == pd.Timestamp("2024-01-01")
    assert s.gap_count == 0


def test_off_grid_candle_is_reported():
    ts = grid("2024-01-01", 4, "4h") + [pd.Timestamp("2024-01-01 17:00")]
    s = summarize_coverage(ts, "4h")
    assert s.off_grid_candles == 1


def test_single_candle():
    s = summarize_coverage([pd.Timestamp("2024-01-01")], "4h")
    assert (s.candles, s.expected_candles, s.gap_count) == (1, 1, 0)
    assert find_gaps([pd.Timestamp("2024-01-01")], "4h") == []


def test_empty_series_raises():
    with pytest.raises(ValueError, match="empty series"):
        summarize_coverage([], "4h")
    assert find_gaps([], "4h") == []


def test_span_years():
    ts = [pd.Timestamp("2022-01-01"), pd.Timestamp("2024-01-01")]
    assert summarize_coverage(ts, "1D").span_years == pytest.approx(2.0, abs=0.01)
