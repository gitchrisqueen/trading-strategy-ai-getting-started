"""Tests for the venue and liquidity survey (task B03a). Expected values are worked out by hand.

The selection logic is tested on synthetic data only: no network, no framework, no API key.
"""

import datetime as dt

import pytest

from strategies.supply_demand_v1.dex_venue_survey import (
    CRITERIA,
    Candidate,
    CandidateStats,
    SeriesData,
    SurveyCriteria,
    Verdict,
    build_stats,
    cached_fetch,
    check_known_pools,
    discover_candidates,
    evaluate,
    fetch_with_fallback,
    gas_share_of_round_trip,
    liquidity_by_year,
    priced_window,
    samples_by_year,
    rank_key,
    select_per_asset,
    sweep_candidate,
    walk_forward_folds,
    window_months,
)

D = dt.datetime
DAY = dt.timedelta(days=1)
H4 = dt.timedelta(hours=4)

WETH = "0x82af49447d8a07e3bd95bd0d56f35241523fbab1"
USDC_NATIVE = "0xaf88d065e77c8cc2239327c5edb3a432268e5831"
USDC_E = "0xff970a61a04b1ca14834a43f5de4533ebddb5cc8"
USDT = "0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9"
WBTC = "0x2f2a2543b76a4166549f7aab2e75bef0aefc5b0f"


def row(pair_id, t0, t1, s0, s1, base, quote, fee, chain=42161, exchange="uniswap-v3", address=None):
    return {
        "pair_id": pair_id,
        "chain_id": chain,
        "exchange_slug": exchange,
        "address": address or f"0xpool{pair_id}",
        "token0_address": t0,
        "token1_address": t1,
        "token0_symbol": s0,
        "token1_symbol": s1,
        "base_token_symbol": base,
        "quote_token_symbol": quote,
        "fee": fee,
    }


def daily(start, n, tvl):
    stamps = [start + i * DAY for i in range(n)]
    values = [tvl(i) if callable(tvl) else tvl for i in range(n)]
    return stamps, values


def series(start, days, tvl, volume=1_000.0):
    """4h candles and daily TVL samples for `days` days from `start`."""
    candles = [start + i * H4 for i in range(days * 6)]
    stamps, values = daily(start, days, tvl)
    return SeriesData(candles, [volume] * len(candles), stamps, values)


def stats_for(window_start, window_end, yearly, kind="dollar", group="ETH", key="k", months=None):
    cand = Candidate(
        key=key,
        chain="arbitrum",
        chain_id=42161,
        asset="WETH",
        quote="USDC",
        group=group,
        kind=kind,
        fee_bps=5,
        pair_id=1,
        pool_address="0x1",
        inverted=False,
    )
    m = window_months(window_start, window_end) if months is None else months
    return CandidateStats(
        candidate=cand,
        candle_first=window_start,
        candle_last=window_end,
        candle_count=1,
        candle_gaps=0,
        candle_missing=0,
        tvl_first=window_start,
        tvl_last=window_end,
        tvl_samples=1,
        tvl_expected=1,
        window_start=window_start,
        window_end=window_end,
        window_months=m,
        folds=walk_forward_folds(m),
        yearly_median_tvl=yearly,
        yearly_median_volume={},
    )


# --- the criteria are fixed in code before any result is read ---------------------------------------


def test_criteria_are_the_plan_values():
    assert CRITERIA.train_months == 12
    assert CRITERIA.test_fold_months == 3
    assert CRITERIA.min_test_folds == 4
    assert CRITERIA.holdout_months == 12
    assert CRITERIA.liquidity_floor_usd == 20_000_000
    assert CRITERIA.min_window_months == 36  # 12 train + 4 x 3 test + 12 holdout


def test_walk_forward_folds_counts_whole_folds_after_train_and_holdout():
    assert walk_forward_folds(36) == 4
    assert walk_forward_folds(35.99) == 3
    assert walk_forward_folds(24) == 0
    assert walk_forward_folds(10) == 0
    assert walk_forward_folds(48) == 8


def test_window_months_uses_average_month_length():
    assert window_months(D(2023, 1, 1), D(2026, 1, 1)) == pytest.approx(1096 / 30.4375)  # 2024 is a leap year
    with pytest.raises(ValueError):
        window_months(D(2024, 1, 2), D(2024, 1, 1))


# --- the priced window ------------------------------------------------------------------------------


def test_window_starts_when_both_a_candle_and_a_usable_tvl_sample_exist():
    # candles from Jan 1, TVL from Jan 10: the first TVL sample is complete on Jan 11
    candles = [D(2024, 1, 1) + i * H4 for i in range(6 * 60)]
    stamps, values = daily(D(2024, 1, 10), 30, 5_000_000)
    start, end = priced_window(candles, stamps, values)
    assert start == D(2024, 1, 11)
    # the last TVL sample (Feb 8) is complete on Feb 9; the last candle (Feb 29 20:00) closes Mar 1
    assert end == D(2024, 2, 9)


def test_window_starts_at_the_first_candle_when_it_is_later_than_the_tvl():
    candles = [D(2024, 3, 1) + i * H4 for i in range(6 * 10)]
    stamps, values = daily(D(2024, 1, 1), 100, 5_000_000)
    start, end = priced_window(candles, stamps, values)
    assert start == D(2024, 3, 1)
    assert end == D(2024, 3, 11)  # the last candle (Mar 10 20:00) closes on Mar 11


def test_dust_tvl_samples_do_not_start_the_window():
    # a day-one dust value of $0.04 is a pool that has not launched; the window starts after the first real sample
    candles = [D(2024, 1, 1) + i * H4 for i in range(6 * 30)]
    stamps = [D(2024, 1, 1), D(2024, 1, 2), D(2024, 1, 3)]
    values = [0.04, 306_000.0, 310_000.0]
    start, _ = priced_window(candles, stamps, values)
    assert start == D(2024, 1, 3)


def test_no_window_without_usable_tvl_or_candles():
    assert priced_window([], [D(2024, 1, 1)], [5e6]) is None
    assert priced_window([D(2024, 1, 1)], [], []) is None
    assert priced_window([D(2024, 1, 1)], [D(2024, 1, 1)], [10.0]) is None  # only dust


# --- liquidity by calendar year ---------------------------------------------------------------------


def test_liquidity_by_year_is_the_median_of_daily_samples_inside_the_window():
    stamps = [D(2023, 12, 30), D(2023, 12, 31), D(2024, 1, 1), D(2024, 1, 2), D(2024, 1, 3)]
    values = [1e6, 9e6, 30e6, 10e6, 20e6]
    out = liquidity_by_year(stamps, values, D(2023, 12, 31), D(2024, 1, 4))
    # window start Dec 31 drops the Dec 30 sample: 2023 holds one sample, 2024 holds three
    assert out == {2023: 9e6, 2024: 20e6}


def test_liquidity_by_year_has_an_entry_for_a_calendar_year_with_no_samples():
    stamps = [D(2022, 6, 1), D(2024, 6, 1)]
    out = liquidity_by_year(stamps, [30e6, 30e6], D(2022, 6, 1), D(2024, 6, 2))
    assert out[2023] is None
    assert out[2022] == 30e6 and out[2024] == 30e6


# --- the two criteria -------------------------------------------------------------------------------


def test_history_fails_just_under_36_months_and_passes_at_36():
    ok = {y: 30e6 for y in range(2021, 2027)}
    short = stats_for(D(2023, 12, 6), D(2026, 12, 3), ok)  # 1093 days = 35.9 months
    assert short.window_months < 36
    v = evaluate(short)
    assert not v.history_ok and v.liquidity_ok and not v.qualifies
    assert any("36" in r for r in v.reasons)
    enough = stats_for(D(2023, 12, 3), D(2026, 12, 3), ok)  # 1096 days = 36.0 months
    assert evaluate(enough).history_ok and evaluate(enough).qualifies


def test_liquidity_floor_is_inclusive_and_every_year_must_clear_it():
    base = dict(window_start=D(2022, 1, 1), window_end=D(2026, 1, 1))
    at_floor = stats_for(**base, yearly={2022: 20e6, 2023: 21e6, 2024: 22e6, 2025: 20e6, 2026: 20e6})
    assert evaluate(at_floor).liquidity_ok
    one_low = stats_for(**base, yearly={2022: 25e6, 2023: 19_999_999.0, 2024: 30e6, 2025: 30e6, 2026: 30e6})
    v = evaluate(one_low)
    assert not v.liquidity_ok and v.failing_years == (2023,)
    assert not v.qualifies


def test_a_year_with_no_samples_fails_the_liquidity_criterion():
    s = stats_for(D(2022, 1, 1), D(2025, 1, 1), {2022: 30e6, 2023: None, 2024: 30e6, 2025: 30e6})
    v = evaluate(s)
    assert not v.liquidity_ok and v.failing_years == (2023,)


def test_no_window_means_no_qualification():
    s = stats_for(D(2024, 1, 1), D(2024, 1, 2), {}, months=0)
    s = CandidateStats(**{**s.__dict__, "window_start": None, "window_end": None, "window_months": 0.0})
    v = evaluate(s)
    assert not v.qualifies and not v.history_ok and not v.liquidity_ok


def test_evaluate_never_looks_at_costs_or_break_even():
    # the verdict is a function of the window and the yearly TVL only
    s = stats_for(D(2022, 1, 1), D(2026, 1, 1), {y: 25e6 for y in range(2022, 2027)})
    assert evaluate(s) == evaluate(s)
    assert set(Verdict.__dataclass_fields__) == {"history_ok", "liquidity_ok", "qualifies", "failing_years", "reasons"}


# --- build_stats from synthetic series --------------------------------------------------------------


def test_build_stats_end_to_end_on_a_deep_long_pool():
    data = series(D(2023, 1, 1), 1500, 40_000_000)  # about 4.1 years of 40M TVL
    cand = stats_for(D(2023, 1, 1), D(2023, 1, 2), {}).candidate
    s = build_stats(cand, data)
    assert s.candle_count == 1500 * 6 and s.candle_gaps == 0 and s.candle_missing == 0
    assert s.candle_first == D(2023, 1, 1)
    assert s.tvl_first == D(2023, 1, 1) and s.tvl_samples == 1500 and s.tvl_coverage == pytest.approx(1.0)
    assert s.window_start == D(2023, 1, 2)
    assert s.window_months > 36 and s.folds >= 4
    assert evaluate(s).qualifies
    # median daily volume: six 4h candles of 1,000 each
    assert s.yearly_median_volume[2023] == pytest.approx(6_000.0)


def test_build_stats_counts_candle_and_tvl_gaps():
    data = series(D(2024, 1, 1), 10, 5_000_000)
    candles = [t for t in data.candle_times if not (D(2024, 1, 5) <= t < D(2024, 1, 6))]  # a missing day = 6 candles
    vols = [1.0] * len(candles)
    tvl_t = [t for t in data.tvl_times if t != D(2024, 1, 7)]
    tvl_v = [5_000_000.0] * len(tvl_t)
    cand = stats_for(D(2024, 1, 1), D(2024, 1, 2), {}).candidate
    s = build_stats(cand, SeriesData(candles, vols, tvl_t, tvl_v))
    assert s.candle_gaps == 1 and s.candle_missing == 6
    assert s.tvl_samples == 9 and s.tvl_expected == 10 and s.tvl_coverage == pytest.approx(0.9)


def test_build_stats_with_no_tvl_series():
    cand = stats_for(D(2024, 1, 1), D(2024, 1, 2), {}).candidate
    s = build_stats(cand, SeriesData([D(2024, 1, 1), D(2024, 1, 1, 4)], [1.0, 1.0], [], []))
    assert s.tvl_first is None and s.window_start is None and s.tvl_coverage is None
    assert not evaluate(s).qualifies


# --- selection --------------------------------------------------------------------------------------


def verdicted(*stats):
    return [(s, evaluate(s)) for s in stats]


def deep(key, tvl=30e6, start=D(2022, 1, 1), kind="dollar", group="ETH"):
    return stats_for(start, D(2026, 1, 1), {y: tvl for y in range(start.year, 2027)}, kind=kind, group=group, key=key)


def test_select_picks_the_deepest_worst_year_among_qualifiers():
    a, b = deep("a", 30e6), deep("b", 45e6)
    sel = select_per_asset(verdicted(a, b))
    assert sel["ETH"].chosen == "b" and not sel["ETH"].cross_fallback


def test_select_breaks_a_tie_by_longer_window_then_key():
    a = deep("a", 30e6, start=D(2022, 1, 1))
    b = deep("b", 30e6, start=D(2021, 1, 1))
    assert select_per_asset(verdicted(a, b))["ETH"].chosen == "b"
    c, d = deep("c", 30e6), deep("d", 30e6)
    assert select_per_asset(verdicted(d, c))["ETH"].chosen == "c"


def test_worst_year_not_best_year_decides():
    yearly = {2022: 20e6, 2023: 500e6, 2024: 500e6, 2025: 500e6, 2026: 500e6}
    spiky = stats_for(D(2022, 1, 1), D(2026, 1, 1), yearly, key="spiky")
    steady = deep("steady", 30e6)
    assert select_per_asset(verdicted(spiky, steady))["ETH"].chosen == "steady"


def test_a_non_qualifier_is_never_chosen_and_none_is_a_valid_answer():
    shallow = deep("shallow", 5e6)
    short = deep("short", 50e6, start=D(2025, 1, 1))
    sel = select_per_asset(verdicted(shallow, short))
    assert sel["ETH"].chosen is None and sel["ETH"].qualifying == ()


def test_assets_are_selected_independently():
    eth = deep("eth", 30e6, group="ETH")
    btc = deep("btc", 5e6, group="BTC")
    sel = select_per_asset(verdicted(eth, btc))
    assert sel["ETH"].chosen == "eth" and sel["BTC"].chosen is None


def test_a_cross_pool_is_used_only_when_no_dollar_pool_qualifies():
    cross = deep("cross", 400e6, kind="cross", group="BTC")
    dollar = deep("dollar", 25e6, group="BTC")
    sel = select_per_asset(verdicted(cross, dollar))
    assert sel["BTC"].chosen == "dollar" and not sel["BTC"].cross_fallback
    weak_dollar = deep("weak", 5e6, group="BTC")
    sel = select_per_asset(verdicted(cross, weak_dollar))
    assert sel["BTC"].chosen == "cross" and sel["BTC"].cross_fallback


def test_rank_key_orders_qualifiers_before_near_misses():
    q = deep("q", 25e6)
    liq_only = stats_for(D(2025, 1, 1), D(2026, 1, 1), {2025: 90e6, 2026: 90e6}, key="liq_only")
    neither = deep("neither", 1e6, start=D(2025, 1, 1))
    ordered = sorted(verdicted(neither, liq_only, q), key=lambda sv: rank_key(*sv))
    assert [s.candidate.key for s, _ in ordered] == ["q", "liq_only", "neither"]


# --- discovery by token address, symbol and pool address -------------------------------------------


def test_discovery_finds_an_inverted_listing_by_token_address_and_logs_what_symbols_miss():
    rows = [
        # native USDC pool, listed with base USDC and quote WETH (inverted)
        row(1, WETH, USDC_NATIVE, "WETH", "USDC", "USDC", "WETH", 5, address="0xnative"),
        # bridged USDC.e pool, listed the usual way
        row(2, WETH, USDC_E, "WETH", "USDC", "WETH", "USDC", 5, address="0xbridged"),
        # a v2 pool and another chain must be ignored
        row(3, WETH, USDC_NATIVE, "WETH", "USDC", "WETH", "USDC", 30, exchange="uniswap-v2"),
        row(4, WETH, USDC_NATIVE, "WETH", "USDC", "WETH", "USDC", 30, chain=8453),
    ]
    found, log = discover_candidates(rows, chains=(42161,))
    by_key = {c.key: c for c in found}
    native = by_key["arbitrum:WETH/USDC:5"]
    assert native.pair_id == 1 and native.inverted and native.pool_address == "0xnative"
    bridged = by_key["arbitrum:WETH/USDC.e:5"]
    assert bridged.pair_id == 2 and not bridged.inverted
    assert len(found) == 2
    entry = next(e for e in log if e.chain == "arbitrum" and e.pair == "WETH/USDC")
    # by address: the native pool only. By symbol: the bridged pool, because "USDC" is both tokens' symbol.
    assert entry.by_address == 1 and entry.fees_bps == (5,)
    assert entry.by_symbol == 1 and entry.missed_by_symbol == 1 and entry.wrong_by_symbol == 1
    entry_e = next(e for e in log if e.chain == "arbitrum" and e.pair == "WETH/USDC.e")
    assert entry_e.by_address == 1 and entry_e.missed_by_symbol == 0 and entry_e.wrong_by_symbol == 0


def test_discovery_records_combinations_that_were_not_found():
    rows = [row(2, WETH, USDC_E, "WETH", "USDC", "WETH", "USDC", 5)]
    _, log = discover_candidates(rows, chains=(42161,))
    missing = {(e.chain, e.pair) for e in log if e.by_address == 0}
    assert ("arbitrum", "WBTC/USDC") in missing and ("arbitrum", "WETH/USDT") in missing
    assert ("arbitrum", "WETH/USDC.e") not in missing


def test_discovery_keeps_every_fee_tier_and_reads_the_asset_side_of_a_cross_pool():
    rows = [
        row(10, WBTC, WETH, "WBTC", "WETH", "WBTC", "WETH", 5),
        row(11, WBTC, WETH, "WBTC", "WETH", "WBTC", "WETH", 30),
        row(12, WBTC, WETH, "WBTC", "WETH", "WBTC", "WETH", 100),
        row(13, WETH, USDT, "WETH", "USDT", "WETH", "USDT", 1),
    ]
    found, _ = discover_candidates(rows, chains=(42161,))
    cross = [c for c in found if c.kind == "cross"]
    assert sorted(c.fee_bps for c in cross) == [5, 30, 100]
    assert all(c.group == "BTC" and c.asset == "WBTC" and c.quote == "WETH" for c in cross)
    usdt = next(c for c in found if c.quote == "USDT")
    assert usdt.group == "ETH" and usdt.kind == "dollar" and usdt.fee_bps == 1


def test_discovery_is_not_fooled_by_a_look_alike_symbol_on_another_token():
    fake = "0x" + "11" * 20
    rows = [row(7, WETH, fake, "WETH", "USDC", "WETH", "USDC", 5)]
    found, log = discover_candidates(rows, chains=(42161,))
    assert found == []
    entry = next(e for e in log if e.chain == "arbitrum" and e.pair == "WETH/USDC")
    assert entry.by_address == 0 and entry.by_symbol == 1  # the symbol lookup would have taken the wrong token


def test_address_matching_ignores_case():
    rows = [row(1, WETH.upper().replace("0X", "0x"), USDC_NATIVE, "WETH", "USDC", "WETH", "USDC", 5)]
    found, _ = discover_candidates(rows, chains=(42161,))
    assert len(found) == 1


def test_known_pool_check_reports_found_mismatch_and_missing():
    rows = [
        row(1, WETH, USDC_NATIVE, "WETH", "USDC", "WETH", "USDC", 5, address="0xAAAA"),
        row(2, WETH, USDT, "WETH", "USDT", "WETH", "USDT", 5, address="0xBBBB"),
    ]
    known = [
        (42161, "0xaaaa", "WETH", "USDC", 5),  # in the listing, tokens match (case-insensitive address)
        (42161, "0xbbbb", "WETH", "USDC", 5),  # in the listing, but it holds other tokens
        (42161, "0xcccc", "WETH", "USDC", 5),  # not in the listing
    ]
    out = check_known_pools(rows, known)
    assert [o.status for o in out] == ["found", "mismatch", "not found"]


# --- gas, cost and the reused sweep -----------------------------------------------------------------


def test_gas_share_is_gas_over_total_round_trip_cost():
    # fee 5 bps, TVL $10M, $5,000 swap: per swap fee 0.0005 + impact 0.001 + gas 0.00001; round trip at target
    # = 0.00302 of which gas is 0.00002
    share = gas_share_of_round_trip(fee_bps=5, tvl_usd=10_000_000, notional_usd=5_000, gas_usd=0.05)
    assert share == pytest.approx(0.00002 / 0.00302)
    assert gas_share_of_round_trip(5, 10_000_000, 5_000, 0.0) == 0.0
    assert gas_share_of_round_trip(5, 10_000_000, 5_000, 3.0) > gas_share_of_round_trip(5, 10_000_000, 5_000, 0.05)


def test_gas_share_is_large_when_gas_is_large_against_a_deep_pool():
    # $3 gas on a $5,000 swap is 6 bps per swap; fee 5 bps; impact at $1B TVL is 0.1 bps
    share = gas_share_of_round_trip(5, 1_000_000_000, 5_000, 3.0)
    gas, fee, impact = 0.0006, 0.0005, 2 * 5_000 / 1e9
    assert share == pytest.approx(2 * gas / (2 * (gas + fee + impact)))


def test_sweep_candidate_reuses_the_cost_model_and_matches_a_hand_calculation():
    # TVL $10M, fee 5 bps, gas $0.05, $5,000 swap, 2% stop, 3R:
    # swap cost 0.0005 + 0.001 + 0.00001 = 0.00151; target round trip 0.00302 -> c_win 0.151R;
    # stop round trip adds a 10 bps penalty on the exit -> 0.00402 -> c_loss 0.201R
    # p_be = 1.201 / (3 - 0.151 + 1.201) = 0.296543
    data = series(D(2024, 1, 1), 40, 10_000_000)
    cand = stats_for(D(2024, 1, 1), D(2024, 1, 2), {}).candidate
    rows = sweep_candidate(cand, data, gas_usd=0.05, concentration_factors=(1.0,))
    r1 = next(r for r in rows if r.year == 2024 and r.concentration == 1.0 and r.multiplier == 1.0)
    assert r1.p_break_even == pytest.approx(1.201 / 4.05, abs=1e-4)
    r0 = next(r for r in rows if r.multiplier == 0.0)
    assert r0.p_break_even == pytest.approx(0.25)
    r2 = next(r for r in rows if r.multiplier == 2.0)
    assert r2.p_break_even > r1.p_break_even
    # the first sample (Jan 1) is complete on Jan 2, so the five bars that close on Jan 1 cannot be priced
    assert r1.usable == 40 * 6 - 5


def test_sweep_candidate_skips_bars_without_a_usable_sample_and_counts_them():
    data = series(D(2024, 1, 1), 40, 10_000_000)
    # TVL stops on Jan 10: bars more than 7 days after the last sample are unusable
    keep = [i for i, t in enumerate(data.tvl_times) if t <= D(2024, 1, 10)]
    data = SeriesData(
        data.candle_times, data.candle_volumes, [data.tvl_times[i] for i in keep], [data.tvl_values[i] for i in keep]
    )
    cand = stats_for(D(2024, 1, 1), D(2024, 1, 2), {}).candidate
    rows = sweep_candidate(cand, data, gas_usd=0.05, concentration_factors=(1.0,))
    r1 = next(r for r in rows if r.multiplier == 1.0)
    assert r1.bars == 40 * 6 and r1.usable < r1.bars


def test_sweep_candidate_ignores_dust_tvl():
    start = D(2024, 1, 1)
    candles = [start + i * H4 for i in range(6 * 5)]
    data = SeriesData(
        candles,
        [1.0] * len(candles),
        [start, start + DAY, start + 2 * DAY, start + 3 * DAY],
        [0.04, 10_000_000.0, 10_000_000.0, 10_000_000.0],
    )
    cand = stats_for(start, start, {}).candidate
    rows = sweep_candidate(cand, data, gas_usd=0.05, concentration_factors=(1.0,))
    r1 = next(r for r in rows if r.multiplier == 1.0)
    # the dust day-one sample is dropped, so the $10M sample of Jan 2 (complete on Jan 3) is the first usable
    assert r1.p_break_even == pytest.approx(1.201 / 4.05, abs=1e-4)


def test_custom_criteria_object_is_respected():
    loose = SurveyCriteria(liquidity_floor_usd=1e6)
    s = stats_for(D(2022, 1, 1), D(2026, 1, 1), {y: 2e6 for y in range(2022, 2027)})
    assert evaluate(s, loose).qualifies and not evaluate(s).qualifies


# --- the batched loader's fallback ------------------------------------------------------------------


def test_fetch_with_fallback_retries_every_id_alone_when_a_batch_raises():
    calls = []

    def fetch(ids):
        calls.append(list(ids))
        if len(ids) > 1:
            raise RuntimeError("batch failed")
        return {ids[0]: f"data{ids[0]}"}

    values, errors = fetch_with_fallback(fetch, [1, 2, 3, 4, 5], batch_size=3)
    # the regression: after the first single retry succeeded the loop used to stop, dropping the rest of the batch
    assert values == {i: f"data{i}" for i in range(1, 6)} and errors == {}
    assert calls[0] == [1, 2, 3] and [1] in calls and [2] in calls and [3] in calls and [4, 5] in calls


def test_fetch_with_fallback_records_the_ids_that_still_fail_and_keeps_the_rest():
    def fetch(ids):
        if len(ids) > 1 or ids[0] == 2:
            raise ValueError("no data")
        return {ids[0]: "ok"}

    values, errors = fetch_with_fallback(fetch, [1, 2, 3])
    assert values == {1: "ok", 3: "ok"} and errors == {2: "ValueError"}


def test_fetch_with_fallback_records_a_single_id_batch_failure_without_retrying():
    calls = []

    def fetch(ids):
        calls.append(list(ids))
        raise KeyError("x")

    values, errors = fetch_with_fallback(fetch, [7], batch_size=6)
    assert values == {} and errors == {7: "KeyError"} and calls == [[7]]


def test_fetch_with_fallback_batches_without_retries_when_all_succeeds():
    calls = []

    def fetch(ids):
        calls.append(list(ids))
        return {i: i for i in ids}

    values, errors = fetch_with_fallback(fetch, list(range(10)), batch_size=4)
    assert len(values) == 10 and errors == {} and [len(c) for c in calls] == [4, 4, 2]


# --- cache that never keeps an empty answer ----------------------------------------------------------


class FakeCache:
    def __init__(self, items=None):
        self.items = dict(items or {})
        self.writes = []

    def read(self, pid):
        return self.items.get(pid)

    def write(self, pid, frame):
        self.items[pid] = frame
        self.writes.append(pid)


def test_cached_fetch_does_not_keep_an_empty_answer_and_asks_again_next_run():
    cache = FakeCache()
    answers = {"first": [[], [1, 2]], "second": [[1], [1, 2]]}
    calls = []

    def run(label):
        def fetch(ids):
            calls.append((label, list(ids)))
            return {pid: (answers[label][0] if pid == 1 else answers[label][1]) for pid in ids}

        return cached_fetch([1, 2], cache.read, cache.write, fetch)

    values, errors, empty = run("first")
    assert empty == [1] and errors == {} and cache.writes == [2]  # pool 1 came back empty: not written
    values, errors, empty = run("second")
    # run 2 asked again for pool 1 only (pool 2 came from the cache) and kept the real answer
    assert calls == [("first", [1, 2]), ("second", [1])]
    assert values[1] == [1] and values[2] == [1, 2] and empty == [] and cache.writes == [2, 1]


def test_cached_fetch_treats_a_zero_row_file_already_on_disk_as_a_miss():
    cache = FakeCache({1: []})
    calls = []

    def fetch(ids):
        calls.append(list(ids))
        return {pid: [9] for pid in ids}

    values, errors, empty = cached_fetch([1], cache.read, cache.write, fetch)
    assert calls == [[1]] and values == {1: [9]} and cache.items[1] == [9]


def test_cached_fetch_reports_errors_separately_from_empty_answers():
    cache = FakeCache()

    def fetch(ids):
        if ids == [3]:
            raise RuntimeError("down")
        return {pid: [] for pid in ids}

    values, errors, empty = cached_fetch([2, 3], cache.read, cache.write, fetch, batch_size=1)
    assert errors == {3: "RuntimeError"} and empty == [2] and cache.writes == []


# --- the sample-count rule for a calendar year ---------------------------------------------------------


def test_samples_by_year_counts_daily_samples_inside_the_window():
    stamps = [D(2022, 12, 20) + i * DAY for i in range(20)]  # Dec 20 to Jan 8
    out = samples_by_year(stamps, [30e6] * 20, D(2022, 12, 22), D(2023, 1, 9))
    assert out == {2022: 10, 2023: 8}


def test_a_year_under_30_samples_fails_even_with_a_deep_pool():
    s = stats_for(D(2022, 12, 22), D(2026, 12, 22), {y: 40e6 for y in range(2022, 2027)})
    s = CandidateStats(**{**s.__dict__, "yearly_samples": {2022: 10, 2023: 365, 2024: 366, 2025: 365, 2026: 355}})
    v = evaluate(s)
    assert not v.liquidity_ok and v.failing_years == (2022,) and not v.qualifies


def test_the_sample_rule_is_inclusive_and_skipped_when_counts_are_unknown():
    base = stats_for(D(2022, 1, 1), D(2026, 1, 1), {y: 40e6 for y in range(2022, 2027)})
    at_30 = CandidateStats(**{**base.__dict__, "yearly_samples": {y: 30 for y in range(2022, 2027)}})
    assert evaluate(at_30).qualifies
    at_29 = CandidateStats(**{**base.__dict__, "yearly_samples": {**{y: 30 for y in range(2022, 2027)}, 2024: 29}})
    assert evaluate(at_29).failing_years == (2024,)
    assert evaluate(base).qualifies  # hand-built stats with no counts: the rule does not apply


def test_build_stats_records_the_sample_counts_and_applies_the_rule():
    # a pool with deep TVL for 4 years, window starting Dec 22 2022: 2022 has only 10 samples in the window
    data = series(D(2022, 12, 21), 1500, 40_000_000)
    cand = stats_for(D(2024, 1, 1), D(2024, 1, 2), {}).candidate
    s = build_stats(cand, data)
    assert s.yearly_samples[2022] == 10 and s.yearly_samples[2023] == 365
    assert s.window_months > 36 and not evaluate(s).liquidity_ok and evaluate(s).failing_years == (2022, 2027)


def test_rank_key_orders_fee_tiers_as_numbers_not_strings():
    def pool(fee):
        s = stats_for(
            D(2022, 1, 1), D(2026, 1, 1), {y: 30e6 for y in range(2022, 2027)}, key=f"arbitrum:WETH/USDC:{fee}"
        )
        c = s.candidate
        return CandidateStats(**{**s.__dict__, "candidate": Candidate(**{**c.__dict__, "fee_bps": fee, "key": c.key})})

    ordered = sorted(verdicted(pool(30), pool(5)), key=lambda sv: rank_key(*sv))
    assert [s.candidate.fee_bps for s, _ in ordered] == [5, 30]


def test_a_single_sample_calendar_year_fails_the_sample_rule():
    base = stats_for(D(2022, 12, 31), D(2026, 12, 31), {y: 40e6 for y in range(2022, 2027)})
    one = CandidateStats(**{**base.__dict__, "yearly_samples": {2022: 1, 2023: 365, 2024: 366, 2025: 365, 2026: 364}})
    v = evaluate(one)
    assert not v.liquidity_ok and v.failing_years == (2022,)
    # and through the real counting: one sample in the first calendar year of the window
    stamps = [D(2022, 12, 31) + i * DAY for i in range(1500)]
    assert samples_by_year(stamps, [40e6] * 1500, D(2022, 12, 31), D(2022, 12, 31) + 1500 * DAY)[2022] == 1
