"""Decision funnel of variant V1 (task B05a): why each 4h decision did or did not trade

For every decision of a backtest (one pair at one 4h decision time) the funnel holds exactly one
reason: the gate that stopped it, or ``entered``. ``v1_rules.decide_cycle`` names the reason; the
backtest (``v1_backtest``) records it here and writes the counts, in total and by month, to the run
summary. The funnel only observes: it never changes a decision.

The reasons follow the code path of one decision, in order:

1. ``no_price``: the framework had no price for the pair at T (``v1_backtest``).
2. ``position_open``: the pair has a position; V1 only manages its stop (one position per pair).
3. ``no_indicator_row``: no indicator row, or no curve, at T.
4. ``no_demand_zone``: the row holds no active demand zone.
5. The decision table says Wait (spec section 8). It does not depend on the zone, so it is one
   reason per decision, split by cause: ``curve_unknown`` (no fresh weekly supply above price or
   no fresh weekly demand below it, spec section 6), ``trend_unknown``, ``curve_high`` (High in the
   curve: demand is never bought there), ``equilibrium_downtrend``.
6. Then each demand zone goes through the screen; the decision takes the reason of the zone that
   got furthest: ``no_trigger`` (the entry trigger did not fire), ``zone_already_traded``,
   ``score_below_minimum`` or ``no_opposing_supply`` (score under the minimum with no fresh 4h
   supply zone above the zone: the profit zone scores 0, so the other three enhancers give at most
   7 against the minimum of 8; this is the opposing-zone filter), ``partial_data``.
7. A signal that passed the screen and cannot be planned: ``fill_at_or_below_stop``, ``no_size``.
8. ``entered``.

When two zones fail at the score, ``score_below_minimum`` wins over ``no_opposing_supply``: the
decision is counted under the filter only when every zone that reached the score lacked an opposing
zone. The cost model is not a gate: a trade it cannot price is still taken and is counted in the
summary's ``unpriced``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict

import pandas as pd

NO_PRICE = "no_price"
POSITION_OPEN = "position_open"
NO_INDICATOR_ROW = "no_indicator_row"
NO_DEMAND_ZONE = "no_demand_zone"
CURVE_UNKNOWN = "curve_unknown"
TREND_UNKNOWN = "trend_unknown"
CURVE_HIGH = "curve_high"
EQUILIBRIUM_DOWNTREND = "equilibrium_downtrend"
NO_TRIGGER = "no_trigger"
ZONE_ALREADY_TRADED = "zone_already_traded"
NO_OPPOSING_SUPPLY = "no_opposing_supply"
SCORE_BELOW_MINIMUM = "score_below_minimum"
PARTIAL_DATA = "partial_data"
FILL_AT_OR_BELOW_STOP = "fill_at_or_below_stop"
NO_SIZE = "no_size"
ENTERED = "entered"

# Gate order: a later reason means the decision got further
REASONS = (NO_PRICE, POSITION_OPEN, NO_INDICATOR_ROW, NO_DEMAND_ZONE, CURVE_UNKNOWN, TREND_UNKNOWN, CURVE_HIGH,
           EQUILIBRIUM_DOWNTREND, NO_TRIGGER, ZONE_ALREADY_TRADED, NO_OPPOSING_SUPPLY, SCORE_BELOW_MINIMUM,
           PARTIAL_DATA, FILL_AT_OR_BELOW_STOP, NO_SIZE, ENTERED)
TABLE_WAIT = (CURVE_UNKNOWN, TREND_UNKNOWN, CURVE_HIGH, EQUILIBRIUM_DOWNTREND)

# How far a zone got in the screen; the decision takes the furthest
ZONE_STAGES = (NO_TRIGGER, ZONE_ALREADY_TRADED, NO_OPPOSING_SUPPLY, SCORE_BELOW_MINIMUM, PARTIAL_DATA)


def table_wait_reason(curve: Any, trend: Any) -> str:
    """The cause of a Wait from the decision table for a demand zone, as a funnel reason."""
    curve, trend = str(curve).lower(), str(trend).lower()
    if curve not in ("high", "equilibrium", "low"):
        return CURVE_UNKNOWN
    if trend not in ("up", "down", "sideways"):
        return TREND_UNKNOWN
    if curve == "high":
        return CURVE_HIGH
    return EQUILIBRIUM_DOWNTREND


def furthest(reasons) -> str:
    """The zone reason that got furthest in ``ZONE_STAGES``; ``no_trigger`` when there is none."""
    ranked = [ZONE_STAGES.index(x) for x in reasons]
    return ZONE_STAGES[max(ranked)] if ranked else NO_TRIGGER


@dataclass
class Funnel:
    """Reason counts per month (``YYYY-MM`` of the decision time); ``decisions`` counts records."""
    months: Dict[str, Counter] = field(default_factory=dict)
    decisions: int = 0

    def record(self, t, reason: str) -> None:
        if reason not in REASONS:
            raise ValueError(f"not a funnel reason: {reason!r}")
        month = pd.Timestamp(t).strftime("%Y-%m")
        self.months.setdefault(month, Counter())[reason] += 1
        self.decisions += 1

    def totals(self) -> Dict[str, int]:
        out: Counter = Counter()
        for counts in self.months.values():
            out.update(counts)
        return dict(out)

    def by_month(self) -> Dict[str, Dict[str, int]]:
        return {m: dict(self.months[m]) for m in sorted(self.months)}

    def check(self) -> None:
        """The reasons add up to the decisions, in total and over the months."""
        total = sum(self.totals().values())
        assert total == self.decisions, f"funnel holds {total} reasons for {self.decisions} decisions"

    def summary(self) -> Dict[str, Any]:
        """For the run summary: every reason in gate order (zeros included), and the months."""
        self.check()
        totals = self.totals()
        return {
            "decisions": self.decisions,
            "total": {reason: totals.get(reason, 0) for reason in REASONS},
            "table_wait": sum(totals.get(reason, 0) for reason in TABLE_WAIT),
            "by_month": self.by_month(),
        }
