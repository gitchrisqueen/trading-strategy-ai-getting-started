"""Trade rules of variant V1: long-only demand zones on a DEX (task B05)

Variant V1 of the DEX backtest plan (docs/plans/supply-demand-dex-backtest-plan.md, section 4):
buy demand zones where the decision table says Buy, with the weekly curve, daily trend and 4h
zones of the indicator layer (``mtf_indicators``, ``framework_indicators``). This module holds
every rule that turns an indicator row into a trade, as pure functions: the long-only filter, the
two entry triggers, the score, the stop, the target, the size and its cap, the breakeven move,
the optional technical trail, and the R accounting of the trade log. It imports only pandas and
the rule modules, so the ``unit-tests`` job covers it without the Trading Strategy framework. The
framework wiring is ``v1_backtest.py``.

Inputs at a decision time T (UTC, timezone-naive, a 4h boundary):

- ``row``: the ``sd_mtf`` indicator row as of T, a dict (``zones`` already decoded to a list of
  dicts). It reads closed bars only (docs/mtf-indicators.md).
- ``m15``: 15-minute candles of the pool that executes the trade, indexed by open time. Only
  candles that have closed by T are read: open time at most T minus 15 minutes.
- ``price``: the pool's price at T, the price a market swap at T is priced at.

Rule sources: spec https://github.com/gitchrisqueen/trading-app/blob/master/wiki/TradingStrategyDoc_text_only.md
(sections 9 to 12), plan section 4. Readings where the sources are silent are marked "reading".
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd

from . import decision_funnel as funnel
from .dex_cost_model import DexCostModel, price_impact_fraction
from .strategy_core import (
    SupplyDemandParameters,
    decide_entry,
    freshness_score,
    profit_zone_score,
    time_in_base_score,
    STRENGTH_SCORES,
)
from .types import Action, EntryMode

M15 = pd.Timedelta(minutes=15)
H4 = pd.Timedelta(hours=4)

# Exit reasons in the trade log
EXIT_TARGET = "target"
EXIT_STOP = "stop"
EXIT_BREAKEVEN = "breakeven_stop"
EXIT_TRAIL = "trailing_stop"
EXIT_OPEN = "open_at_end"
FORCED_EXITS = (EXIT_STOP, EXIT_BREAKEVEN, EXIT_TRAIL)


# ---------------------------------------------------------------------------
# Zone helpers
# ---------------------------------------------------------------------------

def zone_key(zone: dict) -> Tuple[str, str]:
    """A zone's identity across decision times: its type and the open time of its first base bar."""
    return zone["zone_type"], zone["base_start_idx"]


def prior_visits(zone: dict) -> int:
    """Visits before the current one.

    Both triggers need price in the zone on the 4h bar that closed at T or the bar before it
    (``limit_touch``, ``confirmation_trigger``), and the indicator layer counts a 4h bar that
    reaches the zone as a visit, so the zone's ``freshness_touches`` at T includes the current
    visit. The score counts the visits before it (image29: a zone is scored as the trader saw it
    when price arrived). Reading: the source does not say whether the arriving visit counts.
    """
    return max(int(zone["freshness_touches"]) - 1, 0)


def stop_buffer(distal: float, atr: float, parameters: SupplyDemandParameters) -> float:
    """max(stop_buffer_atr x ATR, stop_buffer_pct x distal) (spec 12 item 19 with plan section 4's 0.2%)."""
    atr_part = parameters.stop_buffer_atr * atr if atr is not None and math.isfinite(atr) and atr > 0 else 0.0
    return max(atr_part, parameters.stop_buffer_pct * distal)


def stop_price(zone: dict, atr: float, parameters: SupplyDemandParameters) -> float:
    """Long stop: below the demand zone's distal line by the buffer."""
    return zone["distal"] - stop_buffer(zone["distal"], atr, parameters)


def opposing_supply(zones: Iterable[dict], above: float) -> Optional[dict]:
    """The nearest fresh 4h supply zone whose proximal line is above ``above`` (spec section 9)."""
    candidates = [z for z in zones if z["zone_type"] == "supply" and z["freshness_touches"] == 0
                  and z["proximal"] > above]
    return min(candidates, key=lambda z: z["proximal"], default=None)


def strength_score(zone: dict, parameters: SupplyDemandParameters) -> float:
    """``legout_strength_score`` on a zone dict: leg-out range in ATR units at the base."""
    atr = zone.get("atr_at_base", 0.0)
    if not atr or atr <= 0:
        return STRENGTH_SCORES[2]
    ratio = zone["legout_range"] / atr
    if ratio >= parameters.strength_best_atr:
        return STRENGTH_SCORES[0]
    if ratio >= parameters.strength_good_atr:
        return STRENGTH_SCORES[1]
    return STRENGTH_SCORES[2]


def score_breakdown(zone: dict, zones: Sequence[dict], atr: float, parameters: SupplyDemandParameters) -> Dict:
    """The four odds enhancers and their total for a demand zone (spec section 9).

    Freshness counts the visits before the current one (``prior_visits``). The profit zone follows
    spec section 9: reward from the limit entry (the proximal line) to the nearest fresh supply
    zone's proximal line above it, risk from the entry to the buffered stop. No such zone scores 0
    (spec 12 item 43).
    """
    entry = zone["proximal"]
    stop = stop_price(zone, atr, parameters)
    opposing = opposing_supply(zones, entry)
    out = {
        "freshness": freshness_score(prior_visits(zone)),
        "strength": strength_score(zone, parameters),
        "time": time_in_base_score(int(zone["base_len"]), parameters),
        "profit_zone": 0.0,
    }
    if opposing is not None:
        out["profit_zone"] = profit_zone_score(opposing["proximal"] - entry, entry - stop, parameters)
    out["total"] = out["freshness"] + out["strength"] + out["time"] + out["profit_zone"]
    return out


# ---------------------------------------------------------------------------
# Entry triggers
# ---------------------------------------------------------------------------

def m15_window(m15: pd.DataFrame, t: pd.Timestamp, step: pd.Timedelta = H4) -> pd.DataFrame:
    """15m candles that opened in [t - step, t - 15m]: the ones that closed during the last cycle."""
    t = pd.Timestamp(t)
    return m15.loc[(m15.index >= t - step) & (m15.index <= t - M15)]


def limit_touch(window: pd.DataFrame, zone: dict) -> bool:
    """Emulated limit entry (plan section 4): a 15m low reached the proximal line while the close
    stayed above the distal line.

    True when some candle in ``window`` has low <= proximal and close > distal, and no candle in the
    window closed at or below distal (reading: "the close stays above distal" holds for the whole
    cycle, so a zone broken later in the cycle is not bought). An empty window (a data gap) is no
    touch.
    """
    if window.empty:
        return False
    proximal, distal = zone["proximal"], zone["distal"]
    if (window["close"] <= distal).any():
        return False
    return bool(((window["low"] <= proximal) & (window["close"] > distal)).any())


def confirmation_trigger(row: dict, zone: dict, t: pd.Timestamp, step: pd.Timedelta = H4) -> bool:
    """Confirmation entry (plan section 4; spec 12 item 38): the 4h bar that closed at T closes back
    above the proximal line after a touch.

    True when the last closed zone bar closed exactly at T, closed above proximal, and either its own
    low reached proximal or the bar before it closed at or below proximal (inside the zone). The bar
    before must have closed above distal (a close below distal ends the zone). So only the first
    close back above proximal counts: a later bar that stays above proximal does not.
    """
    if row.get("bar_time") is None or pd.Timestamp(row["bar_time"]) + step != pd.Timestamp(t):
        return False
    proximal, distal = zone["proximal"], zone["distal"]
    close, low, prev = row["bar_close"], row["bar_low"], row["prev_bar_close"]
    if not (close > proximal):
        return False
    prev_known = prev is not None and math.isfinite(prev)
    if prev_known and prev <= distal:
        return False
    return bool(low <= proximal or (prev_known and prev <= proximal))


# ---------------------------------------------------------------------------
# Choosing a zone
# ---------------------------------------------------------------------------

@dataclass
class EntrySignal:
    zone: dict
    mode: EntryMode
    breakdown: Dict
    stop: float


@dataclass
class Screen:
    """What the screen saw at one decision time; ``skipped`` counts reasons zones were not bought."""
    signals: List[EntrySignal] = field(default_factory=list)
    skipped: Dict[str, int] = field(default_factory=dict)
    reason: str = ""  # the funnel reason when no signal passes (task B05a)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1


def screen_entries(
    t: pd.Timestamp,
    row: dict,
    m15: pd.DataFrame,
    parameters: SupplyDemandParameters,
    traded: Iterable[Tuple[str, str]] = (),
    step: pd.Timedelta = H4,
) -> Screen:
    """Demand zones that may be bought at T, best score first.

    A zone passes when: it is a demand zone (long only: supply zones are never bought); the
    decision table says Buy for the curve and trend at T (``decide_entry``, with ``long_only``); its
    entry trigger fired (``parameters.entry_mode``); its score reaches the minimum; it was not
    bought before (one trade per zone, ``max_attempts_per_zone`` 1); and no bar it, the curve or
    the trend rests on was built from partial data. Each zone that fails after its trigger fired is
    counted under one reason in ``skipped``; a zone whose trigger did not fire is not counted.

    ``reason`` is the decision's funnel reason when no signal passes (``decision_funnel``).
    """
    screen = Screen()
    if row is None or row.get("curve") is None:
        screen.skip(funnel.NO_INDICATOR_ROW)
        screen.reason = funnel.NO_INDICATOR_ROW
        return screen
    zones = row.get("zones") or []
    demand = [zone for zone in zones if zone["zone_type"] == "demand"]
    if not demand:
        screen.reason = funnel.NO_DEMAND_ZONE
        return screen
    # The table cell depends on the curve and the trend only, not on the zone
    action, _ = decide_entry("demand", row["curve"], row["trend"], 10.0, parameters)
    if action != Action.BUY:
        for _ in demand:
            screen.skip("table_not_buy")
        screen.reason = funnel.table_wait_reason(row["curve"], row["trend"])
        return screen
    traded = set(traded)
    mode = EntryMode(parameters.entry_mode)
    window = m15_window(m15, t, step) if mode == EntryMode.LIMIT else None
    atr = row.get("atr")
    reached = []
    for zone in demand:
        fired = limit_touch(window, zone) if mode == EntryMode.LIMIT else confirmation_trigger(row, zone, t, step)
        if not fired:
            continue
        if zone_key(zone) in traded:
            screen.skip(funnel.ZONE_ALREADY_TRADED)
            reached.append(funnel.ZONE_ALREADY_TRADED)
            continue
        breakdown = score_breakdown(zone, zones, atr, parameters)
        _, entry = decide_entry("demand", row["curve"], row["trend"], breakdown["total"], parameters)
        if entry is None:
            # No fresh supply zone above: the profit zone scores 0 (the opposing-zone filter)
            why = (funnel.NO_OPPOSING_SUPPLY if opposing_supply(zones, zone["proximal"]) is None
                   else funnel.SCORE_BELOW_MINIMUM)
            screen.skip(why)
            reached.append(why)
            continue
        if zone.get("partial") or row.get("curve_partial") or row.get("trend_partial"):
            screen.skip(funnel.PARTIAL_DATA)
            reached.append(funnel.PARTIAL_DATA)
            continue
        screen.signals.append(EntrySignal(zone, mode, breakdown, stop_price(zone, atr, parameters)))
    screen.signals.sort(key=lambda s: (-s.breakdown["total"], -s.zone["proximal"]))
    screen.reason = funnel.furthest(reached)
    return screen


# ---------------------------------------------------------------------------
# Stop, target and size
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EntryPlan:
    fill: float
    stop: float
    target: float
    target_kind: str  # "opposing_zone" or "fixed_r"
    notional: float
    capped: bool
    risk_usd: float

    @property
    def stop_loss_pct(self) -> float:
        """For ``open_spot``: stop as a fraction of the fill reference price."""
        return self.stop / self.fill

    @property
    def take_profit_pct(self) -> float:
        return self.target / self.fill

    @property
    def stop_distance(self) -> float:
        return (self.fill - self.stop) / self.fill

    @property
    def target_r(self) -> float:
        return (self.target - self.fill) / (self.fill - self.stop)


def target_price(fill: float, stop: float, opposing_proximal: Optional[float],
                 parameters: SupplyDemandParameters) -> Tuple[float, str]:
    """Plan section 4: the opposing fresh zone's proximal line if it is ``min_reward_risk`` R or more
    from the fill, else a fixed ``take_profit_at_r`` R (3R)."""
    risk = fill - stop
    if risk <= 0:
        raise ValueError(f"stop {stop} is not below the fill {fill}")
    if opposing_proximal is not None and opposing_proximal - fill >= parameters.min_reward_risk * risk:
        return opposing_proximal, "opposing_zone"
    return fill + parameters.take_profit_at_r * risk, "fixed_r"


def position_notional(equity: float, fill: float, stop: float, parameters: SupplyDemandParameters,
                      cash: Optional[float] = None) -> Tuple[float, bool]:
    """Size (USD notional) that loses ``risk_pct`` of equity at the stop, capped at
    ``max_notional_equity`` x equity and at the cash available. Returns (notional, capped).

    Spec 11.5: size = risk amount / risk per unit; here in dollars, notional = equity x risk_pct /
    stop distance. The cap is the plan's spot limit (section 4).
    """
    if equity <= 0:
        return 0.0, False
    distance = (fill - stop) / fill
    if distance <= 0:
        raise ValueError(f"stop {stop} is not below the fill {fill}")
    wanted = equity * parameters.risk_pct / distance
    cap = parameters.max_notional_equity * equity
    if cash is not None:
        cap = min(cap, cash)
    return (cap, True) if wanted > cap else (wanted, False)


def plan_entry(signal: EntrySignal, fill: float, equity: float, zones: Sequence[dict],
               parameters: SupplyDemandParameters, cash: Optional[float] = None) -> Tuple[Optional[EntryPlan], str]:
    """Stop, target and size for a signal filled at ``fill`` (the pool price at T).

    Returns (plan, "") or (None, reason): "fill_at_or_below_stop" when price is already at or under
    the stop, "no_size" when the size is zero.
    """
    if fill <= signal.stop:
        return None, "fill_at_or_below_stop"
    opposing = opposing_supply(zones, fill)
    target, kind = target_price(fill, signal.stop, opposing["proximal"] if opposing else None, parameters)
    notional, capped = position_notional(equity, fill, signal.stop, parameters, cash)
    if notional <= 0:
        return None, "no_size"
    risk_usd = notional * (fill - signal.stop) / fill
    return EntryPlan(fill, signal.stop, target, kind, notional, capped, risk_usd), ""


# ---------------------------------------------------------------------------
# Managing an open position
# ---------------------------------------------------------------------------

def excursion(m15: pd.DataFrame, entry_time: pd.Timestamp,
              until: pd.Timestamp) -> Tuple[Optional[float], Optional[float]]:
    """(lowest low, highest high) of 15m candles that opened in [entry_time, until - 15m]: closed by ``until``."""
    rows = m15.loc[(m15.index >= pd.Timestamp(entry_time)) & (m15.index <= pd.Timestamp(until) - M15)]
    if rows.empty:
        return None, None
    return float(rows["low"].min()), float(rows["high"].max())


def breakeven_stop(entry: float, initial_stop: float, current_stop: float, highest: Optional[float],
                   price: float, parameters: SupplyDemandParameters) -> Optional[float]:
    """Plan section 4 and spec 11.3 Plan #1: once price has reached ``breakeven_at_r`` R, the stop
    moves to the entry price (spec 12 item 26: no fee offset).

    ``highest`` is the highest 15m high since entry that has closed by now. Returns the new stop,
    or None for no move: already at or above entry, 2R not reached, or price now at or below the
    entry (spec 12 item 37: a move that would put the stop on or past price waits).
    """
    risk = entry - initial_stop
    if risk <= 0 or current_stop >= entry or highest is None:
        return None
    if highest - entry < parameters.breakeven_at_r * risk:
        return None
    if price <= entry:
        return None
    return entry


def technical_trail_stop(entry_time: pd.Timestamp, current_stop: float, price: float, zones: Sequence[dict],
                         atr: float, parameters: SupplyDemandParameters) -> Optional[float]:
    """Optional technical trail (spec 11.4, off by default): the stop moves under the highest demand
    zone formed after entry that lies below price, by the same buffer as the initial stop.

    Reading: the spec moves the stop "under a newly formed demand zone" each time a supply zone is
    violated; a demand zone that formed after entry is taken as that zone, without checking which
    supply zone broke. Moves only up, and only to a level below price. Returns the new stop or None.
    """
    if parameters.trail_mode != "technical":
        return None
    entry_time = pd.Timestamp(entry_time)
    best = None
    for zone in zones:
        if zone["zone_type"] != "demand" or pd.Timestamp(zone["base_start_idx"]) < entry_time:
            continue
        if zone["proximal"] >= price:
            continue
        level = stop_price(zone, atr, parameters)
        if level > current_stop and level < price and (best is None or level > best):
            best = level
    return best


# ---------------------------------------------------------------------------
# One decision cycle
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class OpenPosition:
    """What the rules need to know about an open position on the pair."""
    entry_time: pd.Timestamp
    entry: float  # mid price at the fill
    initial_stop: float
    stop: float  # the stop now


@dataclass
class CycleDecision:
    signal: Optional[EntrySignal] = None
    plan: Optional[EntryPlan] = None
    new_stop: Optional[float] = None
    stop_reason: str = ""  # "breakeven" or "trail"
    skipped: Dict[str, int] = field(default_factory=dict)
    reason: str = ""  # the decision funnel's one reason for this decision (task B05a)


def decide_cycle(
    t: pd.Timestamp,
    row: Optional[dict],
    m15: pd.DataFrame,
    price: float,
    equity: float,
    cash: float,
    position: Optional[OpenPosition],
    parameters: SupplyDemandParameters,
    traded: Iterable[Tuple[str, str]] = (),
    step: pd.Timedelta = H4,
) -> CycleDecision:
    """Everything V1 decides for one pair at T, with no framework.

    With an open position (one per pair): only a stop move, the higher of the breakeven stop and
    the technical trail (when on). Without one: the best signal of ``screen_entries`` that can be
    planned at ``price``; signals that cannot be planned are counted in ``skipped``.
    """
    decision = CycleDecision()
    if position is not None:
        _, highest = excursion(m15, position.entry_time, t)
        moves = []
        be = breakeven_stop(position.entry, position.initial_stop, position.stop, highest, price, parameters)
        if be is not None:
            moves.append((be, "breakeven"))
        if row is not None:
            trail = technical_trail_stop(position.entry_time, position.stop, price, row.get("zones") or [],
                                         row.get("atr"), parameters)
            if trail is not None:
                moves.append((trail, "trail"))
        if moves:
            decision.new_stop, decision.stop_reason = max(moves)
        decision.reason = funnel.POSITION_OPEN
        return decision
    screen = screen_entries(t, row, m15, parameters, traded, step)
    decision.skipped = dict(screen.skipped)
    decision.reason = screen.reason
    unplanned = []
    for signal in screen.signals:
        plan, why = plan_entry(signal, price, equity, row.get("zones") or [], parameters, cash)
        if plan is not None:
            decision.signal, decision.plan = signal, plan
            decision.reason = funnel.ENTERED
            break
        decision.skipped[why] = decision.skipped.get(why, 0) + 1
        unplanned.append(why)
    if decision.plan is None and unplanned:
        decision.reason = max(unplanned, key=funnel.REASONS.index)
    return decision


# ---------------------------------------------------------------------------
# R accounting for the trade log
# ---------------------------------------------------------------------------

def gross_r(entry: float, exit_: float, initial_stop: float) -> float:
    """R multiple before costs, from mid prices: (exit - entry) / (entry - initial stop)."""
    risk = entry - initial_stop
    if risk <= 0:
        raise ValueError("entry must be above the initial stop")
    return (exit_ - entry) / risk


def excursion_r(entry: float, initial_stop: float, lowest: Optional[float],
                highest: Optional[float]) -> Tuple[Optional[float], Optional[float]]:
    """(MAE, MFE) in R: how far price went against and for the trade. MAE is <= 0, MFE >= 0."""
    risk = entry - initial_stop
    mae = min(0.0, (lowest - entry) / risk) if lowest is not None else None
    mfe = max(0.0, (highest - entry) / risk) if highest is not None else None
    return mae, mfe


def net_r(gross: float, round_trip_cost_fraction: float, stop_distance: float) -> float:
    """Net R: gross R less the round-trip cost in R (cost fraction of notional / stop distance)."""
    return gross - round_trip_cost_fraction / stop_distance


def round_trip_costs(model: DexCostModel, entry_time, exit_time, notional: float, forced_stop: bool) -> Dict:
    """The B03 round trip at 1x, split into its parts, each as a fraction of the notional.

    Same model and simplification as ``DexCostModel.round_trip_cost_fraction`` (the exit swap is
    sized at the entry notional): pool fee on both swaps, price impact from the pool's TVL as it was
    at each swap, gas on both swaps, and the stop penalty when the exit was a stop. ``total`` equals
    ``model.round_trip_cost_fraction`` at multiplier 1 (a test checks it). Raises
    ``LiquidityUnavailable`` when no TVL sample is usable at either swap.
    """
    p = model.params
    impact_in = price_impact_fraction(notional, model.tvl_at(entry_time), p.concentration_factor)
    impact_out = price_impact_fraction(notional, model.tvl_at(exit_time), p.concentration_factor)
    parts = {
        "pool_fee": 2 * p.pool_fee,
        "price_impact": impact_in + impact_out,
        "gas": 2 * p.gas_usd / notional,
        "stop_penalty": p.stop_slippage_penalty if forced_stop else 0.0,
    }
    parts["total"] = sum(parts.values())
    return parts


def summarise(trades: Sequence[dict], window_days: float) -> Dict:
    """Run summary from trade-log rows (closed trades only; ``open_at_end`` rows are excluded).

    ``net_r_1x`` is None for a trade the cost model could not price; such trades are counted in
    ``unpriced`` and left out of the net figures, never filled. Win rate is the share of priced
    closed trades with net R at 1x above 0.
    """
    closed = [t for t in trades if t["exit_reason"] != EXIT_OPEN]
    priced = [t for t in closed if t.get("net_r_1x") is not None]
    months = window_days / (365.25 / 12)
    out = {
        "trades": len(closed),
        "open_at_end": len(trades) - len(closed),
        "trades_per_month": len(closed) / months if months > 0 else None,
        "unpriced": len(closed) - len(priced),
        "exits": {},
        "mean_r_gross": _mean([t["gross_r"] for t in closed]),
        "mean_r_net_1x": _mean([t["net_r_1x"] for t in priced]),
        "mean_r_net_2x": _mean([t["net_r_2x"] for t in priced]),
        "win_rate_net_1x": (sum(1 for t in priced if t["net_r_1x"] > 0) / len(priced)) if priced else None,
        "win_rate_gross": (sum(1 for t in closed if t["gross_r"] > 0) / len(closed)) if closed else None,
    }
    for t in closed:
        out["exits"][t["exit_reason"]] = out["exits"].get(t["exit_reason"], 0) + 1
    return out


def _mean(values: Sequence[float]) -> Optional[float]:
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None
