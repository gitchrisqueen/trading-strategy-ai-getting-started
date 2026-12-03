"""Tests for the tradable-universe survey (task B03b). Expected values are worked out by hand.

The selection logic is tested on synthetic data only: no network, no framework, no API key. The last block checks
the committed universe file against the criteria it records.
"""

import datetime as dt
import json
from pathlib import Path

import pytest

from strategies.supply_demand_v1.dex_universe import (
    MAX_FEE_BPS,
    PEG_BAND,
    UniverseRow,
    binance_symbol_for,
    build_universe,
    format_counts,
    format_exclusion_lists,
    format_one_criterion,
    tvl_text,
    discover_universe,
    first_kline_day,
    is_dollar_pegged,
    pegged_exclusion,
    universe_entry,
    universe_file_payload,
    validate_base_url,
    write_universe_file,
)
from strategies.supply_demand_v1.dex_venue_survey import (
    CRITERIA,
    SeriesData,
    build_stats,
    evaluate,
    window_months,
)

D = dt.datetime
DAY = dt.timedelta(days=1)
H4 = dt.timedelta(hours=4)

# Arbitrum token addresses, lower case
WETH = "0x82af49447d8a07e3bd95bd0d56f35241523fbab1"
WBTC = "0x2f2a2543b76a4166549f7aab2e75bef0aefc5b0f"
USDC = "0xaf88d065e77c8cc2239327c5edb3a432268e5831"  # native
USDC_E = "0xff970a61a04b1ca14834a43f5de4533ebddb5cc8"  # bridged
USDT = "0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9"
ARB = "0x912ce59144191c1204e64559fe8253a0e49e6548"
WSTETH = "0x5979d7b546e38e414f7e9822514be443a4800529"
DAI = "0xda10009cbd5d07dd0cecc66161fc93d7c9000da1"


def row(pair_id, t0, t1, s0, s1, base, quote, fee, chain=42161, exchange="uniswap-v3"):
    return {
        "pair_id": pair_id,
        "chain_id": chain,
        "exchange_slug": exchange,
        "address": f"0xPool{pair_id}",
        "token0_address": t0,
        "token1_address": t1,
        "token0_symbol": s0,
        "token1_symbol": s1,
        "base_token_symbol": base,
        "quote_token_symbol": quote,
        "fee": fee,
    }


ROWS = [
    row(1, WETH, USDC, "WETH", "USDC", "WETH", "USDC", 5),  # kept
    row(2, WETH, USDC, "WETH", "USDC", "WETH", "USDC", 30),  # fee too high
    row(3, WETH, USDC, "WETH", "USDC", "WETH", "USDC", 1),  # kept (0.01%)
    row(4, USDC, ARB, "USDC", "ARB", "ARB", "USDC", 5.0),  # kept, float fee
    row(5, ARB, USDT, "ARB", "USDT", "ARB", "USDT", 4),  # kept (0.04%)
    row(6, WETH, USDC_E, "WETH", "USDC", "WETH", "USDC", 5),  # bridged USDC.e is not a native dollar side
    row(7, USDC, USDT, "USDC", "USDT", "USDT", "USDC", 1),  # stable to stable
    row(8, WSTETH, USDC, "wstETH", "USDC", "wstETH", "USDC", 5),  # staked form of ETH
    row(9, WETH, USDC, "WETH", "USDC", "WETH", "USDC", 5, exchange="sushiswap"),  # not Uniswap v3
    row(10, WETH, USDC, "WETH", "USDC", "WETH", "USDC", 5, chain=999),  # chain not surveyed
    row(11, WBTC, USDT, "WBTC", "USDT", "WBTC", "USDT", 5),  # kept
    row(12, USDC_E, USDT, "USDC", "USDT", "USDC", "USDT", 1),  # stable to stable (bridged)
    row(13, WETH, USDC, "WETH", "USDC", "USDC", "WETH", 5),  # kept, listed with the quote token as base
]


def test_fee_ceiling_is_five_bps():
    assert MAX_FEE_BPS == 5


def test_discovery_keeps_only_uniswap_v3_dollar_pools_at_or_under_five_bps():
    found = {u.candidate.pair_id for u in discover_universe(ROWS, chains=(42161,))}
    assert found == {1, 3, 4, 5, 7, 8, 11, 12, 13}


def test_usdce_alone_other_chains_and_other_exchanges_are_not_candidates():
    found = {u.candidate.pair_id for u in discover_universe(ROWS, chains=(42161,))}
    assert not found & {2, 6, 9, 10}


def test_candidate_fields_name_the_other_asset_and_the_dollar_side():
    by_id = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    a = by_id[4]  # USDC / ARB, 0.05%
    assert (a.candidate.asset, a.candidate.quote, a.candidate.fee_bps) == ("ARB", "USDC", 5)
    assert a.other_address == ARB and a.quote_address == USDC
    assert by_id[5].candidate.quote == "USDT" and by_id[5].candidate.fee_bps == 4
    assert a.candidate.chain == "arbitrum" and a.candidate.pool_address == "0xPool4"


def test_inverted_means_the_listing_prints_the_dollar_token_as_base():
    by_id = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    assert by_id[13].candidate.inverted is True
    assert by_id[1].candidate.inverted is False
    assert by_id[4].candidate.inverted is False  # USDC is token0 but ARB is the listed base


def test_the_key_includes_the_pool_address_so_two_tokens_with_one_symbol_do_not_collide():
    a = row(21, WETH, USDC, "FAKE", "USDC", "FAKE", "USDC", 5)
    b = row(22, ARB, USDC, "FAKE", "USDC", "FAKE", "USDC", 5)
    keys = [u.candidate.key for u in discover_universe([a, b], chains=(42161,))]
    assert len(set(keys)) == 2


def test_stable_to_stable_and_staked_forms_are_marked_excluded_with_a_reason():
    by_id = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    assert "dollar stablecoins" in by_id[7].exclusion
    assert "dollar stablecoins" in by_id[12].exclusion  # bridged USDC.e against USDT
    assert "staked or wrapped form of ETH" in by_id[8].exclusion
    for pid in (1, 3, 4, 5, 11, 13):
        assert by_id[pid].exclusion is None


def test_weth_and_wbtc_are_assets_not_wrappers_and_carry_their_underlying():
    by_id = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    assert by_id[1].underlying == "ETH" and by_id[1].exclusion is None
    assert by_id[11].underlying == "BTC" and by_id[11].exclusion is None
    assert by_id[4].underlying == "ARB"
    assert by_id[8].underlying == "ETH"  # its exclusion names the family


def test_discovery_counts_each_pool_once_per_chain_set():
    rows = ROWS + [dict(ROWS[0], pair_id=1)]  # a duplicate pair id is one pool
    ids = [u.candidate.pair_id for u in discover_universe(rows, chains=(42161,))]
    assert len(ids) == len(set(ids))


# --- the dollar-peg test, from the data -------------------------------------------------------------


def test_a_flat_series_near_one_dollar_is_pegged():
    closes = [1.0 + 0.001 * ((i % 5) - 2) for i in range(200)]
    assert is_dollar_pegged(closes, [1.0] * 200)


def test_the_peg_uses_close_times_exchange_rate():
    # listed with USDC as base: close is ~1 and the exchange rate carries the other token's dollar value
    closes = [1.0] * 200
    rates = [2000.0 + i for i in range(200)]
    assert not is_dollar_pegged(closes, rates)


def test_a_five_percent_drift_is_not_pegged_and_the_band_is_inclusive_at_the_edge():
    assert PEG_BAND == 0.05
    wobble = [1.0] * 190 + [1.06] * 10  # 5% of the rows above the band: the 98th percentile is out
    assert not is_dollar_pegged(wobble, [1.0] * 200)
    edge = [0.95 if i % 2 else 1.05 for i in range(200)]
    assert is_dollar_pegged(edge, [1.0] * 200)


def test_a_few_outliers_do_not_unpeg_a_stablecoin():
    closes = [1.0] * 196 + [0.5, 0.5, 1.5, 1.5]  # 2% of the rows: inside the 2nd to 98th percentile cut
    assert is_dollar_pegged(closes, [1.0] * 200)


def test_too_few_prices_means_unknown_not_pegged():
    assert not is_dollar_pegged([1.0] * 10, [1.0] * 10)
    assert not is_dollar_pegged([], [])
    assert not is_dollar_pegged([1.0] * 50, [float("nan")] * 50)  # no usable exchange rate: cannot tell


def test_a_euro_stablecoin_is_not_a_dollar_stablecoin():
    closes = [1.05 + 0.1 * i / 200 for i in range(200)]  # 1.05 to 1.15: outside a 5% band around 1
    assert not is_dollar_pegged(closes, [1.0] * 200)


def test_pegged_exclusion_text_is_none_when_not_pegged():
    assert pegged_exclusion(False) is None
    assert "dollar" in pegged_exclusion(True) and "5%" in pegged_exclusion(True)


# --- selecting the universe -------------------------------------------------------------------------


def series(start, days, tvl, closes=None):
    candles = [start + i * H4 for i in range(days * 6)]
    stamps = [start + i * DAY for i in range(days)]
    return SeriesData(
        candles,
        [1_000.0] * len(candles),
        stamps,
        [tvl] * days,
        closes if closes is not None else [1.0] * len(candles),
        [2000.0] * len(candles),
    )


def make_row(uc, data, pegged=False):
    stats = build_stats(uc.candidate, data)
    verdict = evaluate(stats)
    return UniverseRow(uc, stats, verdict, pegged)


def test_universe_is_the_qualifying_pools_without_an_exclusion():
    ucs = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    long_deep = series(D(2023, 1, 1), 1200, 50e6)  # about 39 months, $50M
    shallow = series(D(2023, 1, 1), 1200, 5e6)
    short = series(D(2025, 1, 1), 300, 50e6)
    rows = [
        make_row(ucs[1], long_deep),  # qualifies
        make_row(ucs[3], shallow),  # fails liquidity
        make_row(ucs[4], short),  # fails history
        make_row(ucs[7], long_deep),  # qualifies but is stable to stable
        make_row(ucs[8], long_deep),  # qualifies but is a staked form
        make_row(ucs[11], long_deep, pegged=True),  # qualifies on the numbers but the data says it is pegged
    ]
    uni = build_universe(rows)
    assert [r.candidate_key for r in uni.universe] == [ucs[1].candidate.key]
    assert {r.candidate_key for r in uni.excluded_but_qualifying} == {
        ucs[7].candidate.key,
        ucs[8].candidate.key,
        ucs[11].candidate.key,
    }
    assert uni.checked == 6
    assert uni.qualifying == 4  # before exclusions


def test_an_empty_universe_is_a_valid_answer():
    ucs = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    uni = build_universe([make_row(ucs[1], series(D(2023, 1, 1), 1200, 5e6))])
    assert uni.universe == () and uni.qualifying == 0 and uni.checked == 1


def test_universe_order_is_deepest_worst_year_first_then_key():
    ucs = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    rows = [
        make_row(ucs[3], series(D(2023, 1, 1), 1200, 30e6)),
        make_row(ucs[1], series(D(2023, 1, 1), 1200, 60e6)),
        make_row(ucs[13], series(D(2023, 1, 1), 1200, 30e6)),
    ]
    keys = [r.candidate_key for r in build_universe(rows).universe]
    assert keys[0] == ucs[1].candidate.key
    assert keys[1:] == sorted(keys[1:])


# --- text output ------------------------------------------------------------------------------------


def test_tvl_text_flags_values_no_pool_can_hold():
    assert tvl_text(23_030_000.0) == "$23.03M"
    assert tvl_text(7.2e40) == "over $1 trillion (data artifact)"
    assert tvl_text(None) == "n/a"


def test_one_criterion_table_lists_pools_that_pass_history_or_liquidity_and_says_if_a_rule_excludes_them():
    ucs = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    rows = [
        make_row(ucs[1], series(D(2023, 1, 1), 1200, 50e6)),  # qualifies: not a miss
        make_row(ucs[3], series(D(2023, 1, 1), 1200, 5e6)),  # history only
        make_row(ucs[4], series(D(2025, 1, 1), 300, 50e6)),  # liquidity only
        make_row(ucs[5], series(D(2025, 1, 1), 300, 5e6)),  # neither
        make_row(ucs[7], series(D(2025, 1, 1), 300, 50e6)),  # liquidity only, stable to stable
    ]
    text = format_one_criterion(rows)
    assert "0xPool3" in text and "0xPool4" in text and "0xPool7" in text
    assert "0xPool1" not in text and "0xPool5" not in text
    assert "both tokens are dollar stablecoins" in text


def test_counts_table_has_a_total_row_and_counts_pools_with_no_tvl_series():
    ucs = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    no_tvl = SeriesData([D(2024, 1, 1) + i * H4 for i in range(60)], [1.0] * 60, [], [], [1.0] * 60, [1.0] * 60)
    rows = [make_row(ucs[1], series(D(2023, 1, 1), 1200, 50e6)), make_row(ucs[3], no_tvl)]
    text = format_counts(rows)
    last = text.splitlines()[-1]
    assert last.startswith("| all | 2 |")
    assert "No TVL series" in text


def test_exclusion_lists_name_the_symbols_each_rule_removed_with_pool_counts():
    ucs = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    rows = [
        make_row(ucs[1], series(D(2023, 1, 1), 100, 50e6)),
        make_row(ucs[7], series(D(2023, 1, 1), 100, 50e6)),
        make_row(ucs[12], series(D(2023, 1, 1), 100, 50e6)),
        make_row(ucs[8], series(D(2023, 1, 1), 100, 50e6)),
        make_row(ucs[4], series(D(2023, 1, 1), 100, 50e6), pegged=True),
    ]
    text = format_exclusion_lists(rows)
    assert "both tokens are dollar stablecoins: 2 pools" in text
    assert "wstETH" in text and "staked or wrapped form of ETH" in text
    assert "ARB (1)" in text
    assert "WETH (" not in text  # the covered assets themselves are never listed as removed


def test_loader_keeps_price_columns_when_present_and_loads_an_older_cache_without_them():
    import pandas as pd

    from strategies.supply_demand_v1.dex_venue_survey import _to_series

    t = pd.DataFrame({"timestamp": [D(2024, 1, 1)], "close": [5.0]})
    with_prices = pd.DataFrame(
        {"timestamp": [D(2024, 1, 1, 4), D(2024, 1, 1)], "volume": [2.0, 1.0], "close": [1.02, 1.01],
         "exchange_rate": [3.0, 2.0]}
    )
    s = _to_series(with_prices, t)
    assert list(s.candle_times) == [D(2024, 1, 1), D(2024, 1, 1, 4)]  # sorted by time
    assert list(s.candle_closes) == [1.01, 1.02] and list(s.candle_rates) == [2.0, 3.0]
    old = pd.DataFrame({"timestamp": [D(2024, 1, 1)], "volume": [1.0]})  # a cache from the first survey
    s2 = _to_series(old, t)
    assert list(s2.candle_volumes) == [1.0] and list(s2.candle_closes) == [] and list(s2.candle_rates) == []
    assert not is_dollar_pegged(s2.candle_closes, s2.candle_rates)  # no prices: unknown, not pegged


# --- the file entry ---------------------------------------------------------------------------------


def test_entry_records_what_a_later_task_needs():
    ucs = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    r = make_row(ucs[13], series(D(2023, 1, 1), 1200, 50e6))
    binance = {"symbol": "ETHUSDT", "status": "TRADING", "first_day": "2017-08-17"}
    e = universe_entry(r, "v1", binance)
    assert e["chain"] == "arbitrum" and e["chain_id"] == 42161
    assert e["pool_address"] == "0xPool13" and e["pair_id"] == 13
    assert e["fee_bps"] == 5 and e["listed_with_quote_as_base"] is True
    assert e["asset"] == {"symbol": "WETH", "address": WETH}
    assert e["quote"] == {"symbol": "USDC", "address": USDC}
    assert e["underlying"] == "ETH"
    assert e["tvl_query"] == "v1"
    assert e["priced_window"]["start"] == "2023-01-02T00:00:00" and e["priced_window"]["months"] > 36
    assert e["yearly_median_tvl_usd"] == {"2023": 50e6, "2024": 50e6, "2025": 50e6, "2026": 50e6}
    assert set(e["yearly_daily_samples"]) == {"2023", "2024", "2025", "2026"}
    assert e["binance"] == binance
    json.dumps(e)  # serialisable


def test_payload_carries_the_rule_the_criteria_and_the_counts():
    ucs = {u.candidate.pair_id: u for u in discover_universe(ROWS, chains=(42161,))}
    rows = [make_row(ucs[1], series(D(2023, 1, 1), 1200, 50e6))]
    payload = universe_file_payload(
        build_universe(rows), "2026-12-03", {rows[0].candidate_key: {"symbol": "ETHUSDT"}}, v2_only=()
    )
    assert payload["measured_on"] == "2026-12-03"
    assert payload["tvl_query"] == "v1"
    assert payload["criteria"]["liquidity_floor_usd"] == 20_000_000
    assert payload["criteria"]["min_window_months"] == 36
    assert payload["max_fee_bps"] == 5
    assert payload["pools_checked"] == 1 and len(payload["universe"]) == 1
    assert payload["v2_only"] == []
    json.dumps(payload)


# --- Binance -----------------------------------------------------------------------------------------


def test_binance_symbol_uses_the_underlying_for_wrapped_ether_and_bitcoin():
    assert binance_symbol_for("ETH", "WETH") == "ETHUSDT"
    assert binance_symbol_for("BTC", "WBTC") == "BTCUSDT"
    assert binance_symbol_for("ARB", "ARB") == "ARBUSDT"
    assert binance_symbol_for("LINK", "LINK") == "LINKUSDT"


def test_first_kline_day_reads_the_open_time_of_the_first_daily_candle():
    ms = int(dt.datetime(2017, 8, 17, tzinfo=dt.UTC).timestamp() * 1000)
    assert first_kline_day([[ms, "1", "2", "0.5", "1.5", "10", ms + 86_399_999]]) == "2017-08-17"
    assert first_kline_day([]) is None


def test_a_failed_fetch_never_overwrites_or_creates_the_universe_file(tmp_path):
    target = tmp_path / "dex_universe.json"
    target.write_text('{"keep": true}\n')
    assert write_universe_file(target, {"universe": []}, problems=["v1 X [candles: NoJSONLData]"]) is False
    assert target.read_text() == '{"keep": true}\n'  # byte-identical
    fresh = tmp_path / "new.json"
    assert write_universe_file(fresh, {"universe": []}, problems=["boom"]) is False
    assert not fresh.exists()


def test_a_clean_run_writes_the_file_whole_and_leaves_no_temp_file(tmp_path):
    target = tmp_path / "dex_universe.json"
    assert write_universe_file(target, {"universe": [1]}, problems=[]) is True
    assert json.loads(target.read_text()) == {"universe": [1]}
    assert [p.name for p in tmp_path.iterdir()] == ["dex_universe.json"]


def test_binance_base_url_must_be_https():
    assert validate_base_url("https://data-api.binance.vision/") == "https://data-api.binance.vision"
    for bad in ("file:///etc/passwd", "ftp://example.com", "http://example.com", "data-api.binance.vision"):
        with pytest.raises(ValueError):
            validate_base_url(bad)


def test_discovery_accepts_a_generator_of_rows():
    found = discover_universe((r for r in ROWS), chains=(42161, 8453, 1))
    assert {u.candidate.pair_id for u in found} == {1, 3, 4, 5, 7, 8, 11, 12, 13}


def test_committed_counts_add_up():
    data = json.loads(FILE.read_text())
    assert data["qualifying_before_exclusions"] == len(data["universe"]) + len(data["excluded_but_qualifying"])


# --- the committed universe file --------------------------------------------------------------------

FILE = Path(__file__).resolve().parents[1] / "strategies" / "supply_demand_v1" / "dex_universe.json"
HEX = set("0123456789abcdefABCDEF")


@pytest.fixture(scope="module")
def committed():
    return json.loads(FILE.read_text())


def test_file_top_level_shape(committed):
    for key in (
        "measured_on",
        "tvl_query",
        "criteria",
        "max_fee_bps",
        "pools_checked",
        "universe",
        "v2_only",
        "excluded_but_qualifying",
    ):
        assert key in committed
    assert committed["tvl_query"] == "v1"
    dt.date.fromisoformat(committed["measured_on"])
    assert committed["criteria"]["liquidity_floor_usd"] == CRITERIA.liquidity_floor_usd
    assert committed["criteria"]["min_window_months"] == CRITERIA.min_window_months
    assert committed["criteria"]["min_year_samples"] == CRITERIA.min_year_samples
    assert committed["max_fee_bps"] == MAX_FEE_BPS
    assert committed["pools_checked"] >= len(committed["universe"])


def test_file_entries_have_the_documented_shape(committed):
    seen = set()
    for e in committed["universe"] + committed["v2_only"]:
        assert e["chain"] in ("ethereum", "base", "arbitrum")
        assert e["chain_id"] in (1, 8453, 42161)
        addr = e["pool_address"]
        assert addr.startswith("0x") and len(addr) == 42 and set(addr[2:]) <= HEX
        assert isinstance(e["pair_id"], int)
        assert isinstance(e["fee_bps"], int) and 0 < e["fee_bps"] <= MAX_FEE_BPS
        assert e["quote"]["symbol"] in ("USDC", "USDT")
        for side in ("asset", "quote"):
            a = e[side]["address"]
            assert a.startswith("0x") and len(a) == 42 and e[side]["symbol"]
        assert isinstance(e["listed_with_quote_as_base"], bool)
        assert e["underlying"]
        assert set(e["binance"]) >= {"symbol", "status", "first_day"}
        ident = (e["chain_id"], addr.lower())
        assert ident not in seen
        seen.add(ident)


def test_every_universe_entry_meets_the_criteria_as_recorded(committed):
    for e in committed["universe"]:
        w = e["priced_window"]
        start, end = dt.datetime.fromisoformat(w["start"]), dt.datetime.fromisoformat(w["end"])
        assert window_months(start, end) == pytest.approx(w["months"], abs=0.05)
        assert w["months"] >= committed["criteria"]["min_window_months"]
        years = list(range(start.year, (end - dt.timedelta(microseconds=1)).year + 1))
        assert sorted(int(y) for y in e["yearly_median_tvl_usd"]) == years
        assert sorted(int(y) for y in e["yearly_daily_samples"]) == years
        for y in years:
            assert e["yearly_median_tvl_usd"][str(y)] >= committed["criteria"]["liquidity_floor_usd"]
            assert e["yearly_daily_samples"][str(y)] >= committed["criteria"]["min_year_samples"]
        assert e["tvl_query"] == "v1"


def test_v2_only_entries_are_marked_v2_and_are_not_in_the_universe(committed):
    universe_ids = {(e["chain_id"], e["pool_address"].lower()) for e in committed["universe"]}
    for e in committed["v2_only"]:
        assert e["tvl_query"] == "v2"
        assert (e["chain_id"], e["pool_address"].lower()) not in universe_ids


def test_the_v1_pool_from_the_first_survey_is_in_the_universe(committed):
    addrs = {e["pool_address"].lower() for e in committed["universe"]}
    assert "0xc6962004f452be9203591991d15f6b388e09e8d0" in addrs  # WETH/USDC 0.05% Arbitrum, native USDC
