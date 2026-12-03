"""Cross-language tests: the sister repo's golden fixtures, run against the Python rules

The fixtures in tests/fixtures/golden/ are copies of the sister repo's hand-built
scenarios (one per spec rule, with the spec-correct expected result). See
tests/fixtures/golden/README.md for the source commit and what is not ported. Each
fixture names its rule id in the sister repo's registry (eval/rules.json).

A fixture lists candles as [open, high, low, close] rows per timeframe role. The
expected result is taken as given; nothing here recomputes it.
"""

import json
from pathlib import Path

import pytest

from strategies.supply_demand_v1.strategy_core import (
    SupplyDemandParameters,
    average_true_range,
    calculate_body_and_range,
    count_zone_visits,
    curve_location_at,
    decide_entry,
    detect_zones_dbr_rbd,
    find_active_zones,
    find_opposing_fresh_zone,
    freshness_score,
    is_exciting_candle,
    legout_strength_score,
    odds_enhancer_breakdown,
    time_in_base_score,
    trend_direction_itf,
)
from strategies.supply_demand_v1.types import (
    Action,
    CurveLocation,
    DistalSpan,
    EntryMode,
    ScoreMode,
    TrendDirection,
    ZoneType,
)

GOLDEN = Path(__file__).parent / "fixtures" / "golden"

# Fixtures that need something the Python rules do not have. Each is listed with the reason
# in tests/fixtures/golden/README.md.
NOT_PORTED = {
    # They run on the JS engine's legacy zone detection (params zone_detection = legacy),
    # which the fixture itself says is needed because spec detection removes the zone they
    # use. There is no legacy detection here.
    "curve.nearest_fresh.demand",
    "curve.nearest_fresh.supply",
}

# Fixture parameter names (the spec's or the JS engine's) to Python parameter names
PARAM_NAMES = {
    "distal_span": "distal_span",
    "allowContinuation": "allow_continuation",
    "min_score": "min_setup_score",
    "score_mode": "score_mode",
    "atr_period": "atr_period",
}
# Stop buffers are not part of the rule functions: the profit-zone risk is the zone height
# (image17), which is what the fixtures with a zero buffer measure.
IGNORED_PARAMS = {"stop_buffer_ticks", "stop_buffer_atr"}

CURVE = {"High": CurveLocation.HIGH, "Equilibrium": CurveLocation.EQUILIBRIUM,
         "Low": CurveLocation.LOW, "Unknown": CurveLocation.UNKNOWN}
TREND = {"Up": TrendDirection.UP, "Down": TrendDirection.DOWN,
         "Sideways": TrendDirection.SIDEWAYS, "Unknown": TrendDirection.UNKNOWN}
ACTION = {"Buy": Action.BUY, "Sell": Action.SELL, "Wait": Action.WAIT}
ENTRY = {"limit": EntryMode.LIMIT, "confirmation": EntryMode.CONFIRMATION, "skip": None}


def load_fixtures():
    fixtures = []
    for path in sorted(GOLDEN.glob("*.json")):
        for fx in json.loads(path.read_text()):
            fx["_file"] = path.name
            fixtures.append(fx)
    return fixtures


ALL_FIXTURES = load_fixtures()
PORTED = [fx for fx in ALL_FIXTURES if fx["rule"] not in NOT_PORTED]


def fixture_id(fx):
    return f"{fx['rule']}[{fx['name']}]"


def candles(rows):
    return [{"open": o, "high": h, "low": l, "close": c} for o, h, l, c in rows]


def params_for(fx):
    kwargs = {}
    for key, value in (fx.get("params") or {}).items():
        if key in IGNORED_PARAMS:
            continue
        name = PARAM_NAMES[key]  # a KeyError here means a fixture parameter is not mapped
        if name == "distal_span":
            value = DistalSpan(value)
        elif name == "score_mode":
            value = ScoreMode(value)
        kwargs[name] = value
    return SupplyDemandParameters(**kwargs)


def zone_at_base(zones, base):
    first, last = base
    matches = [z for z in zones if z.base_start_idx == first and z.base_end_idx == last]
    assert len(matches) == 1, f"expected one zone with base rows {base}, found {len(matches)}"
    return matches[0]


def test_fixture_files_are_present():
    names = {p.name for p in GOLDEN.glob("*.json")}
    assert names == {
        "atr.json", "candle-rules.json", "curve.json", "enhancers.json", "freshness.json",
        "matrix.json", "trend.json", "zone-lines.json", "zone-shape.json",
    }
    assert len(ALL_FIXTURES) == 123
    assert len(PORTED) == 121


@pytest.mark.parametrize("fx", PORTED, ids=fixture_id)
def test_golden_fixture(fx):
    kind = fx["kind"]
    expected = fx["expected"]
    p = params_for(fx)

    if kind == "candle":
        bar = candles([fx["bar"]])[0]
        body, range_val = calculate_body_and_range(bar)
        assert body == expected["body"]
        assert range_val == expected["range"]
        assert ("exciting" if is_exciting_candle(bar, p.boring_body_ratio) else "boring") == expected["class"]

    elif kind == "atr":
        bars = candles(fx["bars"]["LTF"])
        assert average_true_range(bars, None, p.atr_period) == pytest.approx(expected["atr"])

    elif kind == "zones":
        bars = candles(fx["bars"]["LTF"])
        got = [{"type": z.zone_type.value, "firstBar": z.base_start_idx, "lastBar": z.base_end_idx}
               for z in find_active_zones(bars, p)]
        assert got == expected["zones"]

    elif kind == "legOut":
        bars = candles(fx["bars"]["LTF"])
        zone = zone_at_base(detect_zones_dbr_rbd(bars, p), fx["base"])
        assert zone.legout_len == expected["legOutCount"]

    elif kind == "lines":
        bars = candles(fx["bars"]["LTF"])
        zone = zone_at_base(detect_zones_dbr_rbd(bars, p), fx["base"])
        assert zone.zone_type.value == expected["type"]
        if "proximal" in expected:
            assert zone.proximal == pytest.approx(expected["proximal"])
        if "distal" in expected:
            assert zone.distal == pytest.approx(expected["distal"])

    elif kind == "freshness":
        bars = candles(fx["bars"]["LTF"])
        zone = zone_at_base(find_active_zones(bars, p), fx["base"])
        visits = count_zone_visits(zone, bars)
        assert zone.freshness_touches == visits
        assert (visits == 0) == expected["fresh"]
        assert freshness_score(visits) == expected["freshnessScore"]

    elif kind == "curve":
        bars = candles(fx["bars"]["HTF"])
        assert bars[-1]["close"] == fx["price"]
        assert curve_location_at(bars, p) == CURVE[expected["curve"]]

    elif kind == "trend":
        bars = candles(fx["bars"]["ITF"])
        assert trend_direction_itf(bars, len(bars) - 1, p) == TREND[expected["trend"]]

    elif kind == "enhancer":
        bars = candles(fx["bars"]["LTF"])
        zone = zone_at_base(find_active_zones(bars, p), fx["base"])
        if "time" in expected:
            assert time_in_base_score(zone.base_len, p) == expected["time"]
        if "strength" in expected:
            assert legout_strength_score(zone, p) == expected["strength"]

    elif kind == "tradeEnhancer":
        bars = candles(fx["bars"]["LTF"])
        zones = find_active_zones(bars, p)
        zone = zone_at_base(zones, fx["base"])
        opposing = find_opposing_fresh_zone(zone, zones)
        assert opposing is not None
        scores = odds_enhancer_breakdown(zone, p, opposing)
        assert scores["profit_zone"] == expected["profitZone"]

    elif kind == "queue":
        e = fx["enhancers"]
        score = e["freshness"] + e["strength"] + e["time"] + e["profitZone"]
        action, entry = decide_entry(fx["zone"], fx["curve"], fx["trend"], score, p)
        assert action == ACTION[expected["action"]]
        if "entry" in expected:
            assert entry == ENTRY[expected["entry"]]
        if action == Action.WAIT:
            assert entry is None

    elif kind == "scoreTotal":
        e = fx["enhancers"]
        assert e["freshness"] + e["strength"] + e["time"] + e["profitZone"] == expected["total"]

    else:
        pytest.fail(f"fixture kind {kind!r} has no runner")
