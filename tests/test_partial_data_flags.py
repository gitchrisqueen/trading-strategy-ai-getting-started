"""Partial-data flags of the indicator layer (task B05)

Daily and weekly bars built from a series with missing candles are kept and marked incomplete
(docs/mtf-indicators.md, "Gaps"). The layer now says when a decision rests on such a bar, and the
V1 screen waits on it (tests/test_v1_rules.py, test_screen_waits_when_a_decision_rests_on_partial_data).
"""

import numpy as np
import pandas as pd

from strategies.supply_demand_v1.framework_indicators import sd_mtf_frame, zones_from_json
from strategies.supply_demand_v1.mtf_indicators import MtfIndicators

from test_mtf_indicators import H4, random_frame

H1 = pd.Timedelta(hours=1)
MONDAY = pd.Timestamp("2022-01-03")  # a series that starts on a week boundary has no partial first bar


def test_partial_counts_incomplete_bars_in_a_range():
    candles = random_frame(np.random.default_rng(1), 400, 1000.0)
    ind = MtfIndicators(candles, "4h")
    assert ind.partial("trend", 0, 0)  # the series starts at 08:00, so its first day has 4 of 6 candles
    assert not ind.partial("trend", 1, len(ind.trend_bars) - 2)
    gapped = candles.drop(candles.index[100:103])  # three 4h candles missing in one day
    ind = MtfIndicators(gapped, "4h")
    day = ind.trend_bars.index.get_loc(pd.Timestamp(candles.index[101].date()))
    assert not ind.trend_bars["complete"].iloc[day]
    assert ind.partial("trend", day, day)
    assert ind.partial("trend", 0, day)
    assert not ind.partial("trend", day + 1, len(ind.trend_bars) - 1)
    assert not ind.partial("trend", day, day - 1)  # empty range


def test_a_full_series_raises_no_flag():
    candles = random_frame(np.random.default_rng(2), 1200, 1000.0, start=MONDAY)
    rows = sd_mtf_frame(candles["open"], candles["high"], candles["low"], candles["close"])
    assert not rows["trend_partial"].any() and not rows["curve_partial"].any()
    assert not any(z["partial"] for text in rows["zones"] for z in zones_from_json(text))


def test_trend_flag_marks_decisions_whose_daily_bars_are_partial():
    candles = random_frame(np.random.default_rng(3), 1800, 1000.0, start=MONDAY)
    t_gap = candles.index[600]
    gapped = candles.drop(candles.index[600:602])
    ind = MtfIndicators(gapped, "4h")
    after = ind.at(t_gap + pd.Timedelta(days=2))
    assert after.trend_partial  # the gap day is within the bars the trend reads two days later
    long_after = ind.at(t_gap + pd.Timedelta(days=150))
    assert not long_after.trend_partial
    before = ind.at(t_gap)
    assert not before.trend_partial


def test_zone_flag_with_an_hourly_base():
    candles = random_frame(np.random.default_rng(4), 4000, 1000.0, step=H1)
    gapped = candles.drop(candles.index[1001:1003])
    ind = MtfIndicators(gapped, "1h")
    gap_bar = ind.zone_bars.index.get_loc(pd.Timestamp("2022-01-05 08:00") + 1000 * H1 - (1000 * H1) % H4)
    assert not ind.zone_bars["complete"].iloc[gap_bar]
    flagged = 0
    for t in ind.zone_bars.index[gap_bar:gap_bar + 200] + H4:
        snap = ind.at(t)
        for z in snap.zones:
            first = z.legin_start_idx if z.legin_start_idx >= 0 else z.base_start_idx
            assert ind.zone_partial(z) == (first <= gap_bar <= z.as_of_idx)
            flagged += ind.zone_partial(z)
    assert flagged > 0


def test_rows_carry_the_last_closed_bar_and_atr():
    candles = random_frame(np.random.default_rng(5), 300, 1000.0)
    rows = sd_mtf_frame(candles["open"], candles["high"], candles["low"], candles["close"])
    k = rows.index[150]
    assert rows.loc[k, "bar_time"] == k.isoformat()
    assert rows.loc[k, "bar_close"] == candles.loc[k, "close"]
    assert rows.loc[k, "bar_low"] == candles.loc[k, "low"]
    assert rows.loc[k, "prev_bar_close"] == candles.loc[k - H4, "close"]
    tr = []
    for i in range(136, 151):
        c, p = candles.iloc[i], candles.iloc[i - 1]
        tr.append(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)))
    assert rows.loc[k, "atr"] == np.mean(tr[1:])
