"""Supply and Demand Trading Strategy - Core Logic (Framework-Agnostic)

This module contains the framework-agnostic core strategy logic extracted from strategy.py.
It includes:
- Zone detection (DBR/RBD patterns)
- Freshness tracking
- Multi-timeframe analysis (HTF curve, ITF trend)
- Scoring (odds enhancers)
- Trade planning (entry/stop/target calculations)

This code is independent of any execution framework and can be used with:
- CSV backtest adapter (current)
- Upstream Trading Strategy framework adapter (future)
- Any other execution framework

Note: Execution-specific logic (order fills, TTL, position management, PnL calculation)
remains in strategy.py for now.
"""

from dataclasses import dataclass
from typing import Dict, List, Tuple, Optional, Any

# Import canonical enum definitions from types module
from .types import (
    Action,
    CurveLocation,
    DistalSpan,
    EntryMode,
    OrderState,
    ScoreMode,
    TrendDirection,
    ZoneType,
    coerce_curve,
    coerce_trend,
    coerce_zone_type,
)


@dataclass
class SupplyDemandParameters:
    """Configuration parameters for the Supply and Demand strategy

    The rule parameters follow the spec in the sister repo
    (https://github.com/gitchrisqueen/trading-app/blob/master/wiki/TradingStrategyDoc_text_only.md,
    section 13) and the diagram rulebook
    (https://github.com/gitchrisqueen/trading-app/blob/master/wiki/StrategyRulesFromDiagrams.md).
    Each rule parameter's comment says where its value comes from: "stated" (the source
    gives it), "research default" (the source gives no value: a guess, untested), or "not
    from the source" (an implementation choice). The blocks after "Trade Management" are not
    rule functions of task B02; their values are implementation choices kept from earlier
    code, not the source's, and later tasks revisit them.
    """

    # --- Candles (spec section 3) ---
    # Exciting when body > ratio x range, boring otherwise. A zero-range candle is boring.
    # Stated by the source (md): 0.50.
    boring_body_ratio: float = 0.50

    # --- Zone shape (spec section 4, image2) ---
    min_legin_candles: int = 1  # research default
    min_base_candles: int = 1  # research default: one boring candle is a base
    min_legout_candles: int = 1  # research default
    # Rally-Base-Rally and Drop-Base-Drop are in no image: off by default (research default)
    allow_continuation: bool = False

    # --- Line placement (spec section 4.3, image1) ---
    # Image1 gives one proximal rule: the highest base body (demand), the lowest base body (supply)
    proximal_mode: str = "base_body"
    # Which candles bound the distal line (research default: base plus first leg-out candle)
    distal_span: DistalSpan = DistalSpan.BASE_PLUS_FIRST_LEGOUT

    # --- Invalidation (spec section 5.1; research default, low confidence) ---
    # A close more than this share of the zone height into the zone, or any close beyond the
    # distal line, removes the zone. It is never re-typed.
    invalidate_depth: float = 0.50

    # --- ATR (spec sections 7, 9) ---
    atr_period: int = 14  # research default; simple mean of the true range

    # --- Odds enhancers (spec section 9) ---
    # Strength: leg-out range in ATR(14) units (research default; image24 has no numbers)
    strength_best_atr: float = 1.5
    strength_good_atr: float = 1.0
    # Time: base candles. Stated by the source (md): 3 or fewer = 2, 4 to 6 = 1, more = 0
    base_time_best: int = 3
    base_time_good: int = 6
    # Profit zone: reward in units of risk. Stated by image17: >= 3 = 3, >= 2 = 1.5
    profit_best_r: float = 3.0
    profit_good_r: float = 2.0

    # --- Minimum score (spec section 9) ---
    # The md says the trader chooses the minimum and gives no number. Default 8 is a
    # research default (medium confidence). SEIDEN mode: 9+ limit, 8 confirmation, else skip.
    score_mode: ScoreMode = ScoreMode.THRESHOLD
    min_setup_score: float = 8.0
    seiden_limit_min_score: float = 9.0
    seiden_confirmation_min_score: float = 8.0

    # --- Trend (spec section 7) ---
    pivot_len: int = 2  # bars each side of a pivot (research default)
    equal_tolerance_atr: float = 0.25  # "relatively equal" within 0.25 x ATR (research default)

    # --- DEX variant V1 (plan section 4): long-only. Not a rule of the source ---
    # True turns every Sell cell of the decision table into Wait. The shared rules are unchanged.
    long_only: bool = False

    # --- Trade Management. Not B02 rule functions: task B05 revisits these ---
    # Not from the source: the md caps risk at 2% per trade; spec section 13's default is
    # 0.01 (research default). 0.02 is the earlier code's value, kept until B05.
    risk_pct: float = 0.02
    breakeven_at_r: float = 2.0  # stated (md, Preset Plan #1: breakeven at 2R)
    take_profit_at_r: float = 3.0  # stated (md, Preset Plan #1: take profit at 3R)
    min_reward_risk: float = 3.0  # stated (md: target at least 3:1)
    # Not from the source, and not spec section 12 item 19 (max(2 ticks, 0.1 x ATR)).
    # The earlier code's 0.1% of price, kept until B05 sets the stop.
    stop_buffer_pct: float = 0.001

    # Multi-Timeframe Configuration. Not from the source (the md lists trader presets such as
    # Daily / 60 / 15); task B04 sets the timeframes (variant V1: weekly curve, daily trend,
    # 4h zones).
    htf_tf: str = "4h"  # Higher timeframe for curve analysis
    itf_tf: str = "1h"  # Intermediate timeframe for trend
    ltf_tf: str = "15m"  # Lower timeframe for zones and entry
    rtf_tf: Optional[str] = "5m"  # Refining timeframe (optional)

    # Entry Mode: limit at the proximal line (spec section 10, research default, medium
    # confidence). CONFIRMATION is the other mode.
    entry_mode: EntryMode = EntryMode.LIMIT

    # --- Not from the source: implementation choices kept from earlier code. Task B03 sets
    # costs; task B05 sets order handling. ---
    # Trading Costs
    fees_bps: float = 10.0  # Trading fees in basis points (default 10 bps = 0.1%)
    slippage_bps: float = 5.0  # Slippage in basis points (default 5 bps = 0.05%)

    # Limit Order Configuration
    ttl_bars: Optional[int] = 10  # Time-to-live in bars for limit orders (None = no expiry)

    # RTF Entry Refinement Configuration (not in the source)
    rtf_refinement_enabled: bool = False  # Enable RTF entry refinement stage
    rtf_refinement_rule: str = "engulfing"  # "engulfing", "rejection", or "micro_break"
    rtf_refinement_lookback: int = 2  # Number of candles for refinement context

    # RTF Rejection Rule Parameters (not in the source)
    rejection_min_wick_ratio: float = 0.40  # Minimum wick/range ratio (default 0.40 = 40%)
    rejection_max_body_ratio: float = 0.50  # Maximum body/range ratio (default 0.50 = 50%)
    rejection_require_close_in_direction: bool = True  # Require close in directional half
    rejection_require_touch_zone: bool = True  # Require candle to touch zone boundary

    # Zone Attempt Tracking & Cooldown (not in the source)
    max_attempts_per_zone: int = 1  # Maximum order placement attempts per zone (1 = no retries)
    cooldown_bars: Optional[int] = None  # Cooldown period before allowing retry (None = no cooldown)


@dataclass
class Zone:
    """A supply or demand zone (spec section 4)

    The type is fixed when the zone is found, from the direction of the first leg-out
    candle (a rally out is demand, a drop out is supply). It never changes: a zone that
    price breaks is removed (``zone_invalidation_idx``), not re-typed.

    Indexes are positions in the candle list the zone was detected from.

    Attributes:
        zone_type: SUPPLY or DEMAND
        proximal: line nearest price: highest base body (demand), lowest base body (supply)
        distal: farthest line: lowest wick (demand) or highest wick (supply) of the distal span
        created_at: index of the last leg-out candle known at detection time
        base_start_idx, base_end_idx: first and last base candle
        legout_end_idx: last leg-out candle known at detection time
        base_len, legout_len: candle counts
        legin_start_idx, legin_len: first leg-in candle and leg-in length
        legout_start_idx: first leg-out candle
        pattern: "DBR", "RBD" (or "RBR", "DBD" with allow_continuation)
        legout_range: highest high minus lowest low of the leg-out candles
        atr_at_base: ATR at the last base candle, the yardstick for leg-out strength
        as_of_idx: last candle the detection was allowed to read
        freshness_touches: visits (retracements) after the leg-out, as of ``as_of_idx``
    """
    zone_type: ZoneType
    proximal: float
    distal: float
    created_at: int
    base_start_idx: int
    base_end_idx: int
    legout_end_idx: int
    base_len: int
    legout_len: int
    created_time: Optional[Any] = None
    freshness_touches: int = 0
    legin_start_idx: int = -1
    legin_len: int = 0
    legout_start_idx: int = -1
    pattern: str = ""
    legout_range: float = 0.0
    atr_at_base: float = 0.0
    as_of_idx: int = -1
    # Attempt tracking fields (for preventing excessive re-attempts)
    attempts: int = 0  # Number of order placement attempts on this zone
    last_attempt_idx: Optional[int] = None  # Index of most recent attempt
    disabled: bool = False  # Zone disabled after max attempts reached


@dataclass
class TradePlan:
    """Complete trade plan with SET (Stop, Entry, Target)
    
    Attributes:
        zone: The zone this trade is based on
        entry_price: Entry price
        stop_loss: Stop loss price
        take_profit: Initial profit target
        position_size: Number of units to trade
        risk_amount: Dollar amount at risk
        reward_amount: Dollar amount of potential profit
        r_multiple: Reward-to-risk ratio
        score: Odds enhancer total score
        order_state: Current state of the limit order (PENDING, FILLED, CANCELLED)
        placed_at_idx: Candle index when order was placed
        filled_at_idx: Candle index when order was filled (None if not filled)
        actual_entry_price: Actual entry price after fees and slippage
        entry_cost: Total cost of entry (fees + slippage)
        exit_cost: Total cost of exit (fees + slippage)
    """
    zone: Zone
    entry_price: float
    stop_loss: float
    take_profit: float
    position_size: float
    risk_amount: float
    reward_amount: float
    r_multiple: float
    score: float
    order_state: OrderState = OrderState.PENDING
    placed_at_idx: Optional[int] = None
    filled_at_idx: Optional[int] = None
    actual_entry_price: Optional[float] = None
    entry_cost: float = 0.0
    exit_cost: float = 0.0



# ============================================================================
# Main Strategy Functions (Trading Strategy Framework Interface)
# ============================================================================

def create_strategy_universe(
    universe_options: Dict[str, Any]
) -> Any:
    """Create the trading universe for the strategy
    
    Defines which trading pairs/assets the strategy will trade.
    This follows the Trading Strategy framework pattern.
    
    Args:
        universe_options: Configuration for universe creation including
            exchange, pairs, timeframes, etc.
    
    Returns:
        Trading universe object compatible with Trading Strategy framework
    
    Note:
        Business logic to be implemented in future PR.
    """
    # TODO: Implement universe creation
    # - Define crypto pairs to trade (e.g., BTC/USDT, ETH/USDT)
    # - Set up data feeds for multiple timeframes (HTF, ITF, LTF)
    # - Configure exchange and market type
    raise NotImplementedError("Universe creation to be implemented")


def create_indicators(
    parameters: SupplyDemandParameters
) -> Dict[str, Any]:
    """Create and configure technical indicators
    
    Sets up any technical indicators needed for the strategy beyond
    the core price action analysis. May include moving averages for
    trend confirmation, ATR for volatility, etc.
    
    Args:
        parameters: Strategy parameters
    
    Returns:
        Dictionary of indicator configurations
    
    Note:
        Business logic to be implemented in future PR.
    """
    # TODO: Implement indicator setup
    # - Configure any supporting indicators (optional for v1)
    # - Set up multi-timeframe data structure
    # - Initialize zone tracking structures
    raise NotImplementedError("Indicator creation to be implemented")


def decide_trades(
    timestamp: Any,
    parameters: SupplyDemandParameters,
    state: Any,
    pricing_model: Any
) -> List[Any]:
    """Main decision function - evaluate zones and generate trade signals
    
    This is the core decision function called by the Trading Strategy framework
    on each decision cycle. It orchestrates all analysis and trade decisions.
    
    Args:
        timestamp: Current timestamp
        parameters: Strategy parameters
        state: Current strategy state (portfolio, positions, etc.)
        pricing_model: Pricing model for execution
    
    Returns:
        List of trade objects (buy/sell/close signals)
    
    Note:
        Business logic to be implemented in future PR.
    """
    # TODO: Implement main trading logic
    # 1. Update zone tracking (detect new zones, update freshness)
    # 2. Analyze curve location (HTF)
    # 3. Analyze trend direction (ITF)
    # 4. Score active zones using odds enhancers
    # 5. Generate trade plans for qualified setups
    # 6. Manage existing positions (move stops, take profits)
    # 7. Return trade signals
    raise NotImplementedError("Trade decision logic to be implemented")


# ============================================================================
# Rule functions (task B02)
#
# Every function below that reads a candle series takes ``as_of_idx``: the index of the
# last closed candle it may read (default: the last candle given). It never reads a
# candle after ``as_of_idx``, so its result at time T is the same whether or not the
# candles after T exist. tests/test_no_lookahead.py checks this for every one of them.
#
# Rule sources (sister repo, master):
#   spec      https://github.com/gitchrisqueen/trading-app/blob/master/wiki/TradingStrategyDoc_text_only.md
#   rulebook  https://github.com/gitchrisqueen/trading-app/blob/master/wiki/StrategyRulesFromDiagrams.md
#   JS reference https://github.com/gitchrisqueen/trading-app/tree/master/src/engine
# ============================================================================

# Freshness scores, image29: no return = 3, 1st retracement = 1.5, 2nd or more = 0
FRESHNESS_SCORE_FRESH = 3.0
FRESHNESS_SCORE_FIRST_RETRACEMENT = 1.5
FRESHNESS_SCORE_STALE = 0.0
# Strength and time scores, image24 and image31: Best 2, Good 1, Poor 0
STRENGTH_SCORES = (2.0, 1.0, 0.0)
TIME_SCORES = (2.0, 1.0, 0.0)
# Profit-zone scores, image17: Best 3, Good 1.5, Poor 0
PROFIT_ZONE_SCORES = (3.0, 1.5, 0.0)
# Maximum of the four enhancers that have diagrams: 3 + 2 + 2 + 3
MAX_ODDS_ENHANCER_SCORE = 10.0


def _as_of(candles: Any, as_of_idx: Optional[int]) -> int:
    """Index of the last candle a rule function may read; -1 for an empty series."""
    n = len(candles)
    if as_of_idx is None:
        return n - 1
    if as_of_idx < 0 or as_of_idx >= n:
        raise IndexError(f"as_of_idx {as_of_idx} is outside the {n} candles given")
    return as_of_idx


# ---------------------------------------------------------------------------
# Candles (spec section 3)
# ---------------------------------------------------------------------------

def is_exciting_candle(candle: Any, body_ratio: float = 0.50) -> bool:
    """Exciting when body > body_ratio x range (md). A zero-range candle is boring (spec 12 item 1)."""
    body, range_val = calculate_body_and_range(candle)
    return body > body_ratio * range_val


def identify_boring_candles(
    candles: Any,
    body_ratio: float = 0.50
) -> List[bool]:
    """Boring flags: body <= body_ratio x range, with body = |close - open| and range = high - low.

    Boring and exciting use one threshold, so every candle is exactly one of the two.
    """
    return [not is_exciting_candle(c, body_ratio) for c in candles]


def identify_exciting_candles(
    candles: Any,
    body_ratio: float = 0.50
) -> List[bool]:
    """Exciting flags: body > body_ratio x range."""
    return [is_exciting_candle(c, body_ratio) for c in candles]


def true_range(candles: Any, idx: int) -> float:
    """max(high - low, |high - previous close|, |low - previous close|); the first candle uses its range."""
    c = candles[idx]
    range_val = c['high'] - c['low']
    if idx == 0:
        return range_val
    prev_close = candles[idx - 1]['close']
    return max(range_val, abs(c['high'] - prev_close), abs(c['low'] - prev_close))


def average_true_range(candles: Any, as_of_idx: Optional[int] = None, period: int = 14) -> float:
    """ATR as of a candle: the simple mean of the last ``period`` true ranges.

    The source says ATR(14) and not how it is smoothed; simple is the spec's research
    default. With fewer candles it averages the ones there are; with none it is 0.
    """
    end = _as_of(candles, as_of_idx)
    if end < 0 or period < 1:
        return 0.0
    first = max(0, end - period + 1)
    return sum(true_range(candles, i) for i in range(first, end + 1)) / (end - first + 1)


# ---------------------------------------------------------------------------
# Zones (spec sections 4, 4.3, 5.1)
# ---------------------------------------------------------------------------

def _direction(candle: Any) -> int:
    """+1 for a rally candle (close above open), -1 for a drop candle, 0 for no body."""
    return (candle['close'] > candle['open']) - (candle['close'] < candle['open'])


def _check_zone_parameters(parameters: SupplyDemandParameters) -> DistalSpan:
    if parameters.proximal_mode != "base_body":
        raise ValueError(
            f"proximal_mode {parameters.proximal_mode!r} is not defined: image1 gives only 'base_body'"
        )
    for name in ("min_legin_candles", "min_base_candles", "min_legout_candles"):
        value = getattr(parameters, name)
        if not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be an integer of 1 or more")
    if not 0 <= parameters.invalidate_depth <= 1:
        raise ValueError("invalidate_depth must be between 0 and 1")
    return DistalSpan(parameters.distal_span)


def _zone_at(candles, exciting, first, last, n, parameters, distal_span) -> Optional[Zone]:
    """The zone whose base is the boring run candles[first..last], or None."""
    legin = 0
    k = first - 1
    while k >= 0 and exciting[k]:
        legin += 1
        k -= 1
    legout = 0
    k = last + 1
    while k < n and exciting[k]:
        legout += 1
        k += 1
    base_len = last - first + 1
    # image2: a leg-in of exciting candles, a base of boring candles, a leg-out of exciting candles
    if (legin < parameters.min_legin_candles or legout < parameters.min_legout_candles
            or base_len < parameters.min_base_candles):
        return None
    # image26: the leg-in ends at its LAST exciting candle; image4: the leg-out starts at its FIRST
    legin_dir = _direction(candles[first - 1])
    legout_dir = _direction(candles[last + 1])
    # image32, image13: DBR and RBD only; RBR and DBD need allow_continuation
    if legin_dir == legout_dir and not parameters.allow_continuation:
        return None
    # image2: a rally out gives demand, a drop out gives supply. Fixed here, never re-typed.
    zone_type = ZoneType.DEMAND if legout_dir > 0 else ZoneType.SUPPLY
    base = candles[first:last + 1]
    if distal_span == DistalSpan.ENTIRE_STRUCTURE:
        span = candles[first - 1:last + 2]  # last leg-in candle through first leg-out candle (image11)
    else:
        span = candles[first:last + 2]  # base plus the first leg-out candle (research default)
    if zone_type == ZoneType.DEMAND:
        proximal = max(max(c['open'], c['close']) for c in base)  # image1: highest base body
        distal = min(c['low'] for c in span)  # image1: lowest wick
    else:
        proximal = min(min(c['open'], c['close']) for c in base)  # mirror of image1
        distal = max(c['high'] for c in span)
    legout_start = last + 1
    legout_end = last + legout
    legout_candles = candles[legout_start:legout_end + 1]
    legout_range = max(c['high'] for c in legout_candles) - min(c['low'] for c in legout_candles)
    return Zone(
        zone_type=zone_type,
        proximal=proximal,
        distal=distal,
        created_at=legout_end,
        base_start_idx=first,
        base_end_idx=last,
        legout_end_idx=legout_end,
        base_len=base_len,
        legout_len=legout,
        legin_start_idx=first - legin,
        legin_len=legin,
        legout_start_idx=legout_start,
        pattern=("R" if legin_dir > 0 else "D") + "B" + ("R" if legout_dir > 0 else "D"),
        legout_range=legout_range,
        atr_at_base=average_true_range(candles, last, parameters.atr_period),
        as_of_idx=n - 1,
    )


def detect_zones_dbr_rbd(
    candles: Any,
    parameters: SupplyDemandParameters,
    as_of_idx: Optional[int] = None
) -> List[Zone]:
    """Every leg-in, base, leg-out structure in the candles up to ``as_of_idx`` (spec section 4).

    A base is a run of one or more boring candles. The leg-in is the run of exciting
    candles that ends at the base; the leg-out is the run that starts right after it and
    ends at the first boring candle (spec 12 item 3), or at ``as_of_idx`` while it is
    still running. Its candles need not all point the same way. No strength floor applies:
    the strength enhancer scores the leg-out (spec 12 item 5).

    Returns every structure found, invalidated or not; ``find_active_zones`` drops the
    invalidated ones and counts visits.
    """
    distal_span = _check_zone_parameters(parameters)
    end = _as_of(candles, as_of_idx)
    n = end + 1
    exciting = [is_exciting_candle(candles[i], parameters.boring_body_ratio) for i in range(n)]
    zones: List[Zone] = []
    i = 0
    while i < n:
        if exciting[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and not exciting[j + 1]:
            j += 1
        zone = _zone_at(candles, exciting, i, j, n, parameters, distal_span)
        if zone is not None:
            zones.append(zone)
        i = j + 1
    return zones


def compute_zone_lines_proximal_distal(
    zone_pattern: Tuple[int, int, int],
    candles: Any,
    zone_type: ZoneType,
    proximal_mode: str = "base_body",
    distal_span: DistalSpan = DistalSpan.BASE_PLUS_FIRST_LEGOUT
) -> Tuple[float, float]:
    """Proximal and distal lines (spec section 4.3, image1)

    Args:
        zone_pattern: (last leg-in candle, last base candle, first leg-out candle) indexes;
            the base runs from the candle after the last leg-in candle
        zone_type: SUPPLY or DEMAND
        proximal_mode: only "base_body" is defined (image1)
        distal_span: BASE_PLUS_FIRST_LEGOUT (default) or ENTIRE_STRUCTURE

    Demand: proximal = highest base body, distal = lowest wick of the distal span.
    Supply is the mirror.
    """
    if proximal_mode != "base_body":
        raise ValueError(f"proximal_mode {proximal_mode!r} is not defined: image1 gives only 'base_body'")
    last_legin, base_end, first_legout = zone_pattern
    base = candles[last_legin + 1:base_end + 1]
    if DistalSpan(distal_span) == DistalSpan.ENTIRE_STRUCTURE:
        span = candles[last_legin:first_legout + 1]
    else:
        span = candles[last_legin + 1:first_legout + 1]
    if zone_type == ZoneType.DEMAND:
        return max(max(c['open'], c['close']) for c in base), min(c['low'] for c in span)
    return min(min(c['open'], c['close']) for c in base), max(c['high'] for c in span)


def zone_invalidation_idx(
    zone: Zone,
    candles: Any,
    parameters: SupplyDemandParameters,
    as_of_idx: Optional[int] = None
) -> Optional[int]:
    """Index of the candle that invalidated the zone, or None (spec section 5.1)

    Research default, low confidence: the first close after the first leg-out candle that
    is beyond the distal line, or more than ``invalidate_depth`` of the zone height into
    the zone, measured from the proximal line. A close exactly at that depth keeps the
    zone. A wick beyond the distal line does not drop it. An invalidated zone is removed,
    never re-typed.
    """
    end = _as_of(candles, as_of_idx)
    demand = zone.zone_type == ZoneType.DEMAND
    height = abs(zone.proximal - zone.distal)
    for k in range(zone.legout_start_idx + 1, end + 1):
        close = candles[k]['close']
        if demand:
            depth = zone.proximal - close
            beyond_distal = close < zone.distal
        else:
            depth = close - zone.proximal
            beyond_distal = close > zone.distal
        if beyond_distal or (height > 0 and depth / height > parameters.invalidate_depth):
            return k
    return None


def zone_reached(zone: Zone, candle: Any) -> bool:
    """True when part of the candle's range lies inside the zone, between the proximal and
    distal lines (image28: touched or pierced; spec section 5: any wick inside the zone)."""
    bottom = min(zone.proximal, zone.distal)
    top = max(zone.proximal, zone.distal)
    return candle['low'] <= top and candle['high'] >= bottom


def count_zone_visits(
    zone: Zone,
    candles: Any,
    as_of_idx: Optional[int] = None,
    include_current_candle: bool = True
) -> int:
    """Retracements into the zone after its leg-out, up to ``as_of_idx`` (spec section 5)

    Research default, medium confidence: any wick inside the zone counts; consecutive
    candles that reach the zone are one visit. Counting starts after the last leg-out
    candle, so a leg-out candle's own wick is not a retracement.

    ``include_current_candle=False`` leaves out a visit that starts at ``as_of_idx``: the
    current candle reaching into the zone. The curve uses it: spec section 6 counts a price
    inside a fresh zone as High (supply) or Low (demand), so the candle that brings price
    into the zone does not by itself make the zone stale. A visit that started on an
    earlier candle counts. The odds-enhancer score counts every visit (image29).
    """
    end = _as_of(candles, as_of_idx)
    visits = 0
    inside = False
    for k in range(zone.legout_end_idx + 1, end + 1):
        reached = zone_reached(zone, candles[k])
        if reached and not inside:
            visits += 1
        inside = reached
    if not include_current_candle and end > zone.legout_end_idx and inside:
        if end - 1 <= zone.legout_end_idx or not zone_reached(zone, candles[end - 1]):
            visits -= 1  # the visit that holds price started on the current candle
    return visits


def is_zone_fresh(
    zone: Zone,
    candles: Any,
    current_idx: int
) -> bool:
    """Fresh = zero retracements as of ``current_idx`` (image28; spec 12 item 9).

    Pure: it reads candles up to ``current_idx`` and changes nothing on the zone.
    """
    return count_zone_visits(zone, candles, current_idx) == 0


def find_active_zones(
    candles: Any,
    parameters: SupplyDemandParameters,
    as_of_idx: Optional[int] = None
) -> List[Zone]:
    """Zones found up to ``as_of_idx`` that are not invalidated, with their visits counted.

    Each returned zone has ``freshness_touches`` set to its visits as of ``as_of_idx``.
    The zones are new objects; the candles are not changed.
    """
    end = _as_of(candles, as_of_idx)
    active = []
    for zone in detect_zones_dbr_rbd(candles, parameters, end):
        if zone_invalidation_idx(zone, candles, parameters, end) is not None:
            continue
        zone.freshness_touches = count_zone_visits(zone, candles, end)
        active.append(zone)
    return active


# ---------------------------------------------------------------------------
# Curve (spec section 6, image14), read on the HTF
# ---------------------------------------------------------------------------

def _nearest(zones: List[Zone], rank) -> Optional[Zone]:
    best = None
    best_key = None
    for zone in zones:
        tier, distance = rank(zone)
        # ties go to the newer zone
        key = (tier, distance, -zone.base_start_idx)
        if best_key is None or key < best_key:
            best, best_key = zone, key
    return best


def find_nearest_fresh_supply_above(
    current_price: float,
    zones_htf: List[Zone]
) -> Optional[Zone]:
    """Nearest fresh supply for the curve (spec section 6)

    Fresh = zero visits (``freshness_touches == 0``). A supply at or above price, or
    holding it (distal at or above price), comes first, nearest proximal line first. Only
    when there is none, a supply price has moved above (it stayed fresh because price
    gapped past it). Ties go to the newer zone.
    """
    supplies = [z for z in zones_htf if z.zone_type == ZoneType.SUPPLY and z.freshness_touches == 0]
    return _nearest(supplies, lambda z: (0, max(0.0, z.proximal - current_price))
                    if z.distal >= current_price else (1, current_price - z.distal))


def find_nearest_fresh_demand_below(
    current_price: float,
    zones_htf: List[Zone]
) -> Optional[Zone]:
    """Nearest fresh demand for the curve: the mirror of ``find_nearest_fresh_supply_above``."""
    demands = [z for z in zones_htf if z.zone_type == ZoneType.DEMAND and z.freshness_touches == 0]
    return _nearest(demands, lambda z: (0, max(0.0, current_price - z.proximal))
                    if z.distal <= current_price else (1, z.distal - current_price))


def find_nearest_fresh_zones_htf(
    candles: Any,
    current_price: float,
    parameters: SupplyDemandParameters,
    as_of_idx: Optional[int] = None
) -> Tuple[Optional[Zone], Optional[Zone]]:
    """(nearest fresh supply, nearest fresh demand) from the HTF candles up to ``as_of_idx``.

    For the curve a zone is fresh when no visit started before ``as_of_idx``: the current
    candle reaching into it does not count (spec section 6: price inside a fresh zone is High
    or Low). The returned zones carry that count in ``freshness_touches``.
    """
    end = _as_of(candles, as_of_idx)
    zones = find_active_zones(candles, parameters, end)
    for zone in zones:
        zone.freshness_touches = count_zone_visits(zone, candles, end, include_current_candle=False)
    return (find_nearest_fresh_supply_above(current_price, zones),
            find_nearest_fresh_demand_below(current_price, zones))


def classify_curve(
    current_price: float,
    supply_proximal: Optional[float],
    demand_proximal: Optional[float]
) -> CurveLocation:
    """Place a price between a supply and a demand proximal line (spec section 6)

    The range between the two proximal lines is split into thirds. Above the upper third
    line is HIGH (including above the supply proximal line), below the lower third line is
    LOW (including below the demand proximal line), and on or between the third lines is
    EQUILIBRIUM. A missing line, or a range that is not positive, is UNKNOWN.

    Returns a CurveLocation member, never a string.
    """
    if supply_proximal is None or demand_proximal is None:
        return CurveLocation.UNKNOWN
    total_range = supply_proximal - demand_proximal
    if not total_range > 0:
        return CurveLocation.UNKNOWN
    third = total_range / 3.0
    if current_price > supply_proximal - third:
        return CurveLocation.HIGH
    if current_price < demand_proximal + third:
        return CurveLocation.LOW
    return CurveLocation.EQUILIBRIUM


def curve_location(
    current_price: float,
    supply_zone_above: Optional[Zone],
    demand_zone_below: Optional[Zone]
) -> CurveLocation:
    """Curve placement from the nearest fresh supply and demand zones (spec section 6).

    With no fresh supply or no fresh demand the curve is UNKNOWN, which the decision
    table maps to Wait. There is no fallback to a zone that is not fresh.
    """
    return classify_curve(
        current_price,
        supply_zone_above.proximal if supply_zone_above is not None else None,
        demand_zone_below.proximal if demand_zone_below is not None else None,
    )


def curve_location_at(
    candles: Any,
    parameters: SupplyDemandParameters,
    as_of_idx: Optional[int] = None,
    price: Optional[float] = None
) -> CurveLocation:
    """The curve on the HTF candles as of ``as_of_idx``.

    ``price`` is the current price. Spec section 12 item 6 makes it the close of the last
    closed LTF candle; the caller passes that. When it is omitted, the close of the HTF
    candle at ``as_of_idx`` stands in for it. That stand-in is not the spec's rule; it is
    what a single-timeframe caller (and the golden fixtures, whose last HTF close is the
    price) can supply.
    """
    end = _as_of(candles, as_of_idx)
    if end < 0:
        return CurveLocation.UNKNOWN
    if price is None:
        price = candles[end]['close']
    supply, demand = find_nearest_fresh_zones_htf(candles, price, parameters, end)
    return curve_location(price, supply, demand)


# ---------------------------------------------------------------------------
# Trend (spec section 7, images 35, 7, 10), read on the ITF
# ---------------------------------------------------------------------------

def find_confirmed_pivots(
    candles: Any,
    pivot_len: int = 2,
    count: int = 2,
    side: str = "high",
    as_of_idx: Optional[int] = None
) -> List[int]:
    """Indexes of the last ``count`` confirmed pivots of one side, oldest first.

    A pivot high is strictly higher than the ``pivot_len`` candles on its left and not
    lower than the ``pivot_len`` candles on its right, so a flat top is one pivot, its
    first candle. A pivot low is the mirror. The newest ``pivot_len`` candles before
    ``as_of_idx`` cannot be pivots yet: the swing in progress is not counted.
    """
    if side not in ("high", "low"):
        raise ValueError("side must be 'high' or 'low'")
    end = _as_of(candles, as_of_idx)
    found: List[int] = []
    i = end - pivot_len
    while i >= pivot_len and len(found) < count:
        value = candles[i][side]
        is_pivot = True
        for k in range(1, pivot_len + 1):
            if side == "high":
                is_pivot = candles[i - k]['high'] < value and candles[i + k]['high'] <= value
            else:
                is_pivot = candles[i - k]['low'] > value and candles[i + k]['low'] >= value
            if not is_pivot:
                break
        if is_pivot:
            found.insert(0, i)
        i -= 1
    return found


def _classify_pivots(highs: List[float], lows: List[float], tolerance: float) -> TrendDirection:
    """Up: higher lows with highs not falling beyond the tolerance. Down: lower highs with lows
    not rising beyond it. Everything else is Sideways (spec section 7)."""
    higher_lows = lows[1] - lows[0] > tolerance
    lower_highs = highs[0] - highs[1] > tolerance
    if higher_lows and not lower_highs:
        return TrendDirection.UP
    if lower_highs and not higher_lows:
        return TrendDirection.DOWN
    return TrendDirection.SIDEWAYS


def trend_direction_itf(
    candles: Any,
    current_idx: int,
    parameters: SupplyDemandParameters
) -> TrendDirection:
    """Trend from the last 2 confirmed pivot highs and 2 confirmed pivot lows (spec section 7)

    "Relatively equal" means within ``equal_tolerance_atr`` x ATR(``atr_period``) as of
    ``current_idx``. With fewer than 2 pivots of a side the trend is UNKNOWN (Wait); the
    previous trend is not kept. Reads candles up to ``current_idx`` only.
    """
    end = _as_of(candles, current_idx)
    if end < 0:
        return TrendDirection.UNKNOWN
    high_idx = find_confirmed_pivots(candles, parameters.pivot_len, 2, "high", end)
    low_idx = find_confirmed_pivots(candles, parameters.pivot_len, 2, "low", end)
    if len(high_idx) < 2 or len(low_idx) < 2:
        return TrendDirection.UNKNOWN
    tolerance = parameters.equal_tolerance_atr * average_true_range(candles, end, parameters.atr_period)
    return _classify_pivots(
        [candles[i]['high'] for i in high_idx],
        [candles[i]['low'] for i in low_idx],
        max(0.0, tolerance),
    )


def classify_trend(
    pivot_highs: List[int],
    pivot_lows: List[int],
    candles: Any,
    tolerance: Optional[float] = None,
    atr_period: int = 14,
    equal_tolerance_atr: float = 0.25,
    as_of_idx: Optional[int] = None,
    pivot_len: int = 2
) -> TrendDirection:
    """Classify the last 2 of the given pivot highs and lows (spec section 7).

    ``tolerance`` defaults to ``equal_tolerance_atr`` x ATR as of ``as_of_idx`` (default: the
    last candle given). A pivot at index i is confirmed only once the ``pivot_len`` candles
    after it have closed, so only pivots with i <= as_of_idx - pivot_len are used, whatever
    list the caller passes. Fewer than 2 pivots of a side gives UNKNOWN. Returns a
    TrendDirection member, never a string.
    """
    end = _as_of(candles, as_of_idx)
    last_confirmed = end - pivot_len
    highs = [i for i in pivot_highs if i <= last_confirmed]
    lows = [i for i in pivot_lows if i <= last_confirmed]
    if len(highs) < 2 or len(lows) < 2:
        return TrendDirection.UNKNOWN
    if tolerance is None:
        tolerance = equal_tolerance_atr * average_true_range(candles, end, atr_period)
    return _classify_pivots(
        [candles[i]['high'] for i in highs[-2:]],
        [candles[i]['low'] for i in lows[-2:]],
        max(0.0, tolerance),
    )


# ---------------------------------------------------------------------------
# Decision table (rulebook section 8, image5) and gating
# ---------------------------------------------------------------------------

_C, _T, _Z, _A = CurveLocation, TrendDirection, ZoneType, Action

# Image5, all 18 cells, as data. Do not rebuild it from a rule (spec section 8).
DECISION_TABLE: Dict[Tuple[CurveLocation, ZoneType, TrendDirection], Action] = {
    # High in the Curve
    (_C.HIGH, _Z.SUPPLY, _T.DOWN): _A.SELL,
    (_C.HIGH, _Z.SUPPLY, _T.SIDEWAYS): _A.SELL,
    (_C.HIGH, _Z.SUPPLY, _T.UP): _A.SELL,
    (_C.HIGH, _Z.DEMAND, _T.DOWN): _A.WAIT,
    (_C.HIGH, _Z.DEMAND, _T.SIDEWAYS): _A.WAIT,
    (_C.HIGH, _Z.DEMAND, _T.UP): _A.WAIT,
    # Equilibrium
    (_C.EQUILIBRIUM, _Z.SUPPLY, _T.DOWN): _A.SELL,
    (_C.EQUILIBRIUM, _Z.SUPPLY, _T.SIDEWAYS): _A.SELL,
    (_C.EQUILIBRIUM, _Z.SUPPLY, _T.UP): _A.WAIT,
    (_C.EQUILIBRIUM, _Z.DEMAND, _T.DOWN): _A.WAIT,
    (_C.EQUILIBRIUM, _Z.DEMAND, _T.SIDEWAYS): _A.BUY,
    (_C.EQUILIBRIUM, _Z.DEMAND, _T.UP): _A.BUY,
    # Low in the Curve
    (_C.LOW, _Z.SUPPLY, _T.DOWN): _A.WAIT,
    (_C.LOW, _Z.SUPPLY, _T.SIDEWAYS): _A.WAIT,
    (_C.LOW, _Z.SUPPLY, _T.UP): _A.WAIT,
    (_C.LOW, _Z.DEMAND, _T.DOWN): _A.BUY,
    (_C.LOW, _Z.DEMAND, _T.SIDEWAYS): _A.BUY,
    (_C.LOW, _Z.DEMAND, _T.UP): _A.BUY,
}


def decide_action(curve: Any, zone_type: Any, trend: Any) -> Action:
    """The image5 cell for a curve, zone type and trend.

    Inputs may be enum members or strings of any case ("LOW", "low", "EQ"); they are
    turned into enum members first, and the lookup compares members. An unknown or
    unrecognised curve, trend or zone type is Wait (spec 12 item 34). Never raises.
    """
    key = (coerce_curve(curve), coerce_zone_type(zone_type), coerce_trend(trend))
    return DECISION_TABLE.get(key, Action.WAIT)


def should_allow_trade(
    zone: Zone,
    curve_state: Any,
    trend_state: Any,
    base_score: float,
    parameters: SupplyDemandParameters
) -> Tuple[bool, float]:
    """Gate a zone by the decision table (image5)

    Allowed when the table says Buy for a demand zone or Sell for a supply zone, and the
    variant allows that side (``long_only`` blocks every Sell). ``curve_state`` and
    ``trend_state`` may be enum members or strings of any case; they are compared as
    members, so "LOW", "low" and CurveLocation.LOW gate the same way.

    The score is returned unchanged: the minimum-score check is ``entry_for_score``. (The
    old Equilibrium score bonus and trend-alignment switches are not in the source.)
    """
    action = decide_action(curve_state, zone.zone_type, trend_state)
    wanted = Action.BUY if zone.zone_type == ZoneType.DEMAND else Action.SELL
    allowed = action == wanted
    if allowed and parameters.long_only and action == Action.SELL:
        allowed = False
    return allowed, base_score


def entry_for_score(score: float, parameters: SupplyDemandParameters) -> Optional[EntryMode]:
    """The entry a score allows, or None to skip (spec section 9)

    THRESHOLD (default): ``parameters.entry_mode`` when score >= ``min_setup_score`` (8).
    SEIDEN: >= 9 is a limit entry, >= 8 a confirmation entry, otherwise skip.
    """
    mode = ScoreMode(parameters.score_mode)
    if mode == ScoreMode.SEIDEN:
        if score >= parameters.seiden_limit_min_score:
            return EntryMode.LIMIT
        if score >= parameters.seiden_confirmation_min_score:
            return EntryMode.CONFIRMATION
        return None
    return EntryMode(parameters.entry_mode) if score >= parameters.min_setup_score else None


def decide_entry(
    zone_type: Any,
    curve: Any,
    trend: Any,
    score: float,
    parameters: SupplyDemandParameters
) -> Tuple[Action, Optional[EntryMode]]:
    """Decision table, variant and minimum score together: (action, entry) or (WAIT, None)."""
    zone_type = coerce_zone_type(zone_type)
    action = decide_action(curve, zone_type, trend)
    if action == Action.WAIT or (parameters.long_only and action == Action.SELL):
        return Action.WAIT, None
    entry = entry_for_score(score, parameters)
    if entry is None:
        return Action.WAIT, None
    return action, entry


# ---------------------------------------------------------------------------
# Odds enhancers (spec section 9; images 29, 24, 31, 17)
# ---------------------------------------------------------------------------

def freshness_score(visits: int) -> float:
    """image29: 0 retracements = 3, 1 = 1.5, 2 or more = 0."""
    if visits <= 0:
        return FRESHNESS_SCORE_FRESH
    if visits == 1:
        return FRESHNESS_SCORE_FIRST_RETRACEMENT
    return FRESHNESS_SCORE_STALE


def legout_strength_score(zone: Zone, parameters: SupplyDemandParameters) -> float:
    """Leg-out range in ATR units (research default; the md's angles depend on chart scale)

    range >= ``strength_best_atr`` x ATR = 2, >= ``strength_good_atr`` x ATR = 1, else 0.
    ATR is taken at the last base candle, before the leg-out. An ATR of 0 scores 0.
    """
    if zone.atr_at_base <= 0:
        return STRENGTH_SCORES[2]
    ratio = zone.legout_range / zone.atr_at_base
    if ratio >= parameters.strength_best_atr:
        return STRENGTH_SCORES[0]
    if ratio >= parameters.strength_good_atr:
        return STRENGTH_SCORES[1]
    return STRENGTH_SCORES[2]


def time_in_base_score(base_len: int, parameters: SupplyDemandParameters) -> float:
    """md, image31: 3 or fewer base candles = 2, 4 to 6 = 1, more than 6 = 0."""
    if base_len <= parameters.base_time_best:
        return TIME_SCORES[0]
    if base_len <= parameters.base_time_good:
        return TIME_SCORES[1]
    return TIME_SCORES[2]


def profit_zone_score(reward: float, risk: float, parameters: SupplyDemandParameters) -> float:
    """image17: reward/risk >= 3 = 3, >= 2 = 1.5, below 2 = 0. Exactly 2 is Good (spec 12 item 16)."""
    if risk <= 0:
        return PROFIT_ZONE_SCORES[2]
    ratio = reward / risk
    if ratio >= parameters.profit_best_r:
        return PROFIT_ZONE_SCORES[0]
    if ratio >= parameters.profit_good_r:
        return PROFIT_ZONE_SCORES[1]
    return PROFIT_ZONE_SCORES[2]


def find_opposing_fresh_zone(zone: Zone, zones: List[Zone]) -> Optional[Zone]:
    """The nearest fresh zone of the other type beyond the zone's proximal line: for a demand,
    the fresh supply with the lowest proximal line above it; for a supply, the mirror."""
    if zone.zone_type == ZoneType.DEMAND:
        candidates = [z for z in zones if z.zone_type == ZoneType.SUPPLY and z.freshness_touches == 0
                      and z.proximal > zone.proximal]
        return min(candidates, key=lambda z: z.proximal, default=None)
    candidates = [z for z in zones if z.zone_type == ZoneType.DEMAND and z.freshness_touches == 0
                  and z.proximal < zone.proximal]
    return max(candidates, key=lambda z: z.proximal, default=None)


def odds_enhancer_breakdown(
    zone: Zone,
    parameters: SupplyDemandParameters,
    opposing_zone: Optional[Zone] = None
) -> Dict[str, float]:
    """The four enhancer scores and their total (maximum 10)

    Freshness, strength and time are scored on the zone; the profit zone per trade: reward
    from the zone's proximal line (entry) to the opposing fresh zone's proximal line, risk
    the zone height (image17 draws risk as the zone height). No opposing zone scores 0.
    ``zone.freshness_touches`` must be the visits as of the decision time
    (``find_active_zones`` sets it).
    """
    scores = {
        "freshness": freshness_score(zone.freshness_touches),
        "strength": legout_strength_score(zone, parameters),
        "time": time_in_base_score(zone.base_len, parameters),
        "profit_zone": 0.0,
    }
    if opposing_zone is not None:
        scores["profit_zone"] = profit_zone_score(
            abs(opposing_zone.proximal - zone.proximal), abs(zone.proximal - zone.distal), parameters
        )
    scores["total"] = scores["freshness"] + scores["strength"] + scores["time"] + scores["profit_zone"]
    return scores


def odds_enhancer_score(
    zone: Zone,
    current_price: float,
    curve_loc: Any,
    trend_dir: Any,
    parameters: SupplyDemandParameters,
    opposing_zone: Optional[Zone] = None
) -> float:
    """Total odds-enhancer score (0 to 10). See ``odds_enhancer_breakdown``.

    ``current_price``, ``curve_loc`` and ``trend_dir`` are not used: the curve and trend
    choose the action through the decision table, not the score (spec section 9). They
    stay in the signature for older callers.
    """
    return odds_enhancer_breakdown(zone, parameters, opposing_zone)["total"]


# ============================================================================
# Trade Planning and Execution
# ============================================================================



def build_trade_plan(
    zone: Zone,
    current_price: float,
    account_size: float,
    parameters: SupplyDemandParameters,
    opposing_zone: Optional[Zone] = None,
    score: float = 0.0
) -> Optional[TradePlan]:
    """Build complete trade plan (SET: Stop, Entry, Target) for a zone
    
    Creates a trade plan including entry price, stop loss, take profit target,
    and position sizing based on risk management rules.
    
    Args:
        zone: Zone to trade
        current_price: Current price
        account_size: Current account size for position sizing
        parameters: Strategy parameters
        opposing_zone: Nearest opposing zone (for target placement)
        score: Odds enhancer score for this setup
    
    Returns:
        TradePlan object or None if plan is invalid
    
    Rules (V1 Policy):
        - Entry: At proximal line (limit order)
        - Stop: Beyond distal line (with buffer)
        - Target: Opposing zone proximal if available_R >= 3.0, else skip trade
        - If no opposing zone: Minimum 3R target
        - Position size: 2% risk rule
    """
    # Entry at proximal line
    entry_price = zone.proximal
    
    # Stop beyond distal with buffer
    if zone.zone_type == ZoneType.DEMAND:
        # Long position: stop below distal
        stop_loss = zone.distal * (1 - parameters.stop_buffer_pct)
        is_long = True
    else:
        # Short position: stop above distal
        stop_loss = zone.distal * (1 + parameters.stop_buffer_pct)
        is_long = False
    
    # Calculate risk
    risk = abs(entry_price - stop_loss)
    
    if risk <= 0:
        return None  # Invalid trade plan
    
    # V1 Policy: Check available R to opposing zone first
    if opposing_zone is not None:
        # Calculate available R to opposing zone proximal
        if zone.zone_type == ZoneType.DEMAND:
            # Long: opposing zone is supply above
            max_reward = abs(opposing_zone.proximal - entry_price)
        else:
            # Short: opposing zone is demand below
            max_reward = abs(entry_price - opposing_zone.proximal)
        
        available_r = max_reward / risk
        
        # V1 Policy: Skip trade if available_R < 3.0
        if available_r < parameters.min_reward_risk:
            return None  # Insufficient R available to opposing zone
        
        # V1 Policy: Target at opposing zone proximal (available_R >= 3.0)
        take_profit = opposing_zone.proximal
    else:
        # No opposing zone: use minimum 3R target
        min_target_distance = risk * parameters.min_reward_risk
        
        if zone.zone_type == ZoneType.DEMAND:
            # Long: target above entry
            take_profit = entry_price + min_target_distance
        else:
            # Short: target below entry
            take_profit = entry_price - min_target_distance
    
    # Calculate R multiple for this target
    reward = abs(take_profit - entry_price)
    r_multiple = reward / risk
    
    # Enforce minimum 3R requirement (should always pass given logic above)
    if r_multiple < parameters.min_reward_risk:
        return None  # Does not meet minimum R:R
    
    # Calculate position size using risk percentage rule
    pos_size = position_size(account_size, entry_price, stop_loss, parameters.risk_pct)
    
    # Calculate dollar amounts
    risk_amount = account_size * parameters.risk_pct
    reward_amount = pos_size * reward
    
    # Create trade plan
    trade_plan = TradePlan(
        zone=zone,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        position_size=pos_size,
        risk_amount=risk_amount,
        reward_amount=reward_amount,
        r_multiple=r_multiple,
        score=score
    )
    
    return trade_plan




def position_size(
    account_size: float,
    entry_price: float,
    stop_loss: float,
    risk_pct: float = 0.02
) -> float:
    """Calculate position size based on risk management rules
    
    Uses the 2% rule: risk no more than 2% of account per trade.
    
    Args:
        account_size: Current account value
        entry_price: Planned entry price
        stop_loss: Planned stop loss price
        risk_pct: Risk percentage (default 0.02 = 2%)
    
    Returns:
        Position size in units
    
    Formula:
        risk_amount = account_size * risk_pct
        risk_per_unit = abs(entry_price - stop_loss)
        position_size = risk_amount / risk_per_unit
    """
    # Calculate risk amount
    risk_amount = account_size * risk_pct
    
    # Calculate risk per unit
    risk_per_unit = abs(entry_price - stop_loss)
    
    # Avoid division by zero
    if risk_per_unit <= 0:
        return 0.0
    
    # Calculate position size
    pos_size = risk_amount / risk_per_unit
    
    return pos_size




def calculate_r_multiple(
    entry_price: float,
    current_price: float,
    stop_loss: float,
    is_long: bool
) -> float:
    """Calculate current R multiple for a position
    
    R multiple represents profit/loss as a multiple of initial risk.
    
    Args:
        entry_price: Entry price
        current_price: Current price
        stop_loss: Stop loss price
        is_long: True for long position, False for short
    
    Returns:
        R multiple (positive = profit, negative = loss)
    
    Formula:
        risk = abs(entry_price - stop_loss)
        profit = (current_price - entry_price) if long else (entry_price - current_price)
        r_multiple = profit / risk
    """
    risk = abs(entry_price - stop_loss)
    
    if risk <= 0:
        return 0.0
    
    if is_long:
        profit = current_price - entry_price
    else:
        profit = entry_price - current_price
    
    r_multiple = profit / risk
    
    return r_multiple




def calculate_body_and_range(
    candle: Any
) -> Tuple[float, float]:
    """Calculate candle body and range
    
    Args:
        candle: Single OHLC candle with 'open', 'close', 'high', 'low' attributes
    
    Returns:
        Tuple of (body, range)
    
    Formula:
        body = abs(close - open)
        range = high - low
    """
    body = abs(candle['close'] - candle['open'])
    range_val = candle['high'] - candle['low']
    return body, range_val




def detect_pivot_highs_lows(
    candles: Any,
    lookback: int = 5,
    as_of_idx: Optional[int] = None
) -> Tuple[List[int], List[int]]:
    """Detect pivot high and low points in price data
    
    A pivot high is a local maximum with lower highs on both sides.
    A pivot low is a local minimum with higher lows on both sides.
    
    Args:
        candles: OHLC candle data
        lookback: Number of candles to look back/forward for confirmation
        as_of_idx: last candle that may be read (default: the last candle given). Only
            pivots confirmed by then (index <= as_of_idx - lookback) are returned.
    
    Returns:
        Tuple of (pivot_high_indices, pivot_low_indices)

    Older strict-both-sides pivot rule, kept for the CSV backtester. The rulebook trend uses
    ``find_confirmed_pivots``.
    """
    pivot_highs = []
    pivot_lows = []
    n = _as_of(candles, as_of_idx) + 1
    
    # Need at least lookback*2 + 1 candles to detect a pivot
    if n < lookback * 2 + 1:
        return pivot_highs, pivot_lows
    
    # Scan for pivots (cannot detect in first/last 'lookback' candles)
    for i in range(lookback, n - lookback):
        current_high = candles[i]['high']
        current_low = candles[i]['low']
        
        # Check for pivot high
        is_pivot_high = True
        for j in range(1, lookback + 1):
            # Check both left and right sides
            if candles[i - j]['high'] >= current_high or candles[i + j]['high'] >= current_high:
                is_pivot_high = False
                break
        
        if is_pivot_high:
            pivot_highs.append(i)
        
        # Check for pivot low
        is_pivot_low = True
        for j in range(1, lookback + 1):
            # Check both left and right sides
            if candles[i - j]['low'] <= current_low or candles[i + j]['low'] <= current_low:
                is_pivot_low = False
                break
        
        if is_pivot_low:
            pivot_lows.append(i)
    
    return pivot_highs, pivot_lows




def detect_pivot_highs_lows_bounded(
    candles: Any,
    start_idx: int,
    end_idx: int,
    lookback: int = 5
) -> Tuple[List[int], List[int]]:
    """Detect pivot high and low points in bounded window (no slicing)
    
    OPTIMIZED version that works on bounded indices without creating slices.
    
    Args:
        candles: Full OHLC candle list (not sliced)
        start_idx: Start of window (inclusive)
        end_idx: End of window (exclusive)
        lookback: Number of candles to look back/forward for confirmation
    
    Returns:
        Tuple of (pivot_high_indices, pivot_low_indices) - absolute indices in candles
    """
    pivot_highs = []
    pivot_lows = []
    
    # Validate window
    if start_idx < 0 or end_idx > len(candles) or start_idx >= end_idx:
        return pivot_highs, pivot_lows
    
    # Need at least lookback*2 + 1 candles in window
    window_size = end_idx - start_idx
    if window_size < lookback * 2 + 1:
        return pivot_highs, pivot_lows
    
    # Scan for pivots in window (cannot detect in first/last 'lookback' candles of window)
    for i in range(start_idx + lookback, end_idx - lookback):
        current_high = candles[i]['high']
        current_low = candles[i]['low']
        
        # Check for pivot high
        is_pivot_high = True
        for j in range(1, lookback + 1):
            # Check both left and right sides
            if candles[i - j]['high'] >= current_high or candles[i + j]['high'] >= current_high:
                is_pivot_high = False
                break
        
        if is_pivot_high:
            pivot_highs.append(i)
        
        # Check for pivot low
        is_pivot_low = True
        for j in range(1, lookback + 1):
            # Check both left and right sides
            if candles[i - j]['low'] <= current_low or candles[i + j]['low'] <= current_low:
                is_pivot_low = False
                break
        
        if is_pivot_low:
            pivot_lows.append(i)
    
    return pivot_highs, pivot_lows





# ============================================================================
# RTF Entry Refinement Functions
# ============================================================================


def check_bullish_engulfing(
    candles: Any,
    current_idx: int,
    lookback: int = 2
) -> bool:
    """Check for bullish engulfing pattern inside zone
    
    A bullish engulfing occurs when current candle's body engulfs the previous candle's body.
    
    Args:
        candles: OHLC candle data
        current_idx: Current candle index
        lookback: Number of previous candles to check (default 2)
    
    Returns:
        True if bullish engulfing pattern detected, False otherwise
    
    Rule:
        - Previous candle: bearish (close < open)
        - Current candle: bullish (close > open)
        - Current candle body engulfs previous: current_close > prev_open AND current_open < prev_close
    """
    if current_idx < 1:
        return False
    
    # Get current and previous candle
    current = candles[current_idx]
    previous = candles[current_idx - 1]
    
    # Check if previous candle is bearish
    prev_bearish = previous['close'] < previous['open']
    
    # Check if current candle is bullish
    curr_bullish = current['close'] > current['open']
    
    # Check if current body engulfs previous body
    engulfs = (current['close'] > previous['open'] and 
               current['open'] < previous['close'])
    
    return prev_bearish and curr_bullish and engulfs


def check_bearish_engulfing(
    candles: Any,
    current_idx: int,
    lookback: int = 2
) -> bool:
    """Check for bearish engulfing pattern inside zone
    
    A bearish engulfing occurs when current candle's body engulfs the previous candle's body.
    
    Args:
        candles: OHLC candle data
        current_idx: Current candle index
        lookback: Number of previous candles to check (default 2)
    
    Returns:
        True if bearish engulfing pattern detected, False otherwise
    
    Rule:
        - Previous candle: bullish (close > open)
        - Current candle: bearish (close < open)
        - Current candle body engulfs previous: current_close < prev_open AND current_open > prev_close
    """
    if current_idx < 1:
        return False
    
    # Get current and previous candle
    current = candles[current_idx]
    previous = candles[current_idx - 1]
    
    # Check if previous candle is bullish
    prev_bullish = previous['close'] > previous['open']
    
    # Check if current candle is bearish
    curr_bearish = current['close'] < current['open']
    
    # Check if current body engulfs previous body
    engulfs = (current['close'] < previous['open'] and 
               current['open'] > previous['close'])
    
    return prev_bullish and curr_bearish and engulfs


def check_bullish_rejection(
    candles: Any,
    current_idx: int,
    zone_bottom: float,
    zone_top: float,
    lookback: int = 2,
    min_wick_ratio: float = 0.40,
    max_body_ratio: float = 0.50,
    require_close_in_direction: bool = True,
    require_touch_zone: bool = True
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Check for bullish rejection wick from zone boundary
    
    A bullish rejection occurs when price drops into the zone but closes
    significantly above the low, showing buying pressure at the zone.
    
    Args:
        candles: OHLC candle data
        current_idx: Current candle index
        zone_bottom: Bottom of the zone (distal for demand)
        zone_top: Top of the zone (proximal for demand)
        lookback: Number of previous candles to check
        min_wick_ratio: Minimum wick/range ratio (default 0.40 = 40%)
        max_body_ratio: Maximum body/range ratio (default 0.50 = 50%)
        require_close_in_direction: Require close in directional half (default True)
        require_touch_zone: Require candle to touch zone boundary (default True)
    
    Returns:
        Tuple of (passed: bool, debug_info: Optional[Dict])
        - passed: True if bullish rejection detected, False otherwise
        - debug_info: Dict with computed metrics and failure reason if passed=False, None if passed=True
    
    Rule:
        - Candle low touches or enters zone (if require_touch_zone=True)
        - Candle closes in upper half of range (if require_close_in_direction=True)
        - Lower wick is at least min_wick_ratio of total range
        - Body is at most max_body_ratio of total range
    """
    if current_idx < 0:
        return False, {"reason": "invalid_index", "current_idx": current_idx}
    
    current = candles[current_idx]
    
    # Calculate candle metrics
    candle_range = current['high'] - current['low']
    if candle_range == 0:
        return False, {
            "reason": "zero_range",
            "candle": current,
            "range": 0.0
        }
    
    # Calculate all metrics for debug output
    body = abs(current['close'] - current['open'])
    body_ratio = body / candle_range
    lower_wick = min(current['open'], current['close']) - current['low']
    wick_ratio = lower_wick / candle_range
    close_position = (current['close'] - current['low']) / candle_range
    touched_zone = current['low'] <= zone_top
    
    # Build debug info
    debug_info = {
        "candle": current,
        "range": candle_range,
        "body": body,
        "body_ratio": body_ratio,
        "wick": lower_wick,
        "wick_ratio": wick_ratio,
        "close_position": close_position,
        "zone_bottom": zone_bottom,
        "zone_top": zone_top,
        "touched_zone": touched_zone,
    }
    
    # Check if low touched zone (if required)
    if require_touch_zone and not touched_zone:
        debug_info["reason"] = "didnt_touch_zone"
        debug_info["required_touch"] = True
        return False, debug_info
    
    # Check if close is in upper half of range (if required)
    if require_close_in_direction and close_position < 0.5:
        debug_info["reason"] = "close_not_in_direction"
        debug_info["required_close_position"] = ">= 0.5"
        return False, debug_info
    
    # Check body ratio (reject if body too large)
    if body_ratio > max_body_ratio:
        debug_info["reason"] = "body_too_large"
        debug_info["max_body_ratio"] = max_body_ratio
        return False, debug_info
    
    # Check lower wick ratio (require minimum wick)
    if wick_ratio < min_wick_ratio:
        debug_info["reason"] = "wick_too_small"
        debug_info["min_wick_ratio"] = min_wick_ratio
        return False, debug_info
    
    # All checks passed
    return True, None


def check_bearish_rejection(
    candles: Any,
    current_idx: int,
    zone_bottom: float,
    zone_top: float,
    lookback: int = 2,
    min_wick_ratio: float = 0.40,
    max_body_ratio: float = 0.50,
    require_close_in_direction: bool = True,
    require_touch_zone: bool = True
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Check for bearish rejection wick from zone boundary
    
    A bearish rejection occurs when price rises into the zone but closes
    significantly below the high, showing selling pressure at the zone.
    
    Args:
        candles: OHLC candle data
        current_idx: Current candle index
        zone_bottom: Bottom of the zone (proximal for supply)
        zone_top: Top of the zone (distal for supply)
        lookback: Number of previous candles to check
        min_wick_ratio: Minimum wick/range ratio (default 0.40 = 40%)
        max_body_ratio: Maximum body/range ratio (default 0.50 = 50%)
        require_close_in_direction: Require close in directional half (default True)
        require_touch_zone: Require candle to touch zone boundary (default True)
    
    Returns:
        Tuple of (passed: bool, debug_info: Optional[Dict])
        - passed: True if bearish rejection detected, False otherwise
        - debug_info: Dict with computed metrics and failure reason if passed=False, None if passed=True
    
    Rule:
        - Candle high touches or enters zone (if require_touch_zone=True)
        - Candle closes in lower half of range (if require_close_in_direction=True)
        - Upper wick is at least min_wick_ratio of total range
        - Body is at most max_body_ratio of total range
    """
    if current_idx < 0:
        return False, {"reason": "invalid_index", "current_idx": current_idx}
    
    current = candles[current_idx]
    
    # Calculate candle metrics
    candle_range = current['high'] - current['low']
    if candle_range == 0:
        return False, {
            "reason": "zero_range",
            "candle": current,
            "range": 0.0
        }
    
    # Calculate all metrics for debug output
    body = abs(current['close'] - current['open'])
    body_ratio = body / candle_range
    upper_wick = current['high'] - max(current['open'], current['close'])
    wick_ratio = upper_wick / candle_range
    close_position = (current['close'] - current['low']) / candle_range
    touched_zone = current['high'] >= zone_bottom
    
    # Build debug info
    debug_info = {
        "candle": current,
        "range": candle_range,
        "body": body,
        "body_ratio": body_ratio,
        "wick": upper_wick,
        "wick_ratio": wick_ratio,
        "close_position": close_position,
        "zone_bottom": zone_bottom,
        "zone_top": zone_top,
        "touched_zone": touched_zone,
    }
    
    # Check if high touched zone (if required)
    if require_touch_zone and not touched_zone:
        debug_info["reason"] = "didnt_touch_zone"
        debug_info["required_touch"] = True
        return False, debug_info
    
    # Check if close is in lower half of range (if required)
    if require_close_in_direction and close_position > 0.5:
        debug_info["reason"] = "close_not_in_direction"
        debug_info["required_close_position"] = "<= 0.5"
        return False, debug_info
    
    # Check body ratio (reject if body too large)
    if body_ratio > max_body_ratio:
        debug_info["reason"] = "body_too_large"
        debug_info["max_body_ratio"] = max_body_ratio
        return False, debug_info
    
    # Check upper wick ratio (require minimum wick)
    if wick_ratio < min_wick_ratio:
        debug_info["reason"] = "wick_too_small"
        debug_info["min_wick_ratio"] = min_wick_ratio
        return False, debug_info
    
    # All checks passed
    return True, None


def check_bullish_micro_break(
    candles: Any,
    current_idx: int,
    lookback: int = 2
) -> bool:
    """Check for bullish micro structure break
    
    LONG confirmation: current candle close > previous candle high
    
    Args:
        candles: OHLC candle data
        current_idx: Current candle index
        lookback: Number of previous candles to check
    
    Returns:
        True if bullish micro break detected, False otherwise
    
    Rule:
        Current close > previous high (breaking above recent structure)
    """
    if current_idx < 1:
        return False
    
    current = candles[current_idx]
    previous = candles[current_idx - 1]
    
    return current['close'] > previous['high']


def check_bearish_micro_break(
    candles: Any,
    current_idx: int,
    lookback: int = 2
) -> bool:
    """Check for bearish micro structure break
    
    SHORT confirmation: current candle close < previous candle low
    
    Args:
        candles: OHLC candle data
        current_idx: Current candle index
        lookback: Number of previous candles to check
    
    Returns:
        True if bearish micro break detected, False otherwise
    
    Rule:
        Current close < previous low (breaking below recent structure)
    """
    if current_idx < 1:
        return False
    
    current = candles[current_idx]
    previous = candles[current_idx - 1]
    
    return current['close'] < previous['low']


def check_rtf_refinement(
    candles: Any,
    current_idx: int,
    zone: Zone,
    polarity: ZoneType,
    parameters: SupplyDemandParameters
) -> Tuple[bool, Optional[str], Optional[Dict[str, Any]]]:
    """Check if RTF entry refinement criteria are met
    
    This is the main RTF refinement function that checks if a zone setup
    passes the configured refinement rule. It uses CURRENT POLARITY (time-relative)
    rather than original zone type.
    
    Args:
        candles: LTF candle data (use current + lookback candles only)
        current_idx: Current candle index
        zone: Zone being evaluated
        polarity: Current polarity of the zone (DEMAND for LONG, SUPPLY for SHORT)
        parameters: Strategy parameters with rtf_refinement settings
    
    Returns:
        Tuple of (passed: bool, failure_reason: Optional[str], debug_info: Optional[Dict])
        - passed: True if refinement passes (allow order placement), False otherwise
        - failure_reason: Reason for failure if passed is False, None otherwise
          Possible reasons: "insufficient_candles", "rejection_rule", "wrong_side"
        - debug_info: Dict with computed metrics and failure details, or None if passed
    
    Behavior:
        - If rtf_refinement_enabled is False: always return (True, None, None) (no filtering)
        - If enabled: check the configured rule (engulfing, rejection, micro_break)
        - Direction-aware: LONG logic for DEMAND polarity, SHORT logic for SUPPLY polarity
    
    Rules:
        engulfing: Bullish/Bearish engulfing pattern inside zone
        rejection: Rejection wick from zone boundary (now configurable)
        micro_break: Close breaks previous high (LONG) or low (SHORT)
    """
    # If refinement is disabled, always pass
    if not parameters.rtf_refinement_enabled:
        return True, None, None
    
    # Need at least 1 previous candle for all rules
    if current_idx < 1:
        return False, "insufficient_candles", {"current_idx": current_idx, "required": 1}
    
    # Ensure we have enough candles for lookback
    if current_idx < parameters.rtf_refinement_lookback:
        return False, "insufficient_candles", {
            "current_idx": current_idx,
            "required_lookback": parameters.rtf_refinement_lookback
        }
    
    # Determine if this is a LONG or SHORT setup based on current polarity
    is_long = polarity == ZoneType.DEMAND
    
    # Calculate zone boundaries for rejection rule
    if is_long:
        # Demand zone: proximal is top, distal is bottom
        zone_top = zone.proximal
        zone_bottom = zone.distal
    else:
        # Supply zone: proximal is bottom, distal is top
        zone_bottom = zone.proximal
        zone_top = zone.distal
    
    # Apply the configured refinement rule
    rule = parameters.rtf_refinement_rule.lower()
    
    if rule == "engulfing":
        if is_long:
            passed = check_bullish_engulfing(candles, current_idx, parameters.rtf_refinement_lookback)
        else:
            passed = check_bearish_engulfing(candles, current_idx, parameters.rtf_refinement_lookback)
        
        if not passed:
            debug_info = {
                "rule": "engulfing",
                "side": "LONG" if is_long else "SHORT",
                "current_idx": current_idx,
                "candle": candles[current_idx],
            }
            return False, "rejection_rule", debug_info
        return True, None, None
    
    elif rule == "rejection":
        # Use configurable rejection parameters
        if is_long:
            passed, debug_info = check_bullish_rejection(
                candles, current_idx, zone_bottom, zone_top, parameters.rtf_refinement_lookback,
                min_wick_ratio=parameters.rejection_min_wick_ratio,
                max_body_ratio=parameters.rejection_max_body_ratio,
                require_close_in_direction=parameters.rejection_require_close_in_direction,
                require_touch_zone=parameters.rejection_require_touch_zone
            )
        else:
            passed, debug_info = check_bearish_rejection(
                candles, current_idx, zone_bottom, zone_top, parameters.rtf_refinement_lookback,
                min_wick_ratio=parameters.rejection_min_wick_ratio,
                max_body_ratio=parameters.rejection_max_body_ratio,
                require_close_in_direction=parameters.rejection_require_close_in_direction,
                require_touch_zone=parameters.rejection_require_touch_zone
            )
        
        if not passed:
            # Add rule and side info to debug_info
            if debug_info:
                debug_info["rule"] = "rejection"
                debug_info["side"] = "LONG" if is_long else "SHORT"
            return False, "rejection_rule", debug_info
        return True, None, None
    
    elif rule == "micro_break":
        if is_long:
            passed = check_bullish_micro_break(candles, current_idx, parameters.rtf_refinement_lookback)
        else:
            passed = check_bearish_micro_break(candles, current_idx, parameters.rtf_refinement_lookback)
        
        if not passed:
            debug_info = {
                "rule": "micro_break",
                "side": "LONG" if is_long else "SHORT",
                "current_idx": current_idx,
                "candle": candles[current_idx],
                "previous_candle": candles[current_idx - 1] if current_idx > 0 else None,
            }
            return False, "rejection_rule", debug_info
        return True, None, None
    
    else:
        # Unknown rule, fail refinement
        debug_info = {
            "rule": rule,
            "error": "unknown_rule",
        }
        return False, "rejection_rule", debug_info
