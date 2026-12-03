"""The tradable DEX universe for variant V1, fixed from liquidity alone (task B03b).

The venue survey (`dex_venue_survey.py`, task B03a) found one pool that can carry V1. The plan's go/no-go gate needs
at least 100 out-of-sample trades and says that if the planned pairs cannot reach it, other 0.05% pairs with at least
$20M in liquidity are added and the gate is never lowered. This module fixes, before any strategy result exists,
which pairs may be added: every Uniswap v3 pool in the Trading Strategy data set on Arbitrum, Base and Ethereum
mainnet with a fee of 0.05% or less and a dollar stablecoin (native USDC or USDT) on one side. It runs no strategy
and reports no strategy result. An empty list of added pairs is a valid answer.

Selection uses `SurveyCriteria` and `evaluate` from the survey, unchanged: 36 months of priced history, a median
daily TVL of at least $20M in every calendar year the window touches, each year on at least 30 daily samples. Pools
are found by token contract address, because the data set sometimes prints the quote token as the base.

Left out before the criteria are read (rules, each shown in the output with what it excluded):

1. Both tokens are dollar stablecoins: a stable-to-stable pool trades no asset. Decided by token address when both
   are USDC, USDC.e or USDT, and by the pool's own prices when the other token trades inside a 5% band around one
   dollar (`is_dollar_pegged`). Stablecoins pegged to another currency stay in: they are an asset priced in dollars.
2. A staked or wrapped form of an asset the survey already covers (ETH or BTC), other than WETH and WBTC themselves:
   wstETH, cbBTC and the like are the same exposure as the covered asset.

Every pool is evaluated against the criteria whether or not a rule excludes it, so the output also lists the pools
that meet the criteria and were excluded by a rule. Nothing is hidden by the rules.

The universe is the pools that qualify under the default TVL query (`v1`, the one the framework's liquidity loader
and B03 use). Pools that qualify only under the second query (`v2`) are listed apart and are not part of the
universe: the survey found the two queries disagree on mainnet, and the criteria are applied to each alone.

    python -m strategies.supply_demand_v1.dex_universe --raw-dir <folder> --write-json <file>   # needs the API key
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from strategies.supply_demand_v1.dex_venue_survey import (
    CHAINS,
    CRITERIA,
    TOKENS,
    Candidate,
    CandidateStats,
    SeriesData,
    Verdict,
    _d,
    _load_series,
    _m,
    build_stats,
    evaluate,
)

MAX_FEE_BPS = 5  # 0.05%
PEG_BAND = 0.05  # a token whose dollar price stays within 5% of one dollar is a dollar stablecoin
PEG_MIN_SAMPLES = 30
PEG_TAIL = 0.02  # the 2nd to the 98th percentile of the price decide, so a short depeg does not hide a stablecoin
SCHEMA_VERSION = 1

# Staked or wrapped forms of an asset the survey already covers. WETH and WBTC are the covered assets themselves and
# are matched by address, so they are never in these sets.
ETH_FORMS = frozenset(
    {"stETH", "wstETH", "weETH", "cbETH", "osETH", "rETH", "ezETH", "rsETH", "swETH", "ETHx", "frxETH", "sfrxETH"}
    | {"aBasWETH"}
)
BTC_FORMS = frozenset({"cbBTC", "tBTC", "LBTC", "eBTC", "solvBTC", "BTCB", "BTC.b", "renBTC"})

DOLLAR_SIDE = ("USDC", "USDT")  # native USDC (never the bridged USDC.e) and USDT


@dataclass(frozen=True)
class UniverseCandidate:
    candidate: Candidate
    other_symbol: str
    other_address: str
    quote_address: str
    underlying: str  # ETH, BTC, or the other token's own symbol
    exclusion: Optional[str]  # a rule that applies before any data is read


@dataclass(frozen=True)
class UniverseRow:
    uc: UniverseCandidate
    stats: CandidateStats
    verdict: Verdict
    pegged: bool = False  # the pool's prices say the other token is a dollar stablecoin

    @property
    def candidate_key(self) -> str:
        return self.uc.candidate.key

    @property
    def exclusion(self) -> Optional[str]:
        return self.uc.exclusion or pegged_exclusion(self.pegged)


@dataclass(frozen=True)
class Universe:
    checked: int
    qualifying: int  # meet both criteria, before the exclusion rules
    universe: Tuple[UniverseRow, ...]
    excluded_but_qualifying: Tuple[UniverseRow, ...]


# --- discovery --------------------------------------------------------------------------------------


def _fee(row: Mapping) -> int:
    return int(round(float(row["fee"])))


def _dollar_tokens(chain_id: int) -> Dict[str, str]:
    """Symbol -> lower-case address of the native dollar tokens (USDC, USDT) on a chain."""
    return {name: TOKENS[chain_id][name][0] for name in DOLLAR_SIDE if name in TOKENS[chain_id]}


def _all_dollar_addresses(chain_id: int) -> frozenset:
    return frozenset(addr for addr, group in TOKENS[chain_id].values() if group == "USD")


def _classify_other(chain_id: int, symbol: str, address: str) -> Tuple[str, Optional[str]]:
    """(underlying, exclusion rule) for the non-dollar token of a pool."""
    tokens = TOKENS[chain_id]
    if address in _all_dollar_addresses(chain_id):
        return "USD", "both tokens are dollar stablecoins"
    if "WETH" in tokens and address == tokens["WETH"][0]:
        return "ETH", None
    if "WBTC" in tokens and address == tokens["WBTC"][0]:
        return "BTC", None
    if symbol in ETH_FORMS:
        return "ETH", "staked or wrapped form of ETH, which the survey already covers"
    if symbol in BTC_FORMS:
        return "BTC", "staked or wrapped form of BTC, which the survey already covers"
    return symbol, None


def discover_universe(rows: Iterable[Mapping], chains: Sequence[int] = tuple(CHAINS)) -> List[UniverseCandidate]:
    """Every Uniswap v3 pool on `chains`, fee at most 0.05%, with a native dollar token (USDC or USDT) on one side.

    `rows` are pair-universe records (dicts). The dollar side is found by token contract address. `inverted` marks a
    pool the data set lists with the dollar token as base. A pool whose two tokens are both dollar tokens is a
    candidate with an exclusion, not dropped, so the output can say how many there were.
    """
    rows = list(rows)  # read once per chain below, so a generator must not be consumed by the first chain
    seen = set()
    out: List[UniverseCandidate] = []
    for chain_id in chains:
        chain = CHAINS[chain_id]
        dollar = _dollar_tokens(chain_id)
        by_addr = {addr: sym for sym, addr in dollar.items()}
        for r in rows:
            if r["chain_id"] != chain_id or r["exchange_slug"] != "uniswap-v3" or _fee(r) > MAX_FEE_BPS:
                continue
            t0, t1 = str(r["token0_address"]).lower(), str(r["token1_address"]).lower()
            if t0 not in by_addr and t1 not in by_addr:
                continue
            pair_id = int(r["pair_id"])
            if (chain_id, pair_id) in seen:
                continue
            seen.add((chain_id, pair_id))
            # when both sides are dollar tokens the stable-to-stable rule applies, whichever side is called "other"
            quote_addr, other_addr = (t0, t1) if t0 in by_addr else (t1, t0)
            other_sym = str(r["token1_symbol"] if other_addr == t1 else r["token0_symbol"])
            quote = by_addr[quote_addr]
            underlying, exclusion = _classify_other(chain_id, other_sym, other_addr)
            inverted = r["base_token_symbol"] == quote and r["base_token_symbol"] != other_sym
            out.append(
                UniverseCandidate(
                    Candidate(
                        key=f"{chain}:{str(r['address']).lower()}",
                        chain=chain,
                        chain_id=chain_id,
                        asset=other_sym,
                        quote=quote,
                        group=underlying,
                        kind="dollar",
                        fee_bps=_fee(r),
                        pair_id=pair_id,
                        pool_address=str(r["address"]),
                        inverted=inverted,
                    ),
                    other_sym,
                    other_addr,
                    quote_addr,
                    underlying,
                    exclusion,
                )
            )
    return out


# --- the dollar-peg test ----------------------------------------------------------------------------


def is_dollar_pegged(closes: Sequence[float], rates: Sequence[float]) -> bool:
    """True when the pool's prices say the non-dollar token is a dollar stablecoin.

    The data set's candle `close` is the base token's price in dollars as seen through the pool, and `exchange_rate`
    carries the other token's dollar value when the listing puts the dollar token in the base slot. So the product
    is the other token's dollar price whichever way the pool is listed. The token counts as pegged when the 2nd to
    98th percentile of that price lies inside a 5% band around one dollar. Fewer than 30 usable prices is unknown, and
    unknown is not pegged: the pool then stays in and the criteria decide.
    """
    usd = sorted(
        c * r
        for c, r in zip(closes, rates)
        if c is not None and r is not None and math.isfinite(c) and math.isfinite(r) and c > 0 and r > 0
    )
    n = len(usd)
    if n < PEG_MIN_SAMPLES:
        return False
    lo = usd[int(PEG_TAIL * n)]
    hi = usd[math.ceil((1 - PEG_TAIL) * n) - 1]
    eps = 1e-9
    return lo >= 1 - PEG_BAND - eps and hi <= 1 + PEG_BAND + eps


def pegged_exclusion(pegged: bool) -> Optional[str]:
    if not pegged:
        return None
    return "the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin)"


# --- selecting the universe -------------------------------------------------------------------------


def _order(row: UniverseRow):
    s = row.stats
    return (-s.worst_year_tvl, -s.window_months, row.candidate_key)


def build_universe(rows: Iterable[UniverseRow]) -> Universe:
    rows = list(rows)
    qualifying = [r for r in rows if r.verdict.qualifies]
    kept = sorted((r for r in qualifying if r.exclusion is None), key=_order)
    dropped = sorted((r for r in qualifying if r.exclusion is not None), key=_order)
    return Universe(len(rows), len(qualifying), tuple(kept), tuple(dropped))


# --- the committed file -----------------------------------------------------------------------------


def _iso(t: Optional[dt.datetime]) -> Optional[str]:
    return None if t is None else t.isoformat(timespec="seconds")


def universe_entry(row: UniverseRow, tvl_query: str, binance: Optional[Mapping]) -> dict:
    s, c = row.stats, row.uc.candidate
    return {
        "chain": c.chain,
        "chain_id": c.chain_id,
        "pool_address": c.pool_address,
        "pair_id": c.pair_id,
        "fee_bps": c.fee_bps,
        "asset": {"symbol": row.uc.other_symbol, "address": row.uc.other_address},
        "quote": {"symbol": c.quote, "address": row.uc.quote_address},
        "underlying": row.uc.underlying,
        "listed_with_quote_as_base": c.inverted,
        "tvl_query": tvl_query,
        "priced_window": {
            "start": _iso(s.window_start),
            "end": _iso(s.window_end),
            "months": round(s.window_months, 2),
        },
        "yearly_median_tvl_usd": {
            str(y): round(v, 2) for y, v in sorted(s.yearly_median_tvl.items()) if v is not None
        },
        "yearly_daily_samples": {str(y): n for y, n in sorted(s.yearly_samples.items())},
        "binance": dict(binance) if binance else {"symbol": None, "status": "not checked", "first_day": None},
    }


def _excluded_entry(row: UniverseRow) -> dict:
    s, c = row.stats, row.uc.candidate
    return {
        "chain": c.chain,
        "pool_address": c.pool_address,
        "pair": f"{row.uc.other_symbol}/{c.quote}",
        "fee_bps": c.fee_bps,
        "reason": row.exclusion,
        "worst_year_median_tvl_usd": round(s.worst_year_tvl, 2),
        "priced_window_months": round(s.window_months, 2),
    }


def universe_file_payload(
    uni: Universe, measured_on: str, binance_by_key: Mapping[str, Mapping], v2_only: Sequence[dict]
) -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "measured_on": measured_on,
        "note": "Liquidity only. No strategy was run. Measured from the Trading Strategy data set; CI cannot rerun it.",
        "tvl_query": "v1",
        "max_fee_bps": MAX_FEE_BPS,
        "criteria": {**asdict(CRITERIA), "min_window_months": CRITERIA.min_window_months},
        "pools_checked": uni.checked,
        "qualifying_before_exclusions": uni.qualifying,
        "universe": [universe_entry(r, "v1", binance_by_key.get(r.candidate_key)) for r in uni.universe],
        "excluded_but_qualifying": [_excluded_entry(r) for r in uni.excluded_but_qualifying],
        "v2_only": list(v2_only),
    }


def write_universe_file(path: Path, payload: dict, problems: Sequence[str]) -> bool:
    """Write the universe file only when no fetch failed, whole or not at all. Returns whether it wrote."""
    if problems:
        return False
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n")
    tmp.replace(path)
    return True


# --- Binance ----------------------------------------------------------------------------------------


def binance_symbol_for(underlying: str, asset_symbol: str) -> str:
    """The Binance spot USDT pair that matches a pool's asset: ETH for WETH, BTC for WBTC, else the symbol."""
    base = underlying if underlying in ("ETH", "BTC") else asset_symbol
    return f"{base.upper()}USDT"


def first_kline_day(klines: Sequence[Sequence]) -> Optional[str]:
    """The UTC date of the first candle in a Binance klines answer (open time in milliseconds), or None."""
    if not klines:
        return None
    return dt.datetime.fromtimestamp(int(klines[0][0]) / 1000, dt.UTC).date().isoformat()


def validate_base_url(url: str) -> str:
    """The Binance host must be an https URL: urllib would also open file: and ftp: addresses."""
    if not url.lower().startswith("https://"):
        raise ValueError("BASE_BINANCE_API_URL must start with https://")
    return url.rstrip("/")


def check_binance(symbol: str, base_url: str) -> dict:
    """Does Binance spot list `symbol` (a USDT pair), and since which day? Two small public requests, no key."""
    import urllib.error
    import urllib.parse
    import urllib.request

    def get(path: str, params: Mapping[str, str]):
        url = f"{base_url.rstrip('/')}{path}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310 - fixed public host from the environment
            return json.load(resp)

    try:
        info = get("/api/v3/exchangeInfo", {"symbol": symbol})
        status = info["symbols"][0]["status"]
    except urllib.error.HTTPError as exc:
        if exc.code == 400:  # unknown symbol
            return {"symbol": symbol, "status": "not listed", "first_day": None}
        raise
    params = {"symbol": symbol, "interval": "1d", "startTime": "0", "limit": "1"}
    first = first_kline_day(get("/api/v3/klines", params))
    return {"symbol": symbol, "status": status, "first_day": first}


# --- text output ------------------------------------------------------------------------------------


def tvl_text(x: Optional[float]) -> str:
    """A TVL for a table. The data set holds a few values no pool can hold; they are flagged, not printed."""
    if x is not None and x > 1e12:
        return "over $1 trillion (data artifact)"
    return _m(x)


def _name(r: UniverseRow) -> str:
    c = r.uc.candidate
    return f"{r.uc.other_symbol}/{c.quote} {c.fee_bps / 100:g}% {c.chain.capitalize()}"


def format_universe_table(rows: Sequence[UniverseRow], binance_by_key: Mapping[str, Mapping]) -> str:
    lines = [
        "| Pool | Pool contract | Listed as | Priced window (months) | Median TVL by year | Binance spot "
        "| Underlying |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        s, c = r.stats, r.uc.candidate
        years = ", ".join(f"{y}: {tvl_text(v)}" for y, v in sorted(s.yearly_median_tvl.items()))
        b = binance_by_key.get(r.candidate_key) or {}
        if b.get("first_day"):
            bn = f"{b.get('symbol')} since {b.get('first_day')} ({b.get('status')})"
        else:
            bn = f"{b.get('symbol')}: {b.get('status', 'not checked')}"
        listed = "quote as base" if c.inverted else "as named"
        lines.append(
            f"| {_name(r)} | `{c.pool_address}` | {listed} "
            f"| {_d(s.window_start)} to {_d(s.window_end)} ({s.window_months:.1f}) | {years} | {bn} "
            f"| {r.uc.underlying} |"
        )
    return "\n".join(lines)


def format_one_criterion(rows: Sequence[UniverseRow]) -> str:
    """Every pool that meets the history criterion or the liquidity criterion but not both, deepest first."""
    lines = [
        "| Pool | Priced window (months) | Worst-year median TVL | Years under floor | Meets history "
        "| Meets liquidity | Excluded by a rule |",
        "|---|---|---|---|---|---|---|",
    ]
    near = sorted(
        (r for r in rows if not r.verdict.qualifies and (r.verdict.history_ok or r.verdict.liquidity_ok)), key=_order
    )
    for r in near:
        s, c, v = r.stats, r.uc.candidate, r.verdict
        win = "none"
        if s.window_start is not None:
            win = f"{_d(s.window_start)} to {_d(s.window_end)} ({s.window_months:.1f})"
        years = ", ".join(str(y) for y in v.failing_years) or "none"
        lines.append(
            f"| {_name(r)} (`{c.pool_address}`) | {win} | {tvl_text(s.worst_year_tvl) if s.window_start else 'n/a'} "
            f"| {years} | {'yes' if v.history_ok else 'no'} | {'yes' if v.liquidity_ok else 'no'} "
            f"| {r.exclusion or 'no'} |"
        )
    return "\n".join(lines)


def format_counts(rows: Sequence[UniverseRow]) -> str:
    by: Dict[str, List[UniverseRow]] = defaultdict(list)
    for r in rows:
        by[r.uc.candidate.chain].append(r)
    lines = [
        "| Chain | Pools checked | Stable to stable | Staked or wrapped ETH/BTC | Pegged by their prices "
        "| Left to judge | No TVL series | Meet history | Meet liquidity | Qualify |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    tot = [0] * 9
    for chain in sorted(by):
        rs = by[chain]
        stable = sum(1 for r in rs if r.uc.exclusion and "dollar stablecoins" in r.uc.exclusion)
        wrapped = sum(1 for r in rs if r.uc.exclusion and "wrapped" in r.uc.exclusion)
        pegged = sum(1 for r in rs if r.uc.exclusion is None and r.pegged)
        judged = len(rs) - stable - wrapped - pegged
        # the criteria are applied to every pool, so these four count all of them, excluded or not
        no_tvl = sum(1 for r in rs if r.stats.tvl_first is None)
        hist = sum(1 for r in rs if r.verdict.history_ok)
        liq = sum(1 for r in rs if r.verdict.liquidity_ok)
        qual = sum(1 for r in rs if r.verdict.qualifies)
        vals = [len(rs), stable, wrapped, pegged, judged, no_tvl, hist, liq, qual]
        tot = [a + b for a, b in zip(tot, vals)]
        lines.append(f"| {chain} | " + " | ".join(str(v) for v in vals) + " |")
    lines.append("| all | " + " | ".join(str(v) for v in tot) + " |")
    return "\n".join(lines)


def format_exclusion_lists(rows: Sequence[UniverseRow]) -> str:
    """For each exclusion rule, how many pools it removed and the tokens it removed them for."""
    by: Dict[str, List[UniverseRow]] = defaultdict(list)
    for r in rows:
        if r.exclusion:
            by[r.exclusion].append(r)
    lines = []
    for rule in sorted(by):
        counts: Dict[str, int] = defaultdict(int)
        for r in by[rule]:
            counts[r.uc.other_symbol] += 1
        symbols = ", ".join(f"{sym} ({n})" for sym, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
        lines.append(f"- {rule}: {len(by[rule])} pools. Other token (pools): {symbols}")
    return "\n".join(lines) if lines else "No pool was excluded by a rule."


def format_excluded(uni: Universe) -> str:
    if not uni.excluded_but_qualifying:
        return "No pool that an exclusion rule removed meets the criteria."
    lines = ["| Pool | Rule | Worst-year median TVL | Priced window (months) |", "|---|---|---|---|"]
    for r in uni.excluded_but_qualifying:
        c = r.uc.candidate
        lines.append(
            f"| {_name(r)} (`{c.pool_address}`) "
            f"| {r.exclusion} | {_m(r.stats.worst_year_tvl)} | {r.stats.window_months:.1f} |"
        )
    return "\n".join(lines)


# --- run --------------------------------------------------------------------------------------------


def _evaluate_chain(client, ucs: Sequence[UniverseCandidate], raw_dir: Optional[Path], tvl_query: str):
    data, errors, empties = _load_series(client, [u.candidate for u in ucs], raw_dir, tvl_query)
    rows: List[UniverseRow] = []
    for u in ucs:
        series: SeriesData = data[u.candidate.pair_id]
        stats = build_stats(u.candidate, series)
        pegged = is_dollar_pegged(series.candle_closes, series.candle_rates)
        rows.append(UniverseRow(u, stats, evaluate(stats), pegged))
    return rows, errors, empties


def main(argv: Optional[Sequence[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cache-path", type=Path, default=os.environ.get("TS_CACHE_PATH"))
    ap.add_argument("--raw-dir", type=Path, default=None, help="keep (and reuse) the raw series per pool here")
    ap.add_argument("--chains", nargs="+", choices=sorted(CHAINS.values()), default=sorted(CHAINS.values()))
    ap.add_argument("--write-json", type=Path, default=None, help="write the universe file here")
    ap.add_argument("--skip-binance", action="store_true", help="do not ask Binance which pairs exist")
    args = ap.parse_args(argv)

    api_key = os.environ.get("TRADING_STRATEGY_API_KEY")
    if not api_key:
        raise SystemExit("Set TRADING_STRATEGY_API_KEY in the environment before running this.")
    from tradingstrategy.client import Client

    client = Client.create_live_client(api_key=api_key, cache_path=args.cache_path, settings_path=None)
    del api_key
    pairs = client.fetch_pair_universe().to_pandas().to_dict("records")
    chain_ids = [cid for cid, name in CHAINS.items() if name in args.chains]
    ucs = discover_universe(pairs, chains=chain_ids)
    today = f"{dt.datetime.now(dt.UTC):%Y-%m-%d}"
    print(f"Universe survey run on {today}. Costs not priced and no strategy run: liquidity only.")
    print(f"Criteria: {CRITERIA}. Fee at most {MAX_FEE_BPS} bps. Pools found: {len(ucs)}.")

    results: Dict[str, List[UniverseRow]] = {"v1": [], "v2": []}
    problems: List[str] = []
    for query in ("v1", "v2"):
        for chain_id in chain_ids:  # one chain at a time
            chain_ucs = [u for u in ucs if u.candidate.chain_id == chain_id]
            rows, errors, empties = _evaluate_chain(client, chain_ucs, args.raw_dir, query)
            results[query] += rows
            by_id = {u.candidate.pair_id: u.candidate.name for u in chain_ucs}
            problems += [f"{query} {by_id[p]} [{e}]" for p, e in sorted(errors.items())]
            if empties:
                print(f"\n{query} {CHAINS[chain_id]}: fetches that returned no rows (not cached): {len(empties)} pools")

    uni = {q: build_universe(results[q]) for q in ("v1", "v2")}
    binance: Dict[str, dict] = {}
    base_url = validate_base_url(os.environ.get("BASE_BINANCE_API_URL", "https://data-api.binance.vision"))
    v1_keys = {r.candidate_key for r in uni["v1"].universe}
    wanted = list(uni["v1"].universe) + [r for r in uni["v2"].universe if r.candidate_key not in v1_keys]
    if not args.skip_binance:
        by_symbol: Dict[str, dict] = {}
        for r in wanted:
            sym = binance_symbol_for(r.uc.underlying, r.uc.other_symbol)
            if sym not in by_symbol:
                by_symbol[sym] = check_binance(sym, base_url)
            binance[r.candidate_key] = by_symbol[sym]

    v2_only = [
        universe_entry(r, "v2", binance.get(r.candidate_key))
        for r in uni["v2"].universe
        if r.candidate_key not in v1_keys
    ]
    for q in ("v1", "v2"):
        print(f"\n## Pools checked, by chain (TVL query {q})\n\n" + format_counts(results[q]))
        print(f"\n## What each exclusion rule removed ({q})\n\n" + format_exclusion_lists(results[q]))
        print(f"\n## Universe (TVL query {q}): {len(uni[q].universe)} pools\n")
        print(format_universe_table(uni[q].universe, binance))
        print(f"\n## Excluded by a rule but meeting the criteria ({q})\n\n" + format_excluded(uni[q]))
        print(f"\n## Pools that meet one criterion but not both ({q})\n\n" + format_one_criterion(results[q]))
    if problems:
        print("\nFetch errors (the pool is treated as having no data, so the universe is not valid): ")
        print("; ".join(problems))

    if args.write_json:
        payload = universe_file_payload(uni["v1"], today, binance, v2_only)
        if write_universe_file(args.write_json, payload, problems):
            print(f"\nWrote {args.write_json}")
        else:
            print(f"\nDid not write {args.write_json}: a fetch failed, so the universe is not valid.")
    if problems:
        raise SystemExit(f"{len(problems)} fetch(es) failed: the universe above is not valid. Fix and run again.")


if __name__ == "__main__":
    main()
