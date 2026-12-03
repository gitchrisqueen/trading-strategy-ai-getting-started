"""DEX cost model for the supply/demand V1 backtest (task B03).

On an AMM there are no resting limit orders. Entries, stops and targets are market swaps, so every
trade pays, per swap, the pool fee, price impact and gas, and a forced stop swap pays a further
slippage penalty. This module prices those costs and turns them into the break-even win rate of
the plan (`docs/plans/supply-demand-dex-backtest-plan.md`, section 3):

    p_be = (1 + c_loss) / (R - c_win + 1 + c_loss)
    c    = round-trip cost % / stop distance %

It is pure Python (standard library only) so the `unit-tests` job can test it without the
trade-executor framework. Later tasks (the `decide_trades` task and the baseline, walk-forward
and report tasks) call it.

What each cost is, and which parts are assumptions (see `docs/dex-cost-model.md`):

* Pool fee: read from the pair data (`pool_fee_fraction` takes the pair's `fee`, in basis points).
  There is no default.
* Price impact: the data set gives pool TVL as a daily series and nothing else (no tick or
  in-range liquidity). Uniswap v3 liquidity is concentrated, so impact from TVL is an
  approximation. The model treats the pool as a constant-product pool whose quote side holds half
  the TVL, which gives an execution price `2 * notional / TVL` above mid for a buy. The
  `concentration_factor` parameter multiplies that depth. Its default of 1 is a
  no-concentration-credit baseline, not a strict bound: TVL includes out-of-range single-sided
  positions that add no depth at the current price, and the model prices one pool, with no
  routing across fee tiers or venues. Any other value is an assumption.
* Gas: a parameter in USD per swap. The default is an assumption.
* Stop-slippage penalty: a parameter as a fraction of the swap. The default is an assumption.
* Cost multiplier: scales every cost above, for the 0x, 1x and 2x sweep.

No lookahead: `LiquiditySeries.at(t)` returns only a sample that was complete at `t`, and never
a value carried backwards from a later time.
"""

from __future__ import annotations

import bisect
import dataclasses
import datetime as dt
import math
import numbers
from dataclasses import dataclass
from typing import Optional, Sequence

# Assumed defaults. These are assumptions, not measurements.
DEFAULT_GAS_USD = 0.05  # plan section 3: "under about $0.05 per swap" on Arbitrum, not verified
DEFAULT_STOP_SLIPPAGE_PENALTY = 0.001  # 10 bps: the plan's 26 bps loser minus 16 bps winner round trip
DEFAULT_MAX_STALENESS = dt.timedelta(days=7)  # a TVL sample older than this is not used
DEFAULT_SAMPLE_SPAN = dt.timedelta(days=1)  # the TVL data is a daily series

OUTCOMES = ("target", "stop")


class LiquidityUnavailable(LookupError):
    """No usable pool liquidity was known at the requested time."""


def _is_real(value) -> bool:
    return isinstance(value, numbers.Real) and not isinstance(value, bool) and math.isfinite(value)


def _naive_utc(t: dt.datetime) -> dt.datetime:
    if t.tzinfo is not None:
        return t.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return t


# --- the formulas ----------------------------------------------------------------------------


def cost_in_r(round_trip_cost_pct: float, stop_distance_pct: float) -> float:
    """Cost in R units: round-trip cost % divided by stop distance %. Both in the same unit."""
    if not _is_real(round_trip_cost_pct) or round_trip_cost_pct < 0:
        raise ValueError(f"round-trip cost must be a finite number >= 0, got {round_trip_cost_pct!r}")
    if not _is_real(stop_distance_pct) or stop_distance_pct <= 0:
        raise ValueError(f"stop distance must be a finite number > 0, got {stop_distance_pct!r}")
    return round_trip_cost_pct / stop_distance_pct


def gross_break_even_win_rate(target_r: float) -> float:
    """Break-even win rate with no costs: 1 / (R + 1)."""
    return break_even_win_rate(target_r, 0.0, 0.0)


def break_even_win_rate(target_r: float, c_win: float, c_loss: float) -> float:
    """The plan's formula, `(1 + c_loss) / (R - c_win + 1 + c_loss)`.

    A winner earns `R - c_win` and a loser loses `1 + c_loss`, so this is the win rate at which
    expectancy is zero. The result is not clipped: a value above 1 means no win rate breaks even.
    """
    if not _is_real(target_r) or target_r <= 0:
        raise ValueError(f"target R must be a finite number > 0, got {target_r!r}")
    for name, c in (("c_win", c_win), ("c_loss", c_loss)):
        if not _is_real(c) or c < 0:
            raise ValueError(f"{name} must be a finite number >= 0, got {c!r}")
    denominator = target_r - c_win + 1 + c_loss
    if denominator <= 0:
        raise ValueError(f"R - c_win + 1 + c_loss must be > 0, got {denominator!r}")
    return (1 + c_loss) / denominator


def pool_fee_fraction(fee_bps) -> float:
    """Pool fee as a fraction (0.0005 for a 0.05% pool), from the pair data's `fee` in basis points."""
    if not _is_real(fee_bps) or fee_bps < 0:
        raise ValueError(f"pool fee (basis points) is missing or invalid: {fee_bps!r}")
    return float(fee_bps) / 10_000.0


def price_impact_fraction(notional_usd: float, tvl_usd: float, concentration_factor: float = 1.0) -> float:
    """Average execution price against mid for a swap, as a fraction of mid.

    Constant-product model: the quote side holds `tvl / 2`. A buy of `notional` moves the average
    price by `notional / (tvl / 2)`. The concentration factor scales the depth (assumption).
    """
    if not _is_real(notional_usd) or notional_usd < 0:
        raise ValueError(f"swap size must be a finite number >= 0, got {notional_usd!r}")
    if not _is_real(tvl_usd) or tvl_usd <= 0:
        raise ValueError(f"pool TVL must be a finite number > 0, got {tvl_usd!r}")
    if not _is_real(concentration_factor) or concentration_factor <= 0:
        raise ValueError(f"concentration factor must be a finite number > 0, got {concentration_factor!r}")
    return 2.0 * notional_usd / (tvl_usd * concentration_factor)


def max_swap_within_impact(tvl_usd: float, impact_budget: float, concentration_factor: float = 1.0) -> float:
    """Largest swap (USD) whose price impact stays within `impact_budget` (a fraction). Inverse of the above."""
    if not _is_real(tvl_usd) or tvl_usd <= 0:
        raise ValueError(f"pool TVL must be a finite number > 0, got {tvl_usd!r}")
    if not _is_real(impact_budget) or impact_budget < 0:
        raise ValueError(f"impact budget must be a finite number >= 0, got {impact_budget!r}")
    if not _is_real(concentration_factor) or concentration_factor <= 0:
        raise ValueError(f"concentration factor must be a finite number > 0, got {concentration_factor!r}")
    return impact_budget * tvl_usd * concentration_factor / 2.0


# --- liquidity as it was at each time --------------------------------------------------------


class LiquiditySeries:
    """Pool TVL samples, read as they were known at a given time.

    `timestamps[i]` is the start of the period the sample `tvl_usd[i]` describes, and `sample_span`
    is how long that period is (the data is daily). The sample is treated as complete only at
    `timestamps[i] + sample_span`, so it is never used during the period it describes: we do not
    know when in the period it was taken, and the end of the period is the safe reading.

    `at(t)` returns the latest sample that was complete at `t`, or None when there is none or the
    sample's stamp is more than `max_staleness` before `t`. A missing value is never filled from
    a later sample, and a recent value is never applied to an earlier time.
    """

    def __init__(
        self,
        timestamps: Sequence[dt.datetime],
        tvl_usd: Sequence[float],
        sample_span: dt.timedelta = DEFAULT_SAMPLE_SPAN,
        max_staleness: dt.timedelta = DEFAULT_MAX_STALENESS,
    ):
        if len(timestamps) != len(tvl_usd):
            raise ValueError("timestamps and tvl_usd must have the same length")
        stamps = [_naive_utc(t) for t in timestamps]
        if any(b <= a for a, b in zip(stamps, stamps[1:])):
            raise ValueError("timestamps must be strictly increasing")
        values = []
        for v in tvl_usd:
            if not _is_real(v) or v < 0:
                raise ValueError(f"TVL values must be finite numbers >= 0, got {v!r}")
            values.append(float(v))
        if sample_span <= dt.timedelta(0) or max_staleness < dt.timedelta(0):
            raise ValueError("sample_span must be positive and max_staleness must not be negative")
        self._stamps = stamps
        self._values = values
        self.sample_span = sample_span
        self.max_staleness = max_staleness

    def __len__(self) -> int:
        return len(self._stamps)

    @property
    def first_usable(self) -> Optional[dt.datetime]:
        """The earliest time at which any sample is usable."""
        return self._stamps[0] + self.sample_span if self._stamps else None

    def at(self, t: dt.datetime) -> Optional[float]:
        t = _naive_utc(t)
        # latest sample with stamp + span <= t, found as stamp <= t - span
        i = bisect.bisect_right(self._stamps, t - self.sample_span) - 1
        if i < 0:
            return None
        if t - self._stamps[i] > self.max_staleness:
            return None
        return self._values[i]


# --- the model -------------------------------------------------------------------------------


@dataclass(frozen=True)
class DexCostParams:
    """Cost parameters. `pool_fee_bps` has no default: it must come from the pair data."""

    pool_fee_bps: float
    gas_usd: float = DEFAULT_GAS_USD
    stop_slippage_penalty: float = DEFAULT_STOP_SLIPPAGE_PENALTY
    concentration_factor: float = 1.0
    cost_multiplier: float = 1.0

    def __post_init__(self):
        pool_fee_fraction(self.pool_fee_bps)
        if not _is_real(self.gas_usd) or self.gas_usd < 0:
            raise ValueError(f"gas_usd must be a finite number >= 0, got {self.gas_usd!r}")
        if not _is_real(self.stop_slippage_penalty) or self.stop_slippage_penalty < 0:
            raise ValueError(f"stop_slippage_penalty must be a finite number >= 0, got {self.stop_slippage_penalty!r}")
        if not _is_real(self.concentration_factor) or self.concentration_factor <= 0:
            raise ValueError(f"concentration_factor must be a finite number > 0, got {self.concentration_factor!r}")
        if not _is_real(self.cost_multiplier) or self.cost_multiplier < 0:
            raise ValueError(f"cost_multiplier must be a finite number >= 0, got {self.cost_multiplier!r}")

    @property
    def pool_fee(self) -> float:
        return pool_fee_fraction(self.pool_fee_bps)

    def with_multiplier(self, multiplier: float) -> "DexCostParams":
        return dataclasses.replace(self, cost_multiplier=multiplier)


@dataclass(frozen=True)
class TradeCosts:
    """Round-trip cost of one trade in R units, for each way it can end."""

    c_win: float
    c_loss: float


@dataclass(frozen=True)
class BreakEven:
    target_r: float
    c_win: float
    c_loss: float
    p_break_even: float
    p_gross: float
    trades: int


def break_even_for_trades(trades: Sequence[TradeCosts], target_r: float) -> BreakEven:
    """Break-even win rate for a run: the mean winner and loser cost in R over its trades."""
    if not trades:
        raise ValueError("a run needs at least one trade")
    c_win = sum(t.c_win for t in trades) / len(trades)
    c_loss = sum(t.c_loss for t in trades) / len(trades)
    return BreakEven(
        target_r=target_r,
        c_win=c_win,
        c_loss=c_loss,
        p_break_even=break_even_win_rate(target_r, c_win, c_loss),
        p_gross=gross_break_even_win_rate(target_r),
        trades=len(trades),
    )


class DexCostModel:
    """Prices swaps and round trips against pool liquidity as it was at each time."""

    def __init__(self, params: DexCostParams, liquidity: LiquiditySeries):
        self.params = params
        self.liquidity = liquidity

    def tvl_at(self, t: dt.datetime) -> float:
        tvl = self.liquidity.at(t)
        if tvl is None or tvl <= 0:
            raise LiquidityUnavailable(f"no usable pool liquidity at {t}")
        return tvl

    def swap_cost_fraction(self, t: dt.datetime, notional_usd: float, forced_stop: bool = False) -> float:
        """Cost of one swap as a fraction of its size: fee + impact + gas, plus the penalty if forced."""
        if not _is_real(notional_usd) or notional_usd <= 0:
            raise ValueError(f"swap size must be a finite number > 0, got {notional_usd!r}")
        p = self.params
        cost = p.pool_fee
        cost += price_impact_fraction(notional_usd, self.tvl_at(t), p.concentration_factor)
        cost += p.gas_usd / notional_usd
        if forced_stop:
            cost += p.stop_slippage_penalty
        return cost * p.cost_multiplier

    def round_trip_cost_fraction(
        self, entry_time: dt.datetime, exit_time: dt.datetime, notional_usd: float, outcome: str
    ) -> float:
        """Entry swap plus exit swap, as a fraction of the position size.

        The exit swap is sized at the entry notional, a simplification: the real exit differs by the
        trade's gain or loss, which is at most about R times the stop distance.
        """
        if outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {OUTCOMES}, got {outcome!r}")
        entry = self.swap_cost_fraction(entry_time, notional_usd)
        exit_ = self.swap_cost_fraction(exit_time, notional_usd, forced_stop=(outcome == "stop"))
        return entry + exit_

    def trade_costs(
        self, entry_time: dt.datetime, exit_time: dt.datetime, notional_usd: float, stop_distance_fraction: float
    ) -> TradeCosts:
        """Round-trip cost in R for a winner (target exit) and a loser (stop exit)."""
        return TradeCosts(
            c_win=cost_in_r(
                self.round_trip_cost_fraction(entry_time, exit_time, notional_usd, "target"), stop_distance_fraction
            ),
            c_loss=cost_in_r(
                self.round_trip_cost_fraction(entry_time, exit_time, notional_usd, "stop"), stop_distance_fraction
            ),
        )

    def max_swap(self, t: dt.datetime, impact_budget: float) -> float:
        """Largest swap at time `t` whose price impact stays within `impact_budget` (a fraction)."""
        return max_swap_within_impact(self.tvl_at(t), impact_budget, self.params.concentration_factor)
