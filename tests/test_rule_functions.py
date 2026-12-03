"""Unit tests for the B02 rule functions that the golden fixtures do not reach"""

import pytest

from strategies.supply_demand_v1 import strategy_core as core
from strategies.supply_demand_v1.types import (
    Action, CurveLocation, DistalSpan, EntryMode, ScoreMode, TrendDirection, ZoneType,
)


def zone(zone_type, proximal, distal, base_start, touches=0):
    return core.Zone(zone_type=zone_type, proximal=proximal, distal=distal, created_at=base_start + 2,
                     base_start_idx=base_start, base_end_idx=base_start + 1,
                     legout_end_idx=base_start + 2, base_len=2, legout_len=1,
                     freshness_touches=touches)


class TestNearestFreshZone:
    """Spec section 6: the nearest fresh zone, not the newest (the case the two unported
    curve.nearest_fresh fixtures check on the JS engine's legacy detection)"""

    def test_nearest_demand_not_newest(self):
        older_near = zone(ZoneType.DEMAND, 100, 96, base_start=2)
        newer_far = zone(ZoneType.DEMAND, 87, 84, base_start=8)
        assert core.find_nearest_fresh_demand_below(105, [older_near, newer_far]) is older_near

    def test_nearest_supply_not_newest(self):
        older_near = zone(ZoneType.SUPPLY, 130, 134, base_start=2)
        newer_far = zone(ZoneType.SUPPLY, 143, 146, base_start=8)
        assert core.find_nearest_fresh_supply_above(125, [older_near, newer_far]) is older_near

    def test_retraced_zone_is_skipped(self):
        near_retraced = zone(ZoneType.DEMAND, 103, 100, base_start=8, touches=1)
        far_fresh = zone(ZoneType.DEMAND, 92, 88, base_start=2)
        assert core.find_nearest_fresh_demand_below(109, [near_retraced, far_fresh]) is far_fresh

    def test_zone_holding_price_comes_first(self):
        holding = zone(ZoneType.DEMAND, 92, 88, base_start=2)   # price 91 is inside it
        assert core.find_nearest_fresh_demand_below(91, [holding]) is holding

    def test_zone_price_moved_past_is_the_fallback(self):
        passed = zone(ZoneType.DEMAND, 92, 88, base_start=2)    # price 80 is below it
        assert core.find_nearest_fresh_demand_below(80, [passed]) is passed
        below = zone(ZoneType.DEMAND, 70, 65, base_start=5)
        assert core.find_nearest_fresh_demand_below(80, [passed, below]) is below

    def test_tie_goes_to_the_newer_zone(self):
        old = zone(ZoneType.SUPPLY, 110, 112, base_start=2)
        new = zone(ZoneType.SUPPLY, 110, 113, base_start=9)
        assert core.find_nearest_fresh_supply_above(100, [old, new]) is new


class TestCurveEdges:
    def test_thirds_and_boundaries(self):
        assert core.classify_curve(117, 122, 92) == CurveLocation.HIGH
        assert core.classify_curve(112, 122, 92) == CurveLocation.EQUILIBRIUM
        assert core.classify_curve(102, 122, 92) == CurveLocation.EQUILIBRIUM
        assert core.classify_curve(97, 122, 92) == CurveLocation.LOW
        assert core.classify_curve(130, 122, 92) == CurveLocation.HIGH   # above supply proximal
        assert core.classify_curve(80, 122, 92) == CurveLocation.LOW     # below demand proximal

    def test_curve_at_takes_the_ltf_price(self):
        rows = [
            [110, 111, 100, 101], [101, 102, 91, 92], [92, 94, 89, 91], [91, 93, 88, 92],
            [92, 102, 91, 101], [101, 112, 100, 111], [111, 123, 110, 122],
            [122, 126, 120, 123], [123, 125, 119, 122], [122, 123, 112, 113],
        ]
        c = [{"open": o, "high": h, "low": l, "close": cl} for o, h, l, cl in rows]
        p = core.SupplyDemandParameters()
        # Supply proximal 122, demand proximal 92: the HTF close 113 is High
        assert core.curve_location_at(c, p) == CurveLocation.HIGH
        # The LTF close the caller passes decides instead (spec 12 item 6)
        assert core.curve_location_at(c, p, price=97) == CurveLocation.LOW
        assert core.curve_location_at(c, p, price=107) == CurveLocation.EQUILIBRIUM

    def test_unknown(self):
        assert core.classify_curve(100, None, 92) == CurveLocation.UNKNOWN
        assert core.classify_curve(100, 122, None) == CurveLocation.UNKNOWN
        assert core.classify_curve(100, 90, 92) == CurveLocation.UNKNOWN  # overlapping zones
        assert core.curve_location(100, None, None) == CurveLocation.UNKNOWN


class TestDecisionTable:
    def test_table_has_all_18_cells(self):
        assert len(core.DECISION_TABLE) == 18
        for curve in (CurveLocation.HIGH, CurveLocation.EQUILIBRIUM, CurveLocation.LOW):
            for zt in (ZoneType.SUPPLY, ZoneType.DEMAND):
                for trend in (TrendDirection.DOWN, TrendDirection.SIDEWAYS, TrendDirection.UP):
                    assert (curve, zt, trend) in core.DECISION_TABLE

    def test_supply_never_buys_and_demand_never_sells(self):
        for (curve, zt, trend), action in core.DECISION_TABLE.items():
            if zt == ZoneType.SUPPLY:
                assert action in (Action.SELL, Action.WAIT)
            else:
                assert action in (Action.BUY, Action.WAIT)


class TestScoreModes:
    def test_threshold_default_is_8(self):
        p = core.SupplyDemandParameters()
        assert p.min_setup_score == 8.0 and p.score_mode == ScoreMode.THRESHOLD
        assert core.entry_for_score(8.0, p) == EntryMode.LIMIT
        assert core.entry_for_score(7.5, p) is None

    def test_threshold_uses_the_configured_entry_mode(self):
        p = core.SupplyDemandParameters(entry_mode=EntryMode.CONFIRMATION)
        assert core.entry_for_score(9.0, p) == EntryMode.CONFIRMATION

    def test_seiden(self):
        p = core.SupplyDemandParameters(score_mode="seiden")
        assert core.entry_for_score(10.0, p) == EntryMode.LIMIT
        assert core.entry_for_score(9.0, p) == EntryMode.LIMIT
        assert core.entry_for_score(8.5, p) == EntryMode.CONFIRMATION
        assert core.entry_for_score(8.0, p) == EntryMode.CONFIRMATION
        assert core.entry_for_score(7.0, p) is None


class TestParameters:
    def test_unknown_proximal_mode_is_refused(self):
        with pytest.raises(ValueError):
            core.detect_zones_dbr_rbd([], core.SupplyDemandParameters(proximal_mode="wick"))

    def test_unknown_distal_span_is_refused(self):
        with pytest.raises(ValueError):
            core.detect_zones_dbr_rbd([], core.SupplyDemandParameters(distal_span="everything"))

    def test_distal_span_accepts_the_string_value(self):
        p = core.SupplyDemandParameters(distal_span="entire_structure")
        assert core.detect_zones_dbr_rbd([], p) == []
        assert DistalSpan(p.distal_span) == DistalSpan.ENTIRE_STRUCTURE


def test_zone_type_is_fixed_at_detection():
    """A demand zone price later trades through stays demand until a close removes it"""
    rows = [
        [110, 111, 100, 101], [101, 102, 91, 92],   # leg-in, falling
        [92, 94, 89, 91], [91, 93, 88, 92],         # base
        [92, 102, 91, 101], [101, 112, 100, 111],   # leg-out, rising
        [111, 112, 90, 90.5],                       # into the zone, under half deep
    ]
    c = [{"open": o, "high": h, "low": l, "close": cl} for o, h, l, cl in rows]
    p = core.SupplyDemandParameters()
    zones = core.find_active_zones(c, p)
    assert [(z.zone_type, z.base_start_idx) for z in zones] == [(ZoneType.DEMAND, 2)]
    # A close below the distal line removes it; it is never re-typed as supply
    c.append({"open": 90.5, "high": 91, "low": 84, "close": 85})
    assert core.find_active_zones(c, p) == []
    assert core.zone_invalidation_idx(core.detect_zones_dbr_rbd(c, p)[0], c, p) == 7
