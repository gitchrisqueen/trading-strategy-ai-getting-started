"""The framework-facing rows of the multi-timeframe indicators (task B04)

These tests run without the Trading Strategy framework. They check the row alignment the
framework relies on (the row at open time k holds the indicators as of k + one candle), that
rows do not change when the future is cut, and the zone JSON.
"""

import json

import numpy as np
import pandas as pd
import pytest

from strategies.supply_demand_v1 import framework_indicators, strategy_core as core
from strategies.supply_demand_v1.framework_indicators import (
    INDICATOR_PARAMETERS,
    indicator_parameters,
    sd_mtf_frame,
    sd_mtf_indicator,
    zones_from_json,
)
from strategies.supply_demand_v1.mtf_indicators import MtfIndicators

from test_mtf_indicators import H4, cut_at, random_frame, with_gaps


def frame_for(candles, **kwargs):
    return sd_mtf_frame(candles["open"], candles["high"], candles["low"], candles["close"], **kwargs)


@pytest.fixture(scope="module")
def candles():
    return random_frame(np.random.default_rng(17), 2400, 1000.0)


@pytest.fixture(scope="module")
def rows(candles):
    return frame_for(candles)


def test_row_at_open_time_k_is_the_snapshot_at_k_plus_one_candle(candles, rows):
    ind = MtfIndicators(candles, "4h")
    for k in rows.index[::97]:
        snap = ind.at(k + H4)
        assert rows.loc[k, "curve"] == snap.curve.value
        assert rows.loc[k, "trend"] == snap.trend.value
        assert rows.loc[k, "price"] == candles.loc[k, "close"]
        assert len(zones_from_json(rows.loc[k, "zones"])) == len(snap.zones)


def test_rows_do_not_change_when_the_future_is_cut(candles, rows):
    for t in [rows.index[300] + H4, rows.index[1000] + pd.Timedelta(hours=12), rows.index[2000] + H4]:
        cut = frame_for(cut_at(candles, t, H4))
        pd.testing.assert_frame_equal(cut, rows.loc[cut.index], check_freq=False)


def test_one_row_per_candle_step_with_gaps():
    gapped = with_gaps(random_frame(np.random.default_rng(4), 900, 500.0), np.random.default_rng(5), 8)
    out = frame_for(gapped)
    expected = pd.date_range(gapped.index[0], gapped.index[-1], freq=H4)
    assert list(out.index) == list(expected)
    # A row inside a gap repeats the last close before it
    missing = expected.difference(gapped.index)
    assert len(missing) > 0
    for k in missing[:5]:
        assert out.loc[k, "price"] == gapped.loc[gapped.index[gapped.index < k][-1], "close"]


def test_zone_json_round_trip(candles, rows):
    k = rows.index[-1]
    zones = zones_from_json(rows.loc[k, "zones"])
    snap = MtfIndicators(candles, "4h").at(k + H4)
    assert {z["zone_type"] for z in zones} == {"supply", "demand"}
    for z, zone in zip(zones, snap.zones):
        assert z["proximal"] == zone.proximal and z["distal"] == zone.distal
        assert z["freshness_touches"] == zone.freshness_touches
        assert z["base_start_idx"] == candles.index[zone.base_start_idx].isoformat()
        assert z["as_of_bar"] == k.isoformat()
    assert zones_from_json(None) == [] and zones_from_json(float("nan")) == []
    json.loads(rows.loc[rows.index[0], "zones"])


def test_parameters_reach_the_rule_functions(candles):
    params = core.SupplyDemandParameters(pivot_len=4, min_legout_candles=2,
                                         distal_span=core.DistalSpan.ENTIRE_STRUCTURE)
    values = indicator_parameters(params)
    assert set(values) == set(INDICATOR_PARAMETERS)
    assert values["distal_span"] == core.DistalSpan.ENTIRE_STRUCTURE.value
    out = frame_for(candles.iloc[:900], **values)
    ind = MtfIndicators(candles.iloc[:900], "4h", params)
    k = out.index[-1]
    assert out.loc[k, "trend"] == ind.at(k + H4).trend.value
    assert len(zones_from_json(out.loc[k, "zones"])) == len(ind.at(k + H4).zones)
    with pytest.raises(ValueError, match="unknown"):
        frame_for(candles.iloc[:50], not_a_parameter=1)
    # A plain dict of parameters works as well as the dataclass
    assert indicator_parameters({"pivot_len": 3}) == indicator_parameters(core.SupplyDemandParameters(pivot_len=3))


def test_other_zone_candles_replace_the_pair_candles(candles, monkeypatch):
    """Binance candles for a DEX pair: the indicator is built from the file, not the pair's series."""
    other = random_frame(np.random.default_rng(99), 1200, 1000.0)
    read = []

    def fake_read(path_template, base_symbol):
        read.append(path_template.format(base=base_symbol))
        return other

    monkeypatch.setattr(framework_indicators, "read_zone_candles", fake_read)

    class Token:
        token_symbol = "WETH"

    class Pair:
        base = Token()

    out = sd_mtf_indicator(candles["open"], candles["high"], candles["low"], candles["close"],
                           pair=Pair(), zone_candles_path="candles/{base}USDT.parquet")
    assert read == ["candles/WETHUSDT.parquet"]
    pd.testing.assert_frame_equal(out, frame_for(other))


def test_the_indicator_function_names_every_parameter():
    """The framework passes only arguments a function names, so none may hide in **kwargs."""
    import inspect

    args = inspect.signature(sd_mtf_indicator).parameters
    assert set(INDICATOR_PARAMETERS) <= set(args)
    assert not any(p.kind == p.VAR_KEYWORD for p in args.values())
    defaults = indicator_parameters(core.SupplyDemandParameters())
    assert {name: args[name].default for name in INDICATOR_PARAMETERS} == defaults
