"""No V1 decision reads the future (task B05)

The pattern of tests/test_no_lookahead.py and tests/test_mtf_indicators.py: decide at time T on the
full data, then on data cut at T, then on data whose future was replaced by a different path. The
decision (the zone bought, its stop, target and size, or the stop moved, and every skip reason) must
be the same three times. The indicator row comes from ``sd_mtf_frame`` the way the framework reads
it (the row at T minus one 4h candle), and the 15m candles are the execution pool's.
"""

import numpy as np
import pandas as pd
import pytest

from strategies.supply_demand_v1 import v1_rules as r
from strategies.supply_demand_v1.framework_indicators import sd_mtf_frame, zones_from_json
from strategies.supply_demand_v1.strategy_core import SupplyDemandParameters
from strategies.supply_demand_v1.types import EntryMode

from test_mtf_indicators import H4, cut_at, random_frame

M15 = pd.Timedelta(minutes=15)


def m15_from(four_hour, rng):
    """15m candles that wander inside each 4h candle's range (open times)."""
    rows, index = [], []
    for t, c in four_hour.iterrows():
        price = c["open"]
        for k in range(16):
            target = c["close"] if k == 15 else rng.uniform(c["low"], c["high"])
            hi = min(c["high"], max(price, target) * (1 + abs(rng.normal(0, 0.002))))
            lo = max(c["low"], min(price, target) * (1 - abs(rng.normal(0, 0.002))))
            rows.append((price, hi, lo, target))
            index.append(t + k * M15)
            price = target
    return pd.DataFrame(rows, index=pd.DatetimeIndex(index), columns=["open", "high", "low", "close"])


def altered(frame, t, rng):
    """Same up to T; a different path from T on (the open at T is kept: it is the price at T)."""
    out = frame.copy()
    future = out.index >= t
    noise = rng.normal(1.0, 0.05, size=(int(future.sum()), 1))
    out.loc[future, ["high", "low", "close"]] = out.loc[future, ["high", "low", "close"]].to_numpy() * noise
    out.loc[future, "high"] = out.loc[future, ["open", "high", "low", "close"]].max(axis=1)
    out.loc[future, "low"] = out.loc[future, ["open", "high", "low", "close"]].min(axis=1)
    return out


def row_at(rows, t):
    k = t - H4
    if k not in rows.index:
        return None
    row = rows.loc[k].to_dict()
    row["zones"] = zones_from_json(row["zones"])
    return row


def key(d: r.CycleDecision):
    plan = None if d.plan is None else (d.plan.fill, d.plan.stop, d.plan.target, d.plan.notional)
    zone = None if d.signal is None else r.zone_key(d.signal.zone)
    return zone, plan, d.new_stop, d.stop_reason, sorted(d.skipped.items())


def rows_of(four_hour):
    return sd_mtf_frame(four_hour["open"], four_hour["high"], four_hour["low"], four_hour["close"])


@pytest.mark.parametrize("mode", [EntryMode.LIMIT, EntryMode.CONFIRMATION])
def test_no_decision_changes_when_the_future_is_cut_or_changed(mode):
    rng = np.random.default_rng(7)
    four_hour = random_frame(rng, 1000, 1000.0)
    m15 = m15_from(four_hour, rng)
    # A lower minimum score than the default so that entries happen on random data
    params = SupplyDemandParameters(long_only=True, entry_mode=mode, min_setup_score=4.0)
    full_rows = rows_of(four_hour)
    times = four_hour.index[400:990] + H4
    entries = [t for t in times if r.decide_cycle(t, row_at(full_rows, t), m15, m15.loc[t, "open"], 1e4, 1e4,
                                                   None, params).plan is not None]
    assert len(entries) >= 3, "the scenario must contain entries, or the test proves nothing"
    for i, t in enumerate(entries[:3] + [times[100], times[400]]):
        price = float(m15.loc[t, "open"])
        variants = [
            (full_rows, m15),
            (rows_of(cut_at(four_hour, t, H4)), m15.loc[m15.index < t]),
            (rows_of(altered(four_hour, t, np.random.default_rng(i))), altered(m15, t, np.random.default_rng(50 + i))),
        ]
        for position in (None, r.OpenPosition(t - 6 * H4, price * 0.98, price * 0.96, price * 0.96)):
            keys = [key(r.decide_cycle(t, row_at(rows, t), candles, price, 1e4, 1e4, position, params))
                    for rows, candles in variants]
            assert keys[0] == keys[1] == keys[2], (t, position)


def test_cut_at_keeps_only_candles_closed_by_t():
    rng = np.random.default_rng(3)
    four_hour = random_frame(rng, 50, 100.0)
    t = four_hour.index[20] + H4
    assert cut_at(four_hour, t, H4).index[-1] == four_hour.index[20]
