"""Stop overshoot of variant V1 (task B05a): where each stop exit filled and why it was past the stop

These run without the Trading Strategy framework.
"""

import pandas as pd
import pytest

from strategies.supply_demand_v1 import stop_overshoot as so


def bars(rows, start, freq="15min", skip=()):
    skip = set(map(pd.Timestamp, skip))
    idx = [t for t in pd.date_range(start, periods=len(rows) + len(skip), freq=freq) if t not in skip]
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=pd.DatetimeIndex(idx))


ENTRY = pd.Timestamp("2023-06-14 16:00")


def trade(exit_time, exit_price, entry=110.0, stop=100.0, reason="stop"):
    return {"entry_time": ENTRY.isoformat(), "exit_time": pd.Timestamp(exit_time).isoformat(), "entry_price": entry,
            "initial_stop": stop, "exit_price": exit_price, "exit_reason": reason,
            "gross_r": (exit_price - entry) / (entry - stop), "position_id": 1, "entry_mode": "limit"}


def test_first_open_at_or_below_the_stop_after_entry():
    m15 = bars([[105, 106, 104, 105], [104, 104, 98, 99], [97, 98, 96, 97]], "2023-06-14 16:00")
    assert so.first_open_at_or_below(m15, ENTRY, 100.0) == pd.Timestamp("2023-06-14 16:30")
    assert so.first_open_at_or_below(m15, ENTRY, 90.0) is None
    # Candles that opened before entry are not read
    assert so.first_open_at_or_below(m15, pd.Timestamp("2023-06-14 16:45"), 100.0) is None


def test_a_stop_crossed_inside_the_candle_before_the_trigger():
    m15 = bars([[105, 106, 104, 105], [104, 104, 98, 99], [97, 98, 96, 97]], "2023-06-14 16:00")
    row = so.analyse_stop(trade("2023-06-14 16:30", 97.0), m15)
    assert row["trigger_open"] == 97.0
    assert row["overshoot_r"] == pytest.approx(0.3)  # (100 - 97) / 10
    assert row["missing_15m_before"] == 0
    assert row["crossed_inside_previous"] is True
    assert row["previous_close"] == 99.0
    assert row["jump_r"] == pytest.approx(0.2)  # previous close 99 to the open 97, in R
    assert row["trigger_matches_log"] is True


def test_missing_candles_before_the_trigger_are_counted():
    # 16:15 and 16:30 are missing; the 16:45 candle opens under the stop
    m15 = bars([[105, 106, 104, 105], [96, 97, 95, 96]], "2023-06-14 16:00",
               skip=("2023-06-14 16:15", "2023-06-14 16:30"))
    row = so.analyse_stop(trade("2023-06-14 16:45", 96.0), m15)
    assert row["missing_15m_before"] == 2
    assert row["crossed_inside_previous"] is False
    assert row["previous_close"] == 105.0
    assert row["overshoot_r"] == pytest.approx(0.4)


def test_the_log_and_the_series_disagree_is_reported_not_hidden():
    m15 = bars([[105, 106, 104, 105], [104, 104, 98, 99], [97, 98, 96, 97]], "2023-06-14 16:00")
    row = so.analyse_stop(trade("2023-06-14 16:15", 104.0), m15)
    assert row["trigger_matches_log"] is False


def test_one_minute_sensitivity_fills_at_the_first_one_minute_open_under_the_stop():
    m1 = bars([[105, 105, 104, 104.5]] * 3 + [[101, 101, 99, 99.5], [99.2, 99.4, 98, 98.5]], "2023-06-14 16:00",
              freq="1min")
    fill = so.fine_fill(m1, ENTRY, pd.Timestamp("2023-06-14 16:30"), 100.0)
    assert fill == (pd.Timestamp("2023-06-14 16:04"), 99.2)
    assert so.fine_fill(m1, ENTRY, pd.Timestamp("2023-06-14 16:30"), 90.0) is None


def test_one_minute_search_stops_at_the_fifteen_minute_trigger():
    # A 1m open under the stop after the 15m trigger candle closed is not the sensitivity fill
    m1 = bars([[105, 105, 104, 104.5]] * 20 + [[95, 95, 94, 94]], "2023-06-14 16:00", freq="1min")
    assert so.fine_fill(m1, ENTRY, pd.Timestamp("2023-06-14 16:00"), 100.0) is None


def test_summary_splits_the_overshoot_into_sampling_and_the_rest():
    rows = [
        {"overshoot_r": 0.5, "overshoot_1m_r": 0.1, "missing_15m_before": 0, "crossed_inside_previous": True},
        {"overshoot_r": 0.3, "overshoot_1m_r": 0.3, "missing_15m_before": 1, "crossed_inside_previous": False},
        {"overshoot_r": 0.04, "overshoot_1m_r": None, "missing_15m_before": 0, "crossed_inside_previous": False},
    ]
    s = so.summarise(rows, threshold_r=0.05)
    assert s["stops"] == 3
    assert s["past_threshold"] == 2
    assert s["overshoot_r_total"] == pytest.approx(0.84)
    assert s["with_missing_15m_before"] == 1
    assert s["overshoot_r_after_missing_15m"] == pytest.approx(0.3)
    assert s["crossed_inside_previous"] == 1
    assert s["with_1m"] == 2
    assert s["overshoot_r_15m_on_1m_trades"] == pytest.approx(0.8)
    assert s["overshoot_r_1m"] == pytest.approx(0.4)
    assert s["sampling_share"] == pytest.approx((0.8 - 0.4) / 0.8)
    assert s["quantiles_r"]["max"] == pytest.approx(0.5)


def test_overshoot_rows_use_only_initial_stop_exits():
    log = pd.DataFrame([trade("2023-06-14 16:30", 97.0), trade("2023-06-14 16:30", 110.0, reason="breakeven_stop"),
                        trade("2023-06-14 16:30", 140.0, reason="target")])
    assert len(so.stop_exits(log)) == 1
