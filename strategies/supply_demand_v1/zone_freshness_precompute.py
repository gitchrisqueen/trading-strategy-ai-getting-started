"""Zone freshness events for the CSV backtester, read strictly by time

Before task B02, ``precompute_zone_freshness`` scanned every candle up to the end of the
dataset and wrote the final state onto each zone (``freshness_touches`` = all touches to the
end of the data, ``ever_touched``, ``is_fresh``). The score then read that final count, so a
decision at time T used candles after T (plan section 2, defect 2). It also counted candles,
not visits.

Now it is strictly time-relative. It records, for each zone, the index of the first candle of
each visit (a run of consecutive candles whose range overlaps the zone). Each such index depends
only on candles at or before it. It writes no end-of-data state. Every read takes the decision
index and counts only the events at or before it:

- ``zone_visits_at_idx(zone, idx)``: visits up to and including candle ``idx``
- ``is_zone_fresh_at_idx(zone, idx)``: True while there are no visits up to ``idx``
"""

from bisect import bisect_right

import numpy as np
from typing import List, Dict, Any, Optional
from strategies.supply_demand_v1.strategy import Zone, ZoneType


def precompute_zone_freshness(
    zones: List[Zone],
    candles: List[Dict[str, Any]]
) -> None:
    """Record each zone's visit start indexes (time-ordered events, no end-of-data state)

    A visit starts at a candle after the zone's creation candle whose wick reaches the zone
    when the candle before it did not. Consecutive candles that reach the zone are one visit.

    Side effects:
        Sets zone.visit_start_idxs (sorted list of indexes) and zone.first_touch_idx (the
        first of them, or None). Nothing else: ``freshness_touches``, ``ever_touched`` and
        ``is_fresh`` are not written, because their value depends on the candle the caller
        is at. Read them with ``zone_visits_at_idx`` and ``is_zone_fresh_at_idx``.
    """
    if not zones:
        return
    lows = np.array([c['low'] for c in candles], dtype=np.float64)
    highs = np.array([c['high'] for c in candles], dtype=np.float64)
    for zone in zones:
        start = zone.created_at + 1
        if start >= len(candles):
            starts: List[int] = []
        else:
            # Part of the candle's range lies inside the zone (same rule as
            # strategy_core.zone_reached)
            bottom = min(zone.proximal, zone.distal)
            top = max(zone.proximal, zone.distal)
            reached = (lows[start:] <= top) & (highs[start:] >= bottom)
            # A visit starts where a reaching candle follows a candle that did not reach
            # (the first candle after creation counts as following a non-reaching one)
            previous = np.concatenate(([False], reached[:-1]))
            starts = (np.flatnonzero(reached & ~previous) + start).tolist()
        zone.visit_start_idxs = starts
        zone.first_touch_idx = starts[0] if starts else None


def zone_visits_at_idx(zone: Zone, idx: int) -> int:
    """Visits that started at or before candle ``idx``. Never reads a later candle's event."""
    starts = zone.visit_start_idxs or []
    return bisect_right(starts, idx)


def is_zone_fresh_at_idx(zone: Zone, idx: int) -> bool:
    """Check if zone is fresh at a given candle index - O(1) lookup
    
    Args:
        zone: Zone to check (must have first_touch_idx computed)
        idx: Candle index to check
    
    Returns:
        True if zone is fresh at this index, False otherwise
    """
    # Fresh while no visit has started at or before idx
    if zone.first_touch_idx is None:
        return True
    return idx < zone.first_touch_idx


def get_active_zones_at_idx(
    zones: List[Zone],
    idx: int,
    created_by_idx: Optional[Dict[int, List[int]]] = None
) -> List[Zone]:
    """Get zones that are active (created but not stale) at given index
    
    Args:
        zones: List of all zones
        idx: Current candle index
        created_by_idx: Optional dict mapping creation index to zone indices
    
    Returns:
        List of zones that are active at this index
    """
    if created_by_idx is not None:
        # Use index if provided (faster)
        active = []
        for create_idx in range(max(0, idx - 100), idx + 1):  # Look back reasonable window
            if create_idx in created_by_idx:
                for zone_idx in created_by_idx[create_idx]:
                    zone = zones[zone_idx]
                    if zone.created_at <= idx and is_zone_fresh_at_idx(zone, idx):
                        active.append(zone)
        return active
    else:
        # Linear scan (slower but simpler)
        return [
            z for z in zones
            if z.created_at <= idx and is_zone_fresh_at_idx(z, idx)
        ]


def build_zone_creation_index(zones: List[Zone]) -> Dict[int, List[int]]:
    """Build index mapping candle index to zones created at that index
    
    Args:
        zones: List of all zones
    
    Returns:
        Dict mapping creation index to list of zone indices
    """
    created_by_idx = {}
    for zone_idx, zone in enumerate(zones):
        if zone.created_at not in created_by_idx:
            created_by_idx[zone.created_at] = []
        created_by_idx[zone.created_at].append(zone_idx)
    return created_by_idx


def cache_zone_metrics(zones: List[Zone]) -> None:
    """Cache expensive zone metrics that don't change
    
    Args:
        zones: List of zones to cache metrics for
    
    Side effects:
        Adds cached attributes to zone objects
    """
    for zone in zones:
        # Cache zone width
        if not hasattr(zone, '_cached_width'):
            zone._cached_width = abs(zone.proximal - zone.distal)
        
        # Cache zone bounds
        if not hasattr(zone, '_cached_bounds'):
            if zone.zone_type == ZoneType.DEMAND:
                zone._cached_bounds = (zone.distal, zone.proximal)  # (bottom, top)
            else:  # SUPPLY
                zone._cached_bounds = (zone.proximal, zone.distal)  # (bottom, top)
