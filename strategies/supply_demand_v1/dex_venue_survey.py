"""Venue and liquidity survey for variant V1 (task B03a).

B03 priced the two pools the plan names and found that V1 cannot be tested on them as planned on recent
data. This survey looks at the Uniswap v3 pools the Trading Strategy data set offers for WETH and BTC on
Arbitrum, Base and Ethereum mainnet, and reports which could carry V1. It runs no strategy and reports no
strategy result. Costs come from `dex_cost_model` and `dex_cost_sweep`, which this module calls and does not
copy.

The selection criteria are in `SurveyCriteria` and are applied by `evaluate` and `select_per_asset` without
looking at costs. The author states that criteria 1 and 2 were chosen before the results were read; the 30-sample
rule in criterion 2 was added after the first review round:

1. Priced history: the window in which a pool has both a 4h candle and a usable TVL sample is at least
   12 months of training + 4 test folds of 3 months + 12 months of final holdout = 36 months.
2. Liquidity: the median daily TVL of every calendar year that the window touches is at least $20M (the
   plan's section 6, item 4), each median on at least 30 daily samples.

A pool that meets both qualifies. For each asset the qualifying pool with the highest worst-year median TVL is
chosen (ties: longer window, then key). A cross pool (WBTC/WETH) is considered only when no dollar pool
qualifies. "None qualifies" is a valid answer.

Pure standard library apart from `data_tools.gap_report` (pandas), so the unit tests need no framework. Loading
from the data set imports the framework client lazily:

    python -m strategies.supply_demand_v1.dex_venue_survey --raw-dir <folder>   # needs the API key in the environment
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import os
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from strategies.supply_demand_v1.dex_cost_model import (
    DexCostModel,
    DexCostParams,
    LiquiditySeries,
)
from strategies.supply_demand_v1.dex_cost_sweep import (
    CONCENTRATION_FACTORS,
    DEFAULT_EQUITY_USD,
    DEFAULT_NOTIONAL_CAP,
    DEFAULT_RISK_FRACTION,
    DEFAULT_STOP_DISTANCE,
    DEFAULT_TARGET_R,
    MULTIPLIERS,
    PoolInput,
    position_notional,
    run_sweep,
)

DAY = dt.timedelta(days=1)
BAR = dt.timedelta(hours=4)
DAYS_PER_MONTH = 365.25 / 12


@dataclass(frozen=True)
class SurveyCriteria:
    """The selection criteria. Fixed before the numbers were read."""

    train_months: int = 12
    test_fold_months: int = 3
    min_test_folds: int = 4
    holdout_months: int = 12
    liquidity_floor_usd: float = 20_000_000.0  # plan section 6, item 4
    # A calendar year is judged on a median over at least this many daily samples; a thinner year fails.
    # Added after the first review round; applied to the measured data it changes no result (see the doc).
    min_year_samples: int = 30
    dust_tvl_usd: float = 1_000.0  # a TVL sample below this is a pool that has not launched; it is not used

    @property
    def min_window_months(self) -> int:
        return self.train_months + self.min_test_folds * self.test_fold_months + self.holdout_months


CRITERIA = SurveyCriteria()

# --- what is surveyed -------------------------------------------------------------------------------

CHAINS: Dict[int, str] = {1: "ethereum", 8453: "base", 42161: "arbitrum"}

# name -> (token contract address, group). Lower case. The symbol column is what the data set prints: native USDC
# and bridged USDC.e both print "USDC", which is why a symbol lookup cannot tell them apart.
TOKENS: Dict[int, Dict[str, Tuple[str, str]]] = {
    42161: {
        "WETH": ("0x82af49447d8a07e3bd95bd0d56f35241523fbab1", "ETH"),
        "WBTC": ("0x2f2a2543b76a4166549f7aab2e75bef0aefc5b0f", "BTC"),
        "USDC": ("0xaf88d065e77c8cc2239327c5edb3a432268e5831", "USD"),
        "USDC.e": ("0xff970a61a04b1ca14834a43f5de4533ebddb5cc8", "USD"),
        "USDT": ("0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9", "USD"),
    },
    8453: {
        "WETH": ("0x4200000000000000000000000000000000000006", "ETH"),
        "WBTC": ("0x0555e30da8f98308edb960aa94c0db47230d2b9c", "BTC"),
        "cbBTC": ("0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf", "BTC"),
        "USDC": ("0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "USD"),
        "USDT": ("0xfde4c96c8593536e31f229ea8f37b2ada2699bb2", "USD"),
    },
    1: {
        "WETH": ("0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2", "ETH"),
        "WBTC": ("0x2260fac5e5542a773aa44fbcfedf7c193bc2c599", "BTC"),
        "USDC": ("0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", "USD"),
        "USDT": ("0xdac17f958d2ee523a2206206994597c13d831ec7", "USD"),
    },
}
SYMBOL = {"WETH": "WETH", "WBTC": "WBTC", "cbBTC": "cbBTC", "USDC": "USDC", "USDC.e": "USDC", "USDT": "USDT"}

# Pool contracts that are widely used on these chains, as a cross-check on the address lookup. The source is the
# author's list of well-known Uniswap v3 pools: it was not verified against a block explorer in this task. An
# entry counts as found only when the data set lists that address with the expected token pair and fee.
# (chain id, pool address, asset, quote, fee in bps)
KNOWN_POOLS: Tuple[Tuple[int, str, str, str, int], ...] = (
    (42161, "0xC6962004f452bE9203591991D15f6b388e09E8D0", "WETH", "USDC", 5),
    (42161, "0xC31E54c7a869B9FcBEcc14363CF510d1c41fa443", "WETH", "USDC.e", 5),
    (42161, "0x641C00A822e8b671738d32a431a4Fb6074E5c79d", "WETH", "USDT", 5),
    (42161, "0x2f5e87C9312fa29aed5c179E456625D79015299c", "WBTC", "WETH", 5),
    (42161, "0xac70bD92F89e6739B3a08Db9B6081a923912f73D", "WBTC", "USDC.e", 5),
    (8453, "0xd0b53D9277642d899DF5C87A3966A349A798F224", "WETH", "USDC", 5),
    (8453, "0xfBB6Eed8e7aa03B138556eeDaf5D271A5E1e43ef", "cbBTC", "USDC", 5),
    (8453, "0x7AeA2E8A3843516afa07293a10ac8E49906dabD1", "cbBTC", "WETH", 5),
    (1, "0x88e6A0c2dDD26FEEb64F039a2c41296FcB3f5640", "WETH", "USDC", 5),
    (1, "0x11b815efB8f581194ae79006d24E0d814B7697F6", "WETH", "USDT", 5),
    (1, "0x99ac8cA7087fA4A2A1FB6357269965A2014ABc35", "WBTC", "USDC", 30),
    (1, "0x9Db9e0e53058C89e5B94e29621a205198648425B", "WBTC", "USDT", 30),
    (1, "0xCBCdF9626bC03E24f779434178A73a0B4bad62eD", "WBTC", "WETH", 30),
)

# Gas per swap, in USD, by chain. All three are assumptions, not measurements.
GAS_USD_BY_CHAIN: Dict[str, float] = {"arbitrum": 0.05, "base": 0.05, "ethereum": 3.0}
GAS_SOURCE: Dict[str, str] = {
    "arbitrum": "the plan's section 3 figure ('under about $0.05 per swap'), the value B03 used; not verified",
    "base": "assumed equal to the Arbitrum figure; no source",
    "ethereum": "no source: about 150,000 gas per v3 swap at about 12 gwei with ETH near $1,650, all three assumed",
}
GAS_SENSITIVITY_USD: Dict[str, Tuple[float, float, float]] = {
    "arbitrum": (0.02, 0.05, 0.20),
    "base": (0.02, 0.05, 0.20),
    "ethereum": (1.0, 3.0, 10.0),
}


@dataclass(frozen=True)
class Candidate:
    key: str
    chain: str
    chain_id: int
    asset: str  # the asset side: WETH, WBTC or cbBTC
    quote: str  # USDC (native), USDC.e, USDT, or WETH for a cross pool
    group: str  # ETH or BTC
    kind: str  # dollar or cross
    fee_bps: int
    pair_id: int
    pool_address: str
    inverted: bool  # the data set lists the quote token as the base

    @property
    def name(self) -> str:
        fee = self.fee_bps / 100
        return f"{self.asset}/{self.quote} {fee:g}% {self.chain.capitalize()}"


@dataclass(frozen=True)
class SeriesData:
    """A pool's 4h candle open times and volumes (USD), and its daily TVL samples (USD)."""

    candle_times: Sequence[dt.datetime]
    candle_volumes: Sequence[float]
    tvl_times: Sequence[dt.datetime]
    tvl_values: Sequence[float]
    # The candles' `close` and `exchange_rate` columns, row for row with `candle_times`. The universe survey (B03b)
    # reads them to tell a dollar stablecoin from an asset; the venue survey does not use them.
    candle_closes: Sequence[float] = ()
    candle_rates: Sequence[float] = ()


@dataclass(frozen=True)
class LookupEntry:
    chain: str
    pair: str
    by_address: int  # rows whose two token addresses are this pair
    fees_bps: Tuple[int, ...]
    by_symbol: int  # rows a base/quote symbol lookup returns
    missed_by_symbol: int  # address hits the symbol lookup does not return
    wrong_by_symbol: int  # symbol hits that are other tokens


@dataclass(frozen=True)
class KnownPoolCheck:
    chain: str
    address: str
    expected: str
    status: str  # found, mismatch, not found


# --- the criteria applied ---------------------------------------------------------------------------


def window_months(start: dt.datetime, end: dt.datetime) -> float:
    if end < start:
        raise ValueError("window end is before its start")
    return (end - start).days / DAYS_PER_MONTH


def walk_forward_folds(months: float, criteria: SurveyCriteria = CRITERIA) -> int:
    """Whole test folds a window of `months` supports after the training window and the holdout."""
    return max(0, math.floor((months - criteria.train_months - criteria.holdout_months) / criteria.test_fold_months))


def _real_tvl(times: Sequence[dt.datetime], values: Sequence[float], criteria: SurveyCriteria):
    pairs = sorted({t: float(v) for t, v in zip(times, values) if v is not None and v >= criteria.dust_tvl_usd}.items())
    return [t for t, _ in pairs], [v for _, v in pairs]


def priced_window(
    candle_times: Sequence[dt.datetime],
    tvl_times: Sequence[dt.datetime],
    tvl_values: Sequence[float],
    criteria: SurveyCriteria = CRITERIA,
) -> Optional[Tuple[dt.datetime, dt.datetime]]:
    """The span with both a candle and a usable TVL sample, or None.

    A daily TVL sample stamped day D is complete on D + 1 (the cost model's rule). The window starts at the later of
    the first candle and the first complete real sample, and ends at the earlier of the last candle's close and the
    last sample's completion. Samples under the dust threshold are ignored.
    """
    stamps, _ = _real_tvl(tvl_times, tvl_values, criteria)
    if not candle_times or not stamps:
        return None
    start = max(min(candle_times), stamps[0] + DAY)
    end = min(max(candle_times) + BAR, stamps[-1] + DAY)
    if end <= start:
        return None
    return start, end


def liquidity_by_year(
    tvl_times: Sequence[dt.datetime],
    tvl_values: Sequence[float],
    start: dt.datetime,
    end: dt.datetime,
    criteria: SurveyCriteria = CRITERIA,
) -> Dict[int, Optional[float]]:
    """Median daily TVL for each calendar year the window touches; None for a year with no sample in the window."""
    stamps, values = _real_tvl(tvl_times, tvl_values, criteria)
    by_year: Dict[int, List[float]] = defaultdict(list)
    for t, v in zip(stamps, values):
        if start <= t < end:
            by_year[t.year].append(v)
    last_year = (end - dt.timedelta(microseconds=1)).year
    return {y: (statistics.median(by_year[y]) if by_year.get(y) else None) for y in range(start.year, last_year + 1)}


def samples_by_year(
    tvl_times: Sequence[dt.datetime],
    tvl_values: Sequence[float],
    start: dt.datetime,
    end: dt.datetime,
    criteria: SurveyCriteria = CRITERIA,
) -> Dict[int, int]:
    """How many daily TVL samples back each calendar year's median inside the window."""
    stamps, _ = _real_tvl(tvl_times, tvl_values, criteria)
    counts: Dict[int, int] = defaultdict(int)
    for t in stamps:
        if start <= t < end:
            counts[t.year] += 1
    last_year = (end - dt.timedelta(microseconds=1)).year
    return {y: counts.get(y, 0) for y in range(start.year, last_year + 1)}


def median_daily_volume_by_year(
    candle_times: Sequence[dt.datetime],
    volumes: Sequence[float],
    start: dt.datetime,
    end: dt.datetime,
) -> Dict[int, float]:
    """Median over days of the day's summed 4h volume (USD), by calendar year, for candles opened inside the window."""
    per_day: Dict[dt.date, float] = defaultdict(float)
    for t, v in zip(candle_times, volumes):
        if start <= t < end and v is not None and math.isfinite(v):
            per_day[t.date()] += float(v)
    by_year: Dict[int, List[float]] = defaultdict(list)
    for day, total in per_day.items():
        by_year[day.year].append(total)
    return {y: statistics.median(v) for y, v in sorted(by_year.items())}


@dataclass(frozen=True)
class CandidateStats:
    candidate: Candidate
    candle_first: Optional[dt.datetime]
    candle_last: Optional[dt.datetime]
    candle_count: int
    candle_gaps: int
    candle_missing: int
    tvl_first: Optional[dt.datetime]
    tvl_last: Optional[dt.datetime]
    tvl_samples: int
    tvl_expected: int
    window_start: Optional[dt.datetime]
    window_end: Optional[dt.datetime]
    window_months: float
    folds: int
    yearly_median_tvl: Mapping[int, Optional[float]]
    yearly_median_volume: Mapping[int, float]
    tvl_dust_samples: int = 0
    yearly_samples: Mapping[int, int] = field(default_factory=dict)

    @property
    def tvl_coverage(self) -> Optional[float]:
        return self.tvl_samples / self.tvl_expected if self.tvl_expected else None

    @property
    def worst_year_tvl(self) -> float:
        """The lowest yearly median TVL in the window; 0 when there is no window or a year has no sample."""
        if not self.yearly_median_tvl:
            return 0.0
        return min((v or 0.0) for v in self.yearly_median_tvl.values())


@dataclass(frozen=True)
class Verdict:
    history_ok: bool
    liquidity_ok: bool
    qualifies: bool
    failing_years: Tuple[int, ...]
    reasons: Tuple[str, ...]


def build_stats(candidate: Candidate, data: SeriesData, criteria: SurveyCriteria = CRITERIA) -> CandidateStats:
    from data_tools.gap_report import summarize_coverage  # pandas; imported here so the module loads without it

    candles = list(data.candle_times)
    c_first = c_last = None
    c_gaps = c_missing = 0
    if candles:
        cov = summarize_coverage(candles, "4h")
        c_first, c_last, c_gaps, c_missing = (
            cov.first.to_pydatetime(),
            cov.last.to_pydatetime(),
            cov.gap_count,
            cov.missing_candles,
        )
    tvl_first = tvl_last = None
    tvl_samples = tvl_expected = 0
    if len(data.tvl_times):
        tcov = summarize_coverage(list(data.tvl_times), "24h")
        tvl_first, tvl_last = tcov.first.to_pydatetime(), tcov.last.to_pydatetime()
        tvl_samples, tvl_expected = tcov.candles, tcov.expected_candles
    window = priced_window(candles, data.tvl_times, data.tvl_values, criteria)
    dust = sum(1 for v in data.tvl_values if v is not None and v < criteria.dust_tvl_usd)
    if window is None:
        return CandidateStats(
            candidate,
            c_first,
            c_last,
            len(set(candles)),
            c_gaps,
            c_missing,
            tvl_first,
            tvl_last,
            tvl_samples,
            tvl_expected,
            None,
            None,
            0.0,
            0,
            {},
            {},
            dust,
            {},
        )
    start, end = window
    months = window_months(start, end)
    return CandidateStats(
        candidate,
        c_first,
        c_last,
        len(set(candles)),
        c_gaps,
        c_missing,
        tvl_first,
        tvl_last,
        tvl_samples,
        tvl_expected,
        start,
        end,
        months,
        walk_forward_folds(months, criteria),
        liquidity_by_year(data.tvl_times, data.tvl_values, start, end, criteria),
        median_daily_volume_by_year(candles, data.candle_volumes, start, end),
        dust,
        samples_by_year(data.tvl_times, data.tvl_values, start, end, criteria),
    )


def evaluate(stats: CandidateStats, criteria: SurveyCriteria = CRITERIA) -> Verdict:
    """Apply the two criteria. Depends on the window and the yearly TVL only, never on costs."""
    if stats.window_start is None:
        return Verdict(False, False, False, (), ("no priced window: no candle overlaps a usable TVL sample",))
    reasons: List[str] = []
    need = criteria.min_window_months
    history_ok = stats.window_months >= need
    if not history_ok:
        reasons.append(f"priced window {stats.window_months:.1f} months, needs {need}")
    thin = {y for y, n in stats.yearly_samples.items() if n < criteria.min_year_samples}
    failing = tuple(
        y
        for y, v in sorted(stats.yearly_median_tvl.items())
        if v is None or v < criteria.liquidity_floor_usd or y in thin
    )
    liquidity_ok = bool(stats.yearly_median_tvl) and not failing
    if not liquidity_ok:
        floor = f"${criteria.liquidity_floor_usd / 1e6:g}M"
        reasons.append(
            f"median TVL under {floor}, or under {criteria.min_year_samples} daily samples, in "
            f"{', '.join(str(y) for y in failing) or 'every year'}"
        )
    return Verdict(history_ok, liquidity_ok, history_ok and liquidity_ok, failing, tuple(reasons))


def rank_key(stats: CandidateStats, verdict: Verdict):
    """Sort ascending: qualifiers, then near misses; dollar pools before cross pools; deeper worst year first."""
    return (
        not verdict.qualifies,
        -(int(verdict.history_ok) + int(verdict.liquidity_ok)),
        stats.candidate.kind == "cross",
        -stats.worst_year_tvl,
        -stats.window_months,
        stats.candidate.chain,
        stats.candidate.asset,
        stats.candidate.quote,
        stats.candidate.fee_bps,  # a number: the string key would sort 30 before 5
        stats.candidate.key,
    )


@dataclass(frozen=True)
class Selection:
    group: str
    chosen: Optional[str]
    cross_fallback: bool
    qualifying: Tuple[str, ...]


def select_per_asset(
    results: Iterable[Tuple[CandidateStats, Verdict]], criteria: SurveyCriteria = CRITERIA
) -> Dict[str, Selection]:
    """One pool per asset group, or None. A cross pool is used only when no dollar pool qualifies."""
    by_group: Dict[str, List[Tuple[CandidateStats, Verdict]]] = defaultdict(list)
    for s, v in results:
        by_group[s.candidate.group].append((s, v))
    out: Dict[str, Selection] = {}
    for group, rows in sorted(by_group.items()):
        ranked = [sv for sv in sorted(rows, key=lambda sv: rank_key(*sv)) if sv[1].qualifies]
        dollar = [sv for sv in ranked if sv[0].candidate.kind == "dollar"]
        cross = [sv for sv in ranked if sv[0].candidate.kind == "cross"]
        chosen = (dollar or cross or [None])[0]
        out[group] = Selection(
            group,
            chosen[0].candidate.key if chosen else None,
            bool(chosen and not dollar),
            tuple(s.candidate.key for s, _ in ranked),
        )
    return out


# --- discovery --------------------------------------------------------------------------------------


def _fee(row: Mapping) -> int:
    return int(round(float(row["fee"])))


def _pair_combos(chain_id: int):
    """(asset, quote, group, kind) for every combination the survey looks for on a chain."""
    tokens = TOKENS[chain_id]
    for asset, (_, group) in tokens.items():
        if group not in ("ETH", "BTC"):
            continue
        for quote, (_, qgroup) in tokens.items():
            if qgroup == "USD":
                yield asset, quote, group, "dollar"
        if group == "BTC" and "WETH" in tokens:
            yield asset, "WETH", group, "cross"


def discover_candidates(
    rows: Iterable[Mapping], chains: Sequence[int] = tuple(CHAINS)
) -> Tuple[List[Candidate], List[LookupEntry]]:
    """Find the Uniswap v3 pools for every combination, by token contract address, and log how a symbol lookup fares.

    `rows` are pair-universe records (dicts). A pool is a candidate when its two token addresses are the pair's two
    tokens, in either order; the base and quote the data set prints do not matter. `inverted` marks a pool the data
    set lists with the quote token as base, which a lookup by (base symbol, quote symbol) does not return.
    """
    by_chain: Dict[int, List[Mapping]] = defaultdict(list)
    for r in rows:
        if r["exchange_slug"] == "uniswap-v3" and r["chain_id"] in chains:
            by_chain[r["chain_id"]].append(r)
    found: List[Candidate] = []
    log: List[LookupEntry] = []
    for chain_id in chains:
        chain = CHAINS[chain_id]
        for asset, quote, group, kind in _pair_combos(chain_id):
            a_addr, q_addr = TOKENS[chain_id][asset][0], TOKENS[chain_id][quote][0]
            want = {a_addr, q_addr}
            hits = [
                r
                for r in by_chain[chain_id]
                if {str(r["token0_address"]).lower(), str(r["token1_address"]).lower()} == want
            ]
            sym_hits = [
                r
                for r in by_chain[chain_id]
                if r["base_token_symbol"] == SYMBOL[asset] and r["quote_token_symbol"] == SYMBOL[quote]
            ]
            hit_ids = {r["pair_id"] for r in hits}
            sym_ids = {r["pair_id"] for r in sym_hits}
            log.append(
                LookupEntry(
                    chain,
                    f"{asset}/{quote}",
                    len(hits),
                    tuple(sorted({_fee(r) for r in hits})),
                    len(sym_ids),
                    len(hit_ids - sym_ids),
                    len(sym_ids - hit_ids),
                )
            )
            for r in sorted(hits, key=_fee):
                inverted = r["base_token_symbol"] == SYMBOL[quote] and r["base_token_symbol"] != SYMBOL[asset]
                found.append(
                    Candidate(
                        key=f"{chain}:{asset}/{quote}:{_fee(r)}",
                        chain=chain,
                        chain_id=chain_id,
                        asset=asset,
                        quote=quote,
                        group=group,
                        kind=kind,
                        fee_bps=_fee(r),
                        pair_id=int(r["pair_id"]),
                        pool_address=str(r["address"]),
                        inverted=inverted,
                    )
                )
    return found, log


def check_known_pools(rows: Iterable[Mapping], known: Sequence[Tuple[int, str, str, str, int]] = KNOWN_POOLS):
    """Look each well-known pool contract up by its own address and compare tokens and fee."""
    index: Dict[Tuple[int, str], Mapping] = {}
    for r in rows:
        if r["exchange_slug"] == "uniswap-v3":
            index[(r["chain_id"], str(r["address"]).lower())] = r
    out: List[KnownPoolCheck] = []
    for chain_id, address, asset, quote, fee in known:
        expected = f"{asset}/{quote} {fee / 100:g}%"
        r = index.get((chain_id, address.lower()))
        if r is None:
            status = "not found"
        else:
            want = {TOKENS[chain_id][asset][0], TOKENS[chain_id][quote][0]}
            have = {str(r["token0_address"]).lower(), str(r["token1_address"]).lower()}
            status = "found" if have == want and _fee(r) == fee else "mismatch"
        out.append(KnownPoolCheck(CHAINS[chain_id], address, expected, status))
    return out


# --- cost, through the B03 model --------------------------------------------------------------------


def gas_share_of_round_trip(
    fee_bps: float, tvl_usd: float, notional_usd: float, gas_usd: float, concentration: float = 1.0
) -> float:
    """Share of a target-exit round trip's cost that is gas, from the B03 cost model (fee + impact + gas)."""
    t0 = dt.datetime(2024, 1, 1)
    liquidity = LiquiditySeries([t0], [tvl_usd])
    now = t0 + 2 * DAY
    with_gas = DexCostModel(
        DexCostParams(fee_bps, gas_usd=gas_usd, concentration_factor=concentration), liquidity
    ).round_trip_cost_fraction(now, now, notional_usd, "target")
    without = DexCostModel(
        DexCostParams(fee_bps, gas_usd=0.0, concentration_factor=concentration), liquidity
    ).round_trip_cost_fraction(now, now, notional_usd, "target")
    return 0.0 if with_gas == 0 else 1.0 - without / with_gas


@dataclass(frozen=True)
class SurveySweepRow:
    year: int
    concentration: float
    multiplier: float
    bars: int
    usable: int
    median_tvl: Optional[float]
    p_break_even: Optional[float]


def pool_input(candidate: Candidate, data: SeriesData, criteria: SurveyCriteria = CRITERIA) -> PoolInput:
    stamps, values = _real_tvl(data.tvl_times, data.tvl_values, criteria)
    return PoolInput(
        name=candidate.name,
        fee_bps=float(candidate.fee_bps),
        liquidity=LiquiditySeries(stamps, values),
        decision_times=[t + BAR for t in sorted(set(data.candle_times))],  # a decision is taken when a 4h candle closes
    )


def sweep_candidate(
    candidate: Candidate,
    data: SeriesData,
    gas_usd: float,
    concentration_factors: Sequence[float] = CONCENTRATION_FACTORS,
    target_r: float = DEFAULT_TARGET_R,
    stop_distance: float = DEFAULT_STOP_DISTANCE,
    equity_usd: float = DEFAULT_EQUITY_USD,
    criteria: SurveyCriteria = CRITERIA,
) -> List[SurveySweepRow]:
    """The B03 sweep for one pool: break-even win rate by year, cost multiplier and concentration factor."""
    pool = pool_input(candidate, data, criteria)
    rows: List[SurveySweepRow] = []
    for conc in concentration_factors:
        for r in run_sweep(
            [pool],
            target_r=target_r,
            stop_distance=stop_distance,
            equity_usd=equity_usd,
            gas_usd=gas_usd,
            concentration_factor=conc,
            multipliers=MULTIPLIERS,
            period="year",
        ):
            rows.append(
                SurveySweepRow(
                    int(r.period), conc, r.multiplier, r.decision_times, r.usable, r.median_tvl_usd, r.p_break_even
                )
            )
    return rows


# --- text output ------------------------------------------------------------------------------------


def _d(t: Optional[dt.datetime]) -> str:
    return "n/a" if t is None else f"{t:%Y-%m-%d}"


def _m(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    if x >= 1e9:
        return f"${x / 1e9:.2f}B"
    if x >= 1e6:
        return f"${x / 1e6:.2f}M"
    if x >= 1e3:
        return f"${x / 1e3:.0f}k"
    return f"${x:,.0f}"


def _p(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    return "none" if math.isinf(x) else f"{x * 100:.1f}%"


def format_lookup_log(log: Sequence[LookupEntry]) -> str:
    lines = [
        "| Chain | Pair | Pools found by token address | Fee tiers (bps) | Returned by a base/quote symbol lookup "
        "| Found by address, missed by symbol | Symbol hits that are other tokens |",
        "|---|---|---|---|---|---|---|",
    ]
    for e in log:
        fees = ", ".join(str(f) for f in e.fees_bps) or "none"
        lines.append(
            f"| {e.chain} | {e.pair} | {e.by_address} | {fees} | {e.by_symbol} "
            f"| {e.missed_by_symbol} | {e.wrong_by_symbol} |"
        )
    return "\n".join(lines)


def format_known(checks: Sequence[KnownPoolCheck]) -> str:
    lines = ["| Chain | Pool contract | Expected | Result |", "|---|---|---|---|"]
    lines += [f"| {c.chain} | `{c.address}` | {c.expected} | {c.status} |" for c in checks]
    return "\n".join(lines)


def format_survey(results: Sequence[Tuple[CandidateStats, Verdict]]) -> str:
    lines = [
        "| Pool | Listed as | 4h candles first to last (gaps) | TVL first to last (coverage) | Priced window "
        "(months, folds) | Worst-year median TVL | Years under floor | Meets history | Meets liquidity | Qualifies |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s, v in sorted(results, key=lambda sv: (sv[0].candidate.group, sv[0].candidate.chain, sv[0].candidate.key)):
        c = s.candidate
        listed = "quote as base" if c.inverted else "as named"
        cov = "n/a" if s.tvl_coverage is None else f"{s.tvl_coverage * 100:.0f}%"
        win = (
            "none"
            if s.window_start is None
            else f"{_d(s.window_start)} to {_d(s.window_end)} ({s.window_months:.1f}, {s.folds})"
        )
        years = ", ".join(str(y) for y in v.failing_years) or ("n/a" if s.window_start is None else "none")
        lines.append(
            f"| {c.name} | {listed} | {_d(s.candle_first)} to {_d(s.candle_last)} ({s.candle_gaps}) "
            f"| {_d(s.tvl_first)} to {_d(s.tvl_last)} ({cov}) | {win} "
            f"| {_m(s.worst_year_tvl) if s.window_start else 'n/a'} "
            f"| {years} | {'yes' if v.history_ok else 'no'} | {'yes' if v.liquidity_ok else 'no'} "
            f"| {'yes' if v.qualifies else 'no'} |"
        )
    return "\n".join(lines)


def format_yearly(s: CandidateStats) -> str:
    lines = [
        "| Pool | Year | Median TVL | Daily TVL samples | Median daily volume |",
        "|---|---|---|---|---|",
    ]
    for y, v in sorted(s.yearly_median_tvl.items()):
        n = s.yearly_samples.get(y)
        lines.append(
            f"| {s.candidate.name} | {y} | {_m(v)} | {'n/a' if n is None else n} "
            f"| {_m(s.yearly_median_volume.get(y))} |"
        )
    return "\n".join(lines)


def format_sweep(s: CandidateStats, rows: Sequence[SurveySweepRow], gas_usd: float, notional: float) -> str:
    by: Dict[Tuple[int, float, float], SurveySweepRow] = {(r.year, r.concentration, r.multiplier): r for r in rows}
    years = sorted({r.year for r in rows})
    factors = sorted({r.concentration for r in rows})
    heads = " | ".join(f"1x f{f:g} | 2x f{f:g}" for f in factors)
    lines = [
        f"| Pool | Year | Usable bars | Median TVL | Gas share at 1x | {heads} |",
        "|---|---|---|---|---|" + "---|---|" * len(factors),
    ]
    for y in years:
        first = by[(y, factors[0], 1.0)]
        if first.usable == 0:
            continue
        share = gas_share_of_round_trip(s.candidate.fee_bps, first.median_tvl, notional, gas_usd)
        cells = " | ".join(f"{_p(by[(y, f, 1.0)].p_break_even)} | {_p(by[(y, f, 2.0)].p_break_even)}" for f in factors)
        lines.append(
            f"| {s.candidate.name} | {y} | {first.usable} of {first.bars} | {_m(first.median_tvl)} "
            f"| {share * 100:.1f}% | {cells} |"
        )
    return "\n".join(lines)


# --- loading from the data set (lazy) ---------------------------------------------------------------


def fetch_with_fallback(fetch, ids: Sequence[int], batch_size: int = 6):
    """Call `fetch(list of ids) -> {id: value}` a few ids at a time; when a batch raises, retry each id alone.

    Returns (values, errors): `errors` maps an id that still raised to the exception's type name. Every id ends up
    in exactly one of the two.
    """
    values: Dict[int, object] = {}
    errors: Dict[int, str] = {}
    ids = list(ids)
    for i in range(0, len(ids), batch_size):
        batch = ids[i : i + batch_size]
        try:
            values.update(fetch(batch))
            continue
        except Exception as exc:  # a pool with no data raises; keep going and say so
            if len(batch) == 1:
                errors[batch[0]] = type(exc).__name__
                continue
        for pid in batch:
            try:
                values.update(fetch([pid]))
            except Exception as exc:
                errors[pid] = type(exc).__name__
    return values, errors


def cached_fetch(ids: Sequence[int], read_cache, write_cache, fetch_many, batch_size: int = 6):
    """Read each id from the cache, fetch the rest a few at a time, and cache only what has rows.

    `read_cache(id)` returns a frame or None; a cached frame with no rows counts as a miss, so a transient empty
    answer is never kept. Returns (values, errors, empty): `errors` are ids whose fetch raised (type name), `empty`
    are ids whose fetch worked but returned no rows (not cached).
    """
    values: Dict[int, object] = {}
    todo: List[int] = []
    for pid in ids:
        cached = read_cache(pid)
        if cached is not None and len(cached) > 0:
            values[pid] = cached
        else:
            todo.append(pid)
    fetched, errors = fetch_with_fallback(fetch_many, todo, batch_size)
    empty: List[int] = []
    for pid, frame in fetched.items():
        values[pid] = frame
        if len(frame) > 0:
            write_cache(pid, frame)
        else:
            empty.append(pid)
    return values, errors, empty


def _load_series(
    client, candidates: Sequence[Candidate], raw_dir: Optional[Path], tvl_query: str = "v1"
) -> Tuple[Dict[int, SeriesData], Dict[int, str], Dict[int, str]]:
    """Fetch 4h candles and daily TVL for the candidates' pairs only, a few at a time. Keeps raw files in `raw_dir`.

    `tvl_query` picks the data set's TVL query: "v1" (what the framework's liquidity loader and B03 used) or "v2".
    Returns (series by pair id, fetch errors by pair id, empty answers by pair id); each of the last two names the
    kind ("candles" or "tvl") of every failure, joined with "; " when a pool has both.
    """
    import pandas as pd
    from tradingstrategy.timebucket import TimeBucket
    from tradingstrategy.transport.cache import OHLCVCandleType

    start = dt.datetime(2017, 1, 1)
    end = dt.datetime.now(dt.UTC).replace(tzinfo=None, minute=0, second=0, microsecond=0) + DAY
    query_type = {"v1": OHLCVCandleType.tvl_v1, "v2": OHLCVCandleType.tvl_v2}[tvl_query]
    suffix = "tvl" if tvl_query == "v1" else "tvl2"
    columns = {"candles": ["timestamp", "volume", "close", "exchange_rate"], "tvl": ["timestamp", "close"]}
    required = {"candles": ["timestamp", "volume"], "tvl": ["timestamp", "close"]}
    ids = [c.pair_id for c in candidates]
    frames: Dict[str, Dict[int, "pd.DataFrame"]] = {}
    errors: Dict[int, List[str]] = defaultdict(list)
    empties: Dict[int, List[str]] = defaultdict(list)

    for kind in ("candles", "tvl"):

        def path(pid: int, kind=kind) -> Optional[Path]:
            name = f"{pid}-candles.parquet" if kind == "candles" else f"{pid}-{suffix}.parquet"
            return raw_dir / name if raw_dir else None

        def read_cache(pid: int, path=path, kind=kind):
            p = path(pid)
            if p is None or not p.exists():
                return None
            frame = pd.read_parquet(p)
            # a file must hold the columns the venue survey reads; the price columns the universe survey reads are
            # optional, so a cache from the first survey still loads (its peg test then has no prices: unknown)
            return frame if set(required[kind]) <= set(frame.columns) else None

        def write_cache(pid: int, frame, path=path):
            p = path(pid)
            if p is not None:
                raw_dir.mkdir(parents=True, exist_ok=True)
                frame.to_parquet(p)

        def fetch_many(batch: List[int], kind=kind) -> Dict[int, "pd.DataFrame"]:
            if kind == "candles":
                got = client.fetch_candles_by_pair_ids(batch, TimeBucket.h4, start, end)
            else:
                got = client.fetch_tvl_by_pair_ids(batch, TimeBucket.d1, start, end, query_type=query_type)
            empty = pd.DataFrame({c: [] for c in columns[kind]})
            return {
                pid: (got[got.pair_id == pid][columns[kind]].reset_index(drop=True) if len(got) else empty)
                for pid in batch
            }

        values, errs, empty_ids = cached_fetch(ids, read_cache, write_cache, fetch_many)
        for pid in errs:
            errors[pid].append(f"{kind}: {errs[pid]}")
        for pid in empty_ids:
            empties[pid].append(f"{kind}: returned no rows")
        frames[kind] = {pid: values.get(pid, pd.DataFrame({c: [] for c in columns[kind]})) for pid in ids}
    out = {pid: _to_series(frames["candles"][pid], frames["tvl"][pid]) for pid in ids}
    return out, {p: "; ".join(v) for p, v in errors.items()}, {p: "; ".join(v) for p, v in empties.items()}


def _to_series(k, t) -> SeriesData:
    import pandas as pd

    if len(k):
        k = k.sort_values("timestamp")
        ct = [x.to_pydatetime() for x in pd.to_datetime(k["timestamp"])]
        cv = [float(v) for v in k["volume"]]
        has_prices = "close" in k.columns and "exchange_rate" in k.columns
        cc = [float(v) for v in k["close"]] if has_prices else []
        cr = [float(v) for v in k["exchange_rate"]] if has_prices else []
    else:
        ct, cv, cc, cr = [], [], [], []
    if len(t):
        t = t.sort_values("timestamp")
        tt = [x.to_pydatetime() for x in pd.to_datetime(t["timestamp"])]
        tv = [float(v) for v in t["close"]]
    else:
        tt, tv = [], []
    return SeriesData(ct, cv, tt, tv, cc, cr)


def main(argv: Optional[Sequence[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cache-path", type=Path, default=os.environ.get("TS_CACHE_PATH"))
    ap.add_argument("--raw-dir", type=Path, default=None, help="keep (and reuse) the raw series per pool here")
    ap.add_argument("--chains", nargs="+", choices=sorted(CHAINS.values()), default=sorted(CHAINS.values()))
    ap.add_argument(
        "--detail", choices=("top", "all"), default="top", help="per-year sweep for the best 3 per asset, or all"
    )
    ap.add_argument(
        "--tvl-query", choices=("v1", "v2"), default="v1", help="the data set's TVL query (default: v1, as B03)"
    )
    ap.add_argument("--equity-usd", type=float, default=DEFAULT_EQUITY_USD)
    ap.add_argument("--stop-distance", type=float, default=DEFAULT_STOP_DISTANCE)
    args = ap.parse_args(argv)

    api_key = os.environ.get("TRADING_STRATEGY_API_KEY")
    if not api_key:
        raise SystemExit("Set TRADING_STRATEGY_API_KEY in the environment before running this.")
    from tradingstrategy.client import Client

    client = Client.create_live_client(api_key=api_key, cache_path=args.cache_path, settings_path=None)
    del api_key
    rows = client.fetch_pair_universe().to_pandas().to_dict("records")
    chain_ids = [cid for cid, name in CHAINS.items() if name in args.chains]
    candidates, log = discover_candidates(rows, chains=chain_ids)
    known = [k for k in KNOWN_POOLS if k[0] in chain_ids]
    notional = position_notional(args.equity_usd, args.stop_distance, DEFAULT_RISK_FRACTION, DEFAULT_NOTIONAL_CAP)

    print(f"Venue survey run on {dt.datetime.now(dt.UTC):%Y-%m-%d}. Costs and liquidity only: no strategy was run.")
    print(f"Criteria: {CRITERIA}")
    print(f"TVL query: {args.tvl_query}")
    print(
        f"Reference trade: ${notional:,.0f} swap each way ($ {args.equity_usd:,.0f} equity, 1% risk, "
        f"{args.stop_distance * 100:g}% stop), {DEFAULT_TARGET_R:g}R target."
    )
    print(
        "Gas per swap (assumptions): "
        + "; ".join(f"{c} ${GAS_USD_BY_CHAIN[c]:g} ({GAS_SOURCE[c]})" for c in args.chains)
    )
    print("\n## Lookup by token address and by symbol\n\n" + format_lookup_log(log))
    print("\n## Lookup by pool contract address\n\n" + format_known(check_known_pools(rows, known)))

    results: List[Tuple[CandidateStats, Verdict]] = []
    series: Dict[str, SeriesData] = {}
    errors: Dict[int, str] = {}
    empty_answers: Dict[int, str] = {}
    for chain_id in chain_ids:  # one chain at a time
        chain_cands = [c for c in candidates if c.chain_id == chain_id]
        data, errs, empties = _load_series(client, chain_cands, args.raw_dir, args.tvl_query)
        errors.update(errs)
        empty_answers.update(empties)
        for c in chain_cands:
            series[c.key] = data[c.pair_id]
            s = build_stats(c, data[c.pair_id])
            results.append((s, evaluate(s)))
    if not any(series[c.key].candle_times for c in candidates):
        raise SystemExit("No candles were loaded for any pool: check the API key and the network, then run again.")
    print("\n## Survey\n\n" + format_survey(results))
    by_id = {c.pair_id: c.name for c in candidates}
    if empty_answers:
        print(
            "\nFetches that worked but returned no rows (not cached): "
            + "; ".join(f"{by_id[p]} [{e}]" for p, e in sorted(empty_answers.items()))
        )
    if errors:
        print(
            "\nFetch errors (the pool is treated as having no data, so the selection below is not valid): "
            + "; ".join(f"{by_id[p]} [{e}]" for p, e in sorted(errors.items()))
        )

    tvl_starts = sorted({s.tvl_first for s, _ in results if s.tvl_first is not None})
    print("\n## TVL series start\n")
    for t in tvl_starts:
        names = [s.candidate.name for s, _ in results if s.tvl_first == t]
        print(f"- {_d(t)}: {len(names)} pools")
    print("- no TVL series: " + (", ".join(s.candidate.name for s, _ in results if s.tvl_first is None) or "none"))

    selection = select_per_asset(results)
    print("\n## Selection\n")
    for group, sel in selection.items():
        print(
            f"- {group}: chosen {sel.chosen or 'none qualifies'}"
            f"{' (cross-pool fallback)' if sel.cross_fallback else ''}; "
            f"qualifying: {', '.join(sel.qualifying) or 'none'}"
        )

    ranked = sorted(results, key=lambda sv: (sv[0].candidate.group, rank_key(*sv)))
    shown: List[Tuple[CandidateStats, Verdict]] = []
    per_group: Dict[str, int] = defaultdict(int)
    for s, v in ranked:
        if args.detail == "all" or per_group[s.candidate.group] < 3:
            per_group[s.candidate.group] += 1
            shown.append((s, v))
    print("\n## Yearly median TVL and daily volume, inside the priced window\n")
    print("\n".join(format_yearly(s) for s, _ in shown if s.window_start))
    print(
        f"\n## Break-even win rate at {DEFAULT_TARGET_R:g}R (gross {_p(1 / (DEFAULT_TARGET_R + 1))}), "
        "per calendar year\n"
    )
    for s, _ in shown:
        gas = GAS_USD_BY_CHAIN[s.candidate.chain]
        rows_ = sweep_candidate(
            s.candidate, series[s.candidate.key], gas, equity_usd=args.equity_usd, stop_distance=args.stop_distance
        )
        print(f"\n{s.candidate.name}, gas ${gas:g} per swap\n")
        print(format_sweep(s, rows_, gas, notional))
    print("\n## Gas sensitivity, break-even at 1x costs, factor 1, latest year\n")
    print("| Pool | Gas per swap | Break-even | Gas share |\n|---|---|---|---|")
    for s, _ in shown:
        for g in GAS_SENSITIVITY_USD[s.candidate.chain]:
            r = sweep_candidate(
                s.candidate,
                series[s.candidate.key],
                g,
                concentration_factors=(1.0,),
                equity_usd=args.equity_usd,
                stop_distance=args.stop_distance,
            )
            last = [x for x in r if x.multiplier == 1.0 and x.usable]
            if last:
                x = max(last, key=lambda y: y.year)
                share = gas_share_of_round_trip(s.candidate.fee_bps, x.median_tvl, notional, g)
                print(f"| {s.candidate.name} ({x.year}) | ${g:g} | {_p(x.p_break_even)} | {share * 100:.1f}% |")
    if errors:
        raise SystemExit(f"{len(errors)} pool(s) failed to load: the selection above is not valid. Fix and run again.")


if __name__ == "__main__":
    main()
