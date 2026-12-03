"""Cost sweep and trade-size capacity for the DEX cost model (task B03).

Prices one reference trade at every decision time in each pool, at cost multipliers 0x, 1x and 2x,
and prints the break-even win rate. It also reports the largest swap each pool could take within a
stated price-impact budget, by period. It runs no strategy and reports no strategy performance.

Run (needs the framework environment and a Trading Strategy API key in the environment, see
`docs/environment.md`):

    TRADING_STRATEGY_API_KEY=<key> python -m strategies.supply_demand_v1.dex_cost_sweep

The loading code imports the framework lazily, so the functions here run without it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import os
import statistics
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from strategies.supply_demand_v1.dex_cost_model import (
    DEFAULT_GAS_USD,
    DEFAULT_MAX_STALENESS,
    DEFAULT_STOP_SLIPPAGE_PENALTY,
    DexCostModel,
    DexCostParams,
    LiquiditySeries,
    TradeCosts,
    break_even_win_rate,
    cost_in_r,
)

# Reference trade. All of these are assumptions: the repo has no zone-width or equity data.
DEFAULT_TARGET_R = 3.0
DEFAULT_STOP_DISTANCE = 0.02  # plan section 3: typical 4h-zone stop on ETH and BTC
DEFAULT_EQUITY_USD = 10_000.0
DEFAULT_RISK_FRACTION = 0.01  # plan section 4, V1: 1% of equity per trade
DEFAULT_NOTIONAL_CAP = 1.0  # plan section 4, V1: notional capped at 1x equity
MULTIPLIERS = (0.0, 1.0, 2.0)
# Price-impact budgets for the capacity table (fractions per swap). Assumptions.
DEFAULT_IMPACT_BUDGETS = (0.0003, 0.0020)  # 3 bps (the plan's assumed impact) and 20 bps (a tenth of a 2% stop)
CONCENTRATION_FACTORS = (1.0, 10.0, 50.0)  # sensitivity only; 1 is the no-concentration-credit baseline


@dataclass(frozen=True)
class PoolInput:
    """One pool's data: its fee tier, its TVL series and the decision times to price."""

    name: str
    fee_bps: float
    liquidity: LiquiditySeries
    decision_times: Sequence[dt.datetime]


@dataclass(frozen=True)
class SweepRow:
    pool: str
    period: str
    multiplier: float
    decision_times: int
    usable: int
    median_tvl_usd: Optional[float]
    notional_usd: float
    c_win: Optional[float]
    c_loss: Optional[float]
    p_break_even: Optional[float]  # from the mean costs of the period, as for a run
    p_gross: float


@dataclass(frozen=True)
class CapacityRow:
    pool: str
    period: str
    concentration_factor: float
    decision_times: int
    usable: int
    median_tvl_usd: Optional[float]
    min_tvl_usd: Optional[float]
    max_swap_usd: Dict[float, Optional[float]]  # median over the period's usable bars, by impact budget
    position_fits_share: Optional[float]  # share of usable bars where the reference position fits the last budget


def position_notional(equity_usd: float, stop_distance: float, risk_fraction: float, notional_cap: float) -> float:
    """Risk-based notional, `equity * risk / stop`, capped at `notional_cap * equity`."""
    if equity_usd <= 0 or stop_distance <= 0 or risk_fraction <= 0 or notional_cap <= 0:
        raise ValueError("equity, stop distance, risk fraction and notional cap must be positive")
    return min(equity_usd * risk_fraction / stop_distance, equity_usd * notional_cap)


def period_key(t: dt.datetime, period: str) -> str:
    if period == "year":
        return f"{t.year}"
    if period == "quarter":
        return f"{t.year}-Q{(t.month - 1) // 3 + 1}"
    raise ValueError("period must be 'year' or 'quarter'")


def _p_be_or_none(target_r: float, c_win: float, c_loss: float) -> float:
    try:
        return break_even_win_rate(target_r, c_win, c_loss)
    except ValueError:
        return math.inf  # the winner's cost exceeds its target by more than the loser's cost: no win rate works


def run_sweep(
    pools: Iterable[PoolInput],
    target_r: float = DEFAULT_TARGET_R,
    stop_distance: float = DEFAULT_STOP_DISTANCE,
    equity_usd: float = DEFAULT_EQUITY_USD,
    risk_fraction: float = DEFAULT_RISK_FRACTION,
    notional_cap: float = DEFAULT_NOTIONAL_CAP,
    gas_usd: float = DEFAULT_GAS_USD,
    stop_penalty: float = DEFAULT_STOP_SLIPPAGE_PENALTY,
    concentration_factor: float = 1.0,
    multipliers: Sequence[float] = MULTIPLIERS,
    period: str = "year",
) -> List[SweepRow]:
    """Break-even win rate at each cost multiplier, per pool and period, for the reference trade.

    Each decision time is priced as an entry and a stop or target exit at the same time, with the
    pool's TVL as it was known then. Times with no usable liquidity are counted and skipped, never filled.
    """
    notional = position_notional(equity_usd, stop_distance, risk_fraction, notional_cap)
    rows: List[SweepRow] = []
    for pool in pools:
        base = DexCostParams(
            pool_fee_bps=pool.fee_bps,
            gas_usd=gas_usd,
            stop_slippage_penalty=stop_penalty,
            concentration_factor=concentration_factor,
        )
        by_period: Dict[str, List[dt.datetime]] = defaultdict(list)
        for t in pool.decision_times:
            by_period[period_key(t, period)].append(t)
        for key in sorted(by_period):
            times = by_period[key]
            usable_times = [t for t in times if (pool.liquidity.at(t) or 0) > 0]
            tvls = [pool.liquidity.at(t) for t in usable_times]
            for m in multipliers:
                model = DexCostModel(base.with_multiplier(m), pool.liquidity)
                costs: List[TradeCosts] = [model.trade_costs(t, t, notional, stop_distance) for t in usable_times]
                if costs:
                    # the run-level figure: mean winner and loser cost in R over the period's bars
                    c_win = sum(c.c_win for c in costs) / len(costs)
                    c_loss = sum(c.c_loss for c in costs) / len(costs)
                    p = _p_be_or_none(target_r, c_win, c_loss)
                else:
                    c_win = c_loss = p = None
                rows.append(
                    SweepRow(
                        pool=pool.name,
                        period=key,
                        multiplier=m,
                        decision_times=len(times),
                        usable=len(usable_times),
                        median_tvl_usd=statistics.median(tvls) if tvls else None,
                        notional_usd=notional,
                        c_win=c_win,
                        c_loss=c_loss,
                        p_break_even=p,
                        p_gross=1.0 / (target_r + 1.0),
                    )
                )
    return rows


def capacity_report(
    pools: Iterable[PoolInput],
    impact_budgets: Sequence[float] = DEFAULT_IMPACT_BUDGETS,
    concentration_factors: Sequence[float] = CONCENTRATION_FACTORS,
    position_usd: float = position_notional(
        DEFAULT_EQUITY_USD, DEFAULT_STOP_DISTANCE, DEFAULT_RISK_FRACTION, DEFAULT_NOTIONAL_CAP
    ),
    period: str = "quarter",
) -> List[CapacityRow]:
    """Largest swap each pool could take within each impact budget, per period and concentration factor."""
    rows: List[CapacityRow] = []
    for pool in pools:
        by_period: Dict[str, List[dt.datetime]] = defaultdict(list)
        for t in pool.decision_times:
            by_period[period_key(t, period)].append(t)
        for key in sorted(by_period):
            times = by_period[key]
            tvls = [v for v in (pool.liquidity.at(t) for t in times) if v is not None and v > 0]
            for conc in concentration_factors:
                caps = {
                    b: (statistics.median([v * b * conc / 2.0 for v in tvls]) if tvls else None)
                    for b in impact_budgets
                }
                last_budget = impact_budgets[-1]
                fits = (
                    sum(1 for v in tvls if v * last_budget * conc / 2.0 >= position_usd) / len(tvls) if tvls else None
                )
                rows.append(
                    CapacityRow(
                        pool=pool.name,
                        period=key,
                        concentration_factor=conc,
                        decision_times=len(times),
                        usable=len(tvls),
                        median_tvl_usd=statistics.median(tvls) if tvls else None,
                        min_tvl_usd=min(tvls) if tvls else None,
                        max_swap_usd=caps,
                        position_fits_share=fits,
                    )
                )
    return rows


# --- text output -----------------------------------------------------------------------------


def _pct(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    if math.isinf(x):
        return "none"
    return f"{x * 100:.1f}%"


def _usd(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    return f"${x:,.1f}" if abs(x) < 100 else f"${x:,.0f}"


def _r(x: Optional[float]) -> str:
    return "n/a" if x is None else f"{x:.2f}R"


def format_sweep(rows: Sequence[SweepRow], target_r: float) -> str:
    lines = [
        f"Break-even win rate at {target_r:g}R, by cost multiplier (gross break-even {_pct(1 / (target_r + 1))}).",
        "| Pool | Period | Bars usable | Median TVL | Position | Multiplier | c_win | c_loss | Break-even win rate |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r.pool} | {r.period} | {r.usable}/{r.decision_times} | {_usd(r.median_tvl_usd)} | "
            f"{_usd(r.notional_usd)} | {r.multiplier:g}x | {_r(r.c_win)} | {_r(r.c_loss)} | {_pct(r.p_break_even)} |"
        )
    return "\n".join(lines)


def format_capacity(rows: Sequence[CapacityRow], budgets: Sequence[float], position_usd: float) -> str:
    heads = " | ".join(f"Max swap at {b * 10_000:g} bps" for b in budgets)
    lines = [
        f"Largest swap within an impact budget, median over the period's bars. "
        f"Reference position {_usd(position_usd)}.",
        f"| Pool | Period | Concentration factor | Bars usable | Median TVL | Min TVL | {heads} | "
        f"Bars where the position fits {budgets[-1] * 10_000:g} bps |",
        "|---|---|---|---|---|---|" + "---|" * len(budgets) + "---|",
    ]
    for r in rows:
        caps = " | ".join(_usd(r.max_swap_usd[b]) for b in budgets)
        fits = "n/a" if r.position_fits_share is None else f"{r.position_fits_share * 100:.0f}%"
        lines.append(
            f"| {r.pool} | {r.period} | {r.concentration_factor:g} | {r.usable}/{r.decision_times} | "
            f"{_usd(r.median_tvl_usd)} | {_usd(r.min_tvl_usd)} | {caps} | {fits} |"
        )
    return "\n".join(lines)


def plan_reference_line(target_r: float = 3.0) -> str:
    """The plan's own 4h-on-majors row (16 and 26 bps round trip, 2% stop), for comparison."""
    c_win, c_loss = cost_in_r(0.16, 2.0), cost_in_r(0.26, 2.0)
    return (
        f"Plan section 3 reference (assumed 16/26 bps round trip, 2% stop): c_win {_r(c_win)}, c_loss {_r(c_loss)}, "
        f"break-even {_pct(break_even_win_rate(target_r, c_win, c_loss))} at {target_r:g}R."
    )


# --- loading from the framework (lazy) ---------------------------------------------------------


def load_pools(
    cache_path: Optional[Path] = None, max_staleness: dt.timedelta = DEFAULT_MAX_STALENESS
) -> List[PoolInput]:
    """Load the plan's two pools through the Trading Strategy client. Needs the framework and an API key."""
    api_key = os.environ.get("TRADING_STRATEGY_API_KEY")
    if not api_key:
        raise SystemExit("Set TRADING_STRATEGY_API_KEY in the environment before running this.")
    import pandas as pd
    from tradeexecutor.strategy.execution_context import notebook_execution_context
    from tradeexecutor.strategy.trading_strategy_universe import load_partial_data
    from tradeexecutor.strategy.universe_model import UniverseOptions
    from tradingstrategy.chain import ChainId
    from tradingstrategy.client import Client
    from tradingstrategy.timebucket import TimeBucket

    client = Client.create_live_client(api_key=api_key, cache_path=cache_path, settings_path=None)
    del api_key
    start = dt.datetime(2017, 1, 1)
    end = dt.datetime.now(dt.UTC).replace(tzinfo=None, minute=0, second=0, microsecond=0)
    pools = []
    for base in ("WETH", "WBTC"):
        desc = (ChainId.arbitrum, "uniswap-v3", base, "USDC", 0.0005)
        data = load_partial_data(
            client,
            execution_context=notebook_execution_context,
            time_bucket=TimeBucket.h4,
            pairs=[desc],
            universe_options=UniverseOptions(start_at=start, end_at=end),
            liquidity=True,
            liquidity_time_bucket=TimeBucket.d1,
            start_at=start,
            end_at=end,
        )
        meta = data.pairs.iloc[0]
        tvl = data.liquidity.reset_index(drop=True).sort_values("timestamp")
        bars = pd.to_datetime(data.candles.reset_index(drop=True).sort_values("timestamp").timestamp)
        pools.append(
            PoolInput(
                name=f"{base}/USDC 0.05%",
                fee_bps=float(meta.fee),
                liquidity=LiquiditySeries(
                    [t.to_pydatetime() for t in pd.to_datetime(tvl.timestamp)],
                    [float(v) for v in tvl.close],
                    max_staleness=max_staleness,
                ),
                # a decision is taken when a 4h candle has closed
                decision_times=[t.to_pydatetime() + dt.timedelta(hours=4) for t in bars],
            )
        )
    return pools


def main(argv: Optional[Sequence[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cache-path", type=Path, default=os.environ.get("TS_CACHE_PATH"))
    ap.add_argument("--target-r", type=float, default=DEFAULT_TARGET_R)
    ap.add_argument("--stop-distance", type=float, default=DEFAULT_STOP_DISTANCE)
    ap.add_argument("--equity-usd", type=float, default=DEFAULT_EQUITY_USD)
    ap.add_argument("--gas-usd", type=float, default=DEFAULT_GAS_USD)
    ap.add_argument("--stop-penalty", type=float, default=DEFAULT_STOP_SLIPPAGE_PENALTY)
    ap.add_argument("--concentration", type=float, nargs="+", default=list(CONCENTRATION_FACTORS))
    ap.add_argument(
        "--max-staleness-days",
        type=float,
        default=DEFAULT_MAX_STALENESS.days,
        help="a TVL sample older than this is not used (an assumption); bars with no usable sample are skipped",
    )
    ap.add_argument("--sweep-period", choices=("year", "quarter"), default="year")
    ap.add_argument("--capacity-period", choices=("year", "quarter"), default="quarter")
    args = ap.parse_args(argv)

    pools = load_pools(args.cache_path, dt.timedelta(days=args.max_staleness_days))
    notional = position_notional(args.equity_usd, args.stop_distance, DEFAULT_RISK_FRACTION, DEFAULT_NOTIONAL_CAP)
    print(f"Run on {dt.datetime.now(dt.UTC):%Y-%m-%d}. Costs and liquidity only: no strategy was run.")
    print(f"Maximum TVL sample age: {args.max_staleness_days:g} days (assumption).")
    print(plan_reference_line(args.target_r))
    for conc in args.concentration:
        label = "no-concentration-credit baseline" if conc == 1 else "assumption"
        print(f"\n## Concentration factor {conc:g} ({label})\n")
        rows = run_sweep(
            pools,
            target_r=args.target_r,
            stop_distance=args.stop_distance,
            equity_usd=args.equity_usd,
            gas_usd=args.gas_usd,
            stop_penalty=args.stop_penalty,
            concentration_factor=conc,
            period=args.sweep_period,
        )
        print(format_sweep(rows, args.target_r))
    print("\n## Capacity\n")
    cap = capacity_report(
        pools, concentration_factors=args.concentration, position_usd=notional, period=args.capacity_period
    )
    print(format_capacity(cap, DEFAULT_IMPACT_BUDGETS, notional))


if __name__ == "__main__":
    main()
