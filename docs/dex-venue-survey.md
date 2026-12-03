# Venue and liquidity survey for V1

Task B03a of the [supply/demand DEX backtest plan](./plans/supply-demand-dex-backtest-plan.md). [B03](./dex-cost-model.md) priced the two pools the plan names (WETH/USDC and WBTC/USDC 0.05%, Uniswap v3, Arbitrum) and found that variant V1 cannot be tested on them on recent data. This survey asks which pools in the Trading Strategy data set could carry V1 instead. It runs no strategy and reports no strategy result.

The pools that may be added if WETH alone cannot reach the plan's trade count are fixed in [dex-universe.md](./dex-universe.md) (task B03b).

Code: `strategies/supply_demand_v1/dex_venue_survey.py`. It calls the B03 cost model and sweep (`dex_cost_model.py`, `dex_cost_sweep.py`) and does not copy their logic. Tests: `tests/test_dex_venue_survey.py` (synthetic data, no network). The tables below were measured on 2026-12-03 and are not reproduced by CI, which has no API key.

## Result

- **WETH: one pool qualifies, Uniswap v3 WETH/USDC 0.05% on Arbitrum, the native-USDC pool** (pool contract `0xC6962004f452bE9203591991D15f6b388e09E8D0`). Priced window 2023-06-11 to 2026-12-03 (41.8 months, room for 5 test folds); median TVL in each calendar year of the window is $23.0M (2023), $39.4M, $77.3M and $56.5M (2026). Break-even win rate at 3R, 1x costs, concentration factor 1: 28.9% (2023), 28.0%, 27.5% and 27.6% (2026), against the plan's own assumed 27.9%.
- **WBTC (or any BTC): no pool qualifies.** No Arbitrum or Base dollar pool for BTC has a worst-year median TVL above $0.23M (the deepest BTC cross pool on Base, cbBTC/WETH 0.3%, is $3.3M in its worst year, and on Arbitrum WBTC/WETH 0.3% is $1.2M). The two Ethereum mainnet WBTC dollar pools that reach $20M in every year of a series (WBTC/USDC 0.3% under `v1` and `v2`, WBTC/USDT 0.3% under `v2` only) have a TVL series that is too short in this data set under that query (see "Ethereum mainnet").
- **The earlier finding that the data set has no native-USDC pool was wrong.** (Statements that rested on it in `docs/data-coverage.md` ("The data set only has USDC.e pools") and `docs/dex-cost-model.md` (the passages saying no native-USDC pool exists) were corrected in task B03b, which keeps their measured numbers.) The data set lists the four Arbitrum native-USDC WETH pools with the quote token as the base (base `USDC`, quote `WETH`), so a lookup for base `WETH` and quote `USDC` returns the bridged USDC.e pools instead. A lookup by token contract address finds them (next section). There is still no WBTC pool against native USDC on Arbitrum.
- The choice of where V1 is tested stays with the lane. The sections below give the evidence and the limits.

## Criteria

`SurveyCriteria` and `evaluate` in the script hold these. Selection never looks at costs. The author states that criteria 1 and 2 were chosen before the results were read; the module and its tests are one commit, so git history does not show the order. Two things were added after seeing results, and are marked: the second TVL query (`v2`, see "Ethereum mainnet") and the minimum of 30 daily samples per calendar year (added after the first review round; applied to the measured data it changes no pool's verdict or the selection, and adds one year to one pool's failing list: 2023 for Arbitrum WETH/USDC.e 0.05%, which has fewer than 30 samples that year).

| # | Criterion | Value |
|---|---|---|
| 1 | Priced history: the window in which a pool has both a 4h candle and a usable TVL sample is long enough for the plan's walk-forward design | At least 36 months: 12 training, 4 test folds of 3 months, 12 final holdout |
| 2 | Liquidity: the plan's section 6, item 4 floor | Median daily TVL of every calendar year the window touches is at least $20M, and each year's median rests on at least 30 daily samples (a thinner year fails) |

Definitions, all fixed in the same step:

- A daily TVL sample stamped day D is complete on D + 1 (the B03 rule). The window starts at the later of the first 4h candle and the first complete sample, and ends at the earlier of the last candle's close and the last sample's completion.
- TVL samples under $1,000 are treated as a pool that has not launched and are ignored (an assumption; the native pool's first sample is $0.04, the next day's is $306k).
- A calendar year with no sample, or fewer than 30 samples, in the window fails criterion 2. The sample count behind each yearly median is shown in the yearly table. A year is judged by its median, so a year can pass while some of its months are under the floor.
- Per asset, a qualifying pool with the highest worst-year median TVL is chosen (ties: longer window, then key). A cross pool (WBTC/WETH) is used only if no dollar pool qualifies. "None qualifies" is a valid answer.
- Costs are reported for every pool but do not decide the selection.

## What was surveyed and how it was looked up

Uniswap v3 on Arbitrum, Base and Ethereum mainnet. Assets: WETH, and for BTC the wrapped tokens the data set lists (WBTC on all three chains, and cbBTC on Base, which is a different token from WBTC). Quotes: native USDC, bridged USDC.e (Arbitrum only, as the B03 reference), USDT, and WETH for the BTC cross pool. Every fee tier the data set lists. That gives 70 pools.

How each lookup was done:

1. **By token contract address** (the survey's method): a pool is a candidate when its two token addresses are the pair's two tokens, in either order, whatever base and quote the listing prints. The addresses are in `TOKENS` in the script.
2. **By symbol, for comparison:** rows whose base symbol and quote symbol match, in the listing's order. Native USDC and USDC.e both print as `USDC`, and the listing sometimes puts the quote token in the base slot.
3. **By pool contract address:** 13 widely used pool contracts, looked up in the data set by their own address, with the expected token pair and fee. The source is the author's list of well-known pools, not checked against a block explorer in this task; an entry counts as found only when the data set holds that address with the expected tokens and fee.

| Chain | Pair | Pools found by token address | Fee tiers (bps) | Returned by a base/quote symbol lookup | Found by address, missed by symbol | Symbol hits that are other tokens |
|---|---|---|---|---|---|---|
| ethereum | WETH/USDC | 4 | 1, 5, 30, 100 | 4 | 0 | 0 |
| ethereum | WETH/USDT | 3 | 5, 30, 100 | 3 | 0 | 0 |
| ethereum | WBTC/USDC | 4 | 1, 5, 30, 100 | 4 | 0 | 0 |
| ethereum | WBTC/USDT | 4 | 1, 5, 30, 100 | 4 | 0 | 0 |
| ethereum | WBTC/WETH | 4 | 1, 5, 30, 100 | 1 | 4 | 1 |
| base | WETH/USDC | 5 | 1, 4, 5, 30, 100 | 5 | 0 | 0 |
| base | WETH/USDT | 3 | 1, 30, 100 | 3 | 0 | 0 |
| base | WBTC/USDC | 3 | 5, 30, 100 | 3 | 0 | 0 |
| base | WBTC/USDT | 2 | 1, 30 | 2 | 0 | 0 |
| base | WBTC/WETH | 2 | 5, 30 | 2 | 0 | 0 |
| base | cbBTC/USDC | 5 | 1, 4, 5, 30, 100 | 9 | 0 | 4 |
| base | cbBTC/USDT | 3 | 1, 4, 30 | 3 | 0 | 0 |
| base | cbBTC/WETH | 5 | 1, 4, 5, 30, 100 | 13 | 0 | 8 |
| arbitrum | WETH/USDC | 4 | 1, 5, 30, 100 | 4 | 4 | 4 |
| arbitrum | WETH/USDC.e | 4 | 1, 5, 30, 100 | 4 | 0 | 0 |
| arbitrum | WETH/USDT | 4 | 1, 5, 30, 100 | 4 | 0 | 0 |
| arbitrum | WBTC/USDC | 0 | none | 3 | 0 | 3 |
| arbitrum | WBTC/USDC.e | 3 | 5, 30, 100 | 3 | 0 | 0 |
| arbitrum | WBTC/USDT | 4 | 1, 5, 30, 100 | 4 | 0 | 0 |
| arbitrum | WBTC/WETH | 4 | 1, 5, 30, 100 | 4 | 0 | 0 |

What the symbol lookup gets wrong: all four Arbitrum native-USDC WETH pools are found by address and missed by symbol, and the symbol lookup returns the USDC.e pools in their place. The four Ethereum mainnet WBTC/WETH pools are listed with WETH as base and are also missed by symbol. On Base, the `cbBTC` symbol lookups return extra pools of other tokens with the same symbol (4 and 8), which address matching rejects.

Not found: no WBTC pool against native USDC on Arbitrum (the symbol lookup returns 3 pools, all other tokens); no Base WBTC pool other than the small ones in the survey table; no WETH/USDT pool on Base at the 0.05% tier; no WETH/USDT pool on Ethereum mainnet at the 0.01% tier.

| Chain | Pool contract | Expected | Result |
|---|---|---|---|
| arbitrum | `0xC6962004f452bE9203591991D15f6b388e09E8D0` | WETH/USDC 0.05% | found |
| arbitrum | `0xC31E54c7a869B9FcBEcc14363CF510d1c41fa443` | WETH/USDC.e 0.05% | found |
| arbitrum | `0x641C00A822e8b671738d32a431a4Fb6074E5c79d` | WETH/USDT 0.05% | found |
| arbitrum | `0x2f5e87C9312fa29aed5c179E456625D79015299c` | WBTC/WETH 0.05% | found |
| arbitrum | `0xac70bD92F89e6739B3a08Db9B6081a923912f73D` | WBTC/USDC.e 0.05% | found |
| base | `0xd0b53D9277642d899DF5C87A3966A349A798F224` | WETH/USDC 0.05% | found |
| base | `0xfBB6Eed8e7aa03B138556eeDaf5D271A5E1e43ef` | cbBTC/USDC 0.05% | found |
| base | `0x7AeA2E8A3843516afa07293a10ac8E49906dabD1` | cbBTC/WETH 0.05% | found |
| ethereum | `0x88e6A0c2dDD26FEEb64F039a2c41296FcB3f5640` | WETH/USDC 0.05% | found |
| ethereum | `0x11b815efB8f581194ae79006d24E0d814B7697F6` | WETH/USDT 0.05% | found |
| ethereum | `0x99ac8cA7087fA4A2A1FB6357269965A2014ABc35` | WBTC/USDC 0.3% | found |
| ethereum | `0x9Db9e0e53058C89e5B94e29621a205198648425B` | WBTC/USDT 0.3% | found |
| ethereum | `0xCBCdF9626bC03E24f779434178A73a0B4bad62eD` | WBTC/WETH 0.3% | found |

All 13 are in the data set with the expected tokens and fee.

## Survey table

The table is the script's output with the default TVL query (`v1`, the one the framework's liquidity loader and B03 use). "Listed as" says whether the data set prints the quote token as the base. Candle gaps are runs of missing 4h candles over the pool's whole history. TVL coverage is samples over days between the first and last sample. "Years under floor" lists the calendar years whose median TVL is under $20M.

| Pool | Listed as | 4h candles first to last (gaps) | TVL first to last (coverage) | Priced window (months, folds) | Worst-year median TVL | Years under floor | Meets history | Meets liquidity | Qualifies |
|---|---|---|---|---|---|---|---|---|---|
| WBTC/USDC.e 1% Arbitrum | as named | 2022-10-23 to 2026-11-15 (221) | 2023-08-28 to 2026-12-03 (53%) | 2025-05-10 to 2025-05-23 (0.4, 0) | $3k | 2025 | no | no | no |
| WBTC/USDC.e 0.3% Arbitrum | as named | 2021-09-09 to 2026-12-03 (784) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-12-03 (39.2, 5) | $4k | 2023, 2024, 2025, 2026 | yes | no | no |
| WBTC/USDC.e 0.05% Arbitrum | as named | 2022-10-24 to 2026-12-03 (23) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-12-03 (39.2, 5) | $104k | 2023, 2024, 2025, 2026 | yes | no | no |
| WBTC/USDT 0.01% Arbitrum | as named | 2023-09-02 to 2026-12-03 (313) | 2023-11-27 to 2026-12-03 (57%) | 2024-12-11 to 2025-08-16 (8.1, 0) | $2k | 2024, 2025 | no | no | no |
| WBTC/USDT 1% Arbitrum | as named | 2021-09-15 to 2026-12-03 (1137) | 2023-08-28 to 2026-12-03 (53%) | 2024-04-01 to 2026-12-03 (32.1, 2) | $3k | 2024, 2025, 2026 | no | no | no |
| WBTC/USDT 0.3% Arbitrum | as named | 2021-09-12 to 2026-12-03 (728) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-12-03 (39.2, 5) | $47k | 2023, 2024, 2025, 2026 | yes | no | no |
| WBTC/USDT 0.05% Arbitrum | as named | 2021-09-15 to 2026-12-03 (65) | 2023-08-28 to 2026-12-03 (53%) | 2023-12-29 to 2026-12-03 (35.2, 3) | $0 | 2023, 2024, 2025, 2026 | no | no | no |
| WBTC/WETH 0.01% Arbitrum | as named | 2023-04-01 to 2026-12-03 (384) | 2023-04-02 to 2026-12-03 (100%) | 2023-04-03 to 2026-12-03 (44.0, 6) | $3k | 2023, 2024, 2025, 2026 | yes | no | no |
| WBTC/WETH 1% Arbitrum | as named | 2021-09-02 to 2026-12-02 (1857) | 2022-03-09 to 2026-12-03 (99%) | 2022-03-10 to 2026-12-02 (56.8, 10) | $12k | 2022, 2023, 2024, 2025, 2026 | yes | no | no |
| WBTC/WETH 0.3% Arbitrum | as named | 2021-09-01 to 2026-12-03 (659) | 2022-03-09 to 2026-12-03 (99%) | 2022-03-10 to 2026-12-03 (56.8, 10) | $1.23M | 2022, 2023, 2024, 2025, 2026 | yes | no | no |
| WBTC/WETH 0.05% Arbitrum | as named | 2021-09-12 to 2026-12-03 (85) | 2022-03-09 to 2026-12-03 (99%) | 2022-03-10 to 2026-12-03 (56.8, 10) | $951k | 2022 | yes | no | no |
| WBTC/USDC 1% Base | as named | 2026-05-08 to 2026-11-21 (108) | 2026-05-20 to 2026-12-03 (99%) | 2026-05-21 to 2026-07-23 (2.1, 0) | $13k | 2026 | no | no | no |
| WBTC/USDC 0.3% Base | as named | 2025-08-27 to 2026-12-03 (95) | 2025-09-13 to 2026-12-03 (100%) | 2025-10-18 to 2026-12-03 (13.5, 0) | $8k | 2025, 2026 | no | no | no |
| WBTC/USDC 0.05% Base | as named | 2025-10-06 to 2026-12-03 (65) | 2025-10-06 to 2026-12-03 (100%) | 2025-10-07 to 2026-01-20 (3.4, 0) | $2k | 2025, 2026 | no | no | no |
| WBTC/USDT 0.01% Base | as named | 2025-10-09 to 2026-12-03 (150) | 2026-05-06 to 2026-12-03 (100%) | 2026-05-08 to 2026-08-28 (3.7, 0) | $10k | 2026 | no | no | no |
| WBTC/USDT 0.3% Base | as named | 2026-10-18 to 2026-12-03 (54) | 2026-11-29 to 2026-12-03 (100%) | none | n/a | n/a | no | no | no |
| WBTC/WETH 0.3% Base | as named | 2025-06-21 to 2026-12-03 (184) | 2025-07-29 to 2026-12-03 (100%) | 2025-07-31 to 2026-12-03 (16.1, 0) | $21k | 2025, 2026 | no | no | no |
| WBTC/WETH 0.05% Base | as named | 2025-06-21 to 2026-12-03 (14) | 2025-10-03 to 2026-12-03 (100%) | 2025-10-11 to 2026-12-03 (13.7, 0) | $3k | 2025, 2026 | no | no | no |
| cbBTC/USDC 0.01% Base | as named | 2024-09-24 to 2026-12-03 (207) | 2024-09-21 to 2026-12-03 (100%) | 2024-11-02 to 2026-09-15 (22.4, 0) | $2k | 2024, 2025, 2026 | no | no | no |
| cbBTC/USDC 1% Base | as named | 2024-09-12 to 2026-12-03 (893) | 2024-09-12 to 2026-12-03 (100%) | 2024-09-13 to 2026-12-03 (26.6, 0) | $6k | 2024, 2025, 2026 | no | no | no |
| cbBTC/USDC 0.3% Base | as named | 2024-09-13 to 2026-12-03 (91) | 2024-09-11 to 2026-12-03 (100%) | 2024-09-15 to 2026-12-03 (26.6, 0) | $79k | 2024, 2025, 2026 | no | no | no |
| cbBTC/USDC 0.04% Base | as named | 2024-10-01 to 2026-11-05 (58) | 2024-10-01 to 2026-12-03 (100%) | 2024-10-03 to 2025-04-16 (6.4, 0) | $82k | 2024, 2025 | no | no | no |
| cbBTC/USDC 0.05% Base | as named | 2024-09-14 to 2026-12-03 (1) | 2024-09-14 to 2026-12-03 (100%) | 2024-09-15 to 2026-12-03 (26.6, 0) | $222k | 2024, 2025, 2026 | no | no | no |
| cbBTC/USDT 0.01% Base | as named | 2026-02-06 to 2026-11-18 (8) | 2026-03-17 to 2026-12-03 (100%) | 2026-03-21 to 2026-03-23 (0.1, 0) | $2k | 2026 | no | no | no |
| cbBTC/USDT 0.3% Base | as named | 2024-11-15 to 2026-12-03 (207) | 2024-11-15 to 2026-12-03 (100%) | 2024-11-21 to 2026-06-01 (18.3, 0) | $1k | 2024, 2025, 2026 | no | no | no |
| cbBTC/USDT 0.04% Base | as named | 2024-11-15 to 2024-11-22 (0) | 2024-11-15 to 2026-12-03 (100%) | 2024-11-16 to 2024-11-22 (0.2, 0) | $14k | 2024 | no | no | no |
| cbBTC/WETH 0.01% Base | as named | 2024-09-17 to 2026-12-03 (377) | 2024-09-17 to 2026-12-03 (100%) | 2024-12-07 to 2026-12-03 (23.9, 0) | $1k | 2024, 2025, 2026 | no | no | no |
| cbBTC/WETH 1% Base | as named | 2024-11-07 to 2026-12-01 (828) | 2024-11-07 to 2026-12-03 (100%) | 2024-12-12 to 2026-12-01 (23.6, 0) | $3k | 2024, 2025, 2026 | no | no | no |
| cbBTC/WETH 0.3% Base | as named | 2024-09-12 to 2026-12-03 (9) | 2024-09-11 to 2026-12-03 (100%) | 2024-09-13 to 2026-12-03 (26.6, 0) | $3.33M | 2024, 2025, 2026 | no | no | no |
| cbBTC/WETH 0.04% Base | as named | 2024-12-24 to 2026-04-07 (120) | 2024-12-24 to 2026-12-03 (100%) | 2024-12-25 to 2025-01-29 (1.1, 0) | $6k | 2024, 2025 | no | no | no |
| cbBTC/WETH 0.05% Base | as named | 2024-09-13 to 2026-12-03 (1) | 2024-09-13 to 2026-12-03 (100%) | 2024-09-14 to 2026-12-03 (26.6, 0) | $984k | 2024, 2025, 2026 | no | no | no |
| WBTC/USDC 0.01% Ethereum | as named | 2022-11-20 to 2026-12-02 (195) | 2023-06-24 to 2024-12-08 (99%) | 2024-09-04 to 2024-09-06 (0.1, 0) | $2k | 2024 | no | no | no |
| WBTC/USDC 1% Ethereum | as named | 2021-06-12 to 2026-12-03 (1403) | 2023-06-24 to 2024-12-08 (99%) | 2023-06-25 to 2024-05-02 (10.3, 0) | $370k | 2023, 2024 | no | no | no |
| WBTC/USDC 0.3% Ethereum | as named | 2021-05-06 to 2026-12-03 (196) | 2023-06-24 to 2024-12-08 (99%) | 2023-06-25 to 2024-12-09 (17.5, 0) | $20.08M | none | no | yes | no |
| WBTC/USDC 0.05% Ethereum | as named | 2021-06-03 to 2026-12-03 (46) | 2021-06-03 to 2024-12-08 (100%) | 2021-06-04 to 2024-12-09 (42.2, 6) | $99k | 2021, 2022, 2023, 2024 | yes | no | no |
| WBTC/USDT 0.01% Ethereum | as named | 2024-08-28 to 2026-12-02 (532) | 2024-08-28 to 2024-12-08 (94%) | 2024-08-29 to 2024-10-29 (2.0, 0) | $2k | 2024 | no | no | no |
| WBTC/USDT 1% Ethereum | as named | 2021-06-12 to 2026-12-03 (309) | 2023-06-24 to 2024-12-08 (99%) | none | n/a | n/a | no | no | no |
| WBTC/USDT 0.3% Ethereum | as named | 2021-05-06 to 2026-12-03 (278) | 2023-06-24 to 2024-12-08 (99%) | 2023-06-25 to 2024-12-09 (17.5, 0) | $9.87M | 2023 | no | no | no |
| WBTC/USDT 0.05% Ethereum | as named | 2021-06-12 to 2026-12-03 (498) | 2021-06-09 to 2024-12-08 (100%) | 2021-06-12 to 2024-12-09 (41.9, 5) | $2k | 2021, 2022, 2023, 2024 | yes | no | no |
| WBTC/WETH 0.01% Ethereum | quote as base | 2021-11-22 to 2026-12-03 (983) | n/a to n/a (n/a) | none | n/a | n/a | no | no | no |
| WBTC/WETH 1% Ethereum | quote as base | 2021-05-06 to 2026-12-01 (1910) | n/a to n/a (n/a) | none | n/a | n/a | no | no | no |
| WBTC/WETH 0.3% Ethereum | quote as base | 2021-05-06 to 2026-12-03 (237) | n/a to n/a (n/a) | none | n/a | n/a | no | no | no |
| WBTC/WETH 0.05% Ethereum | quote as base | 2021-05-06 to 2026-12-03 (20) | n/a to n/a (n/a) | none | n/a | n/a | no | no | no |
| WETH/USDC.e 0.01% Arbitrum | as named | 2023-03-23 to 2026-12-03 (196) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-11-19 (38.7, 4) | $1k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC.e 1% Arbitrum | as named | 2021-08-31 to 2026-12-03 (2077) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-12-03 (39.2, 5) | $4k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC.e 0.3% Arbitrum | as named | 2021-07-12 to 2026-12-03 (88) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-12-03 (39.2, 5) | $271k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC.e 0.05% Arbitrum | as named | 2021-08-31 to 2026-12-03 (5) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-12-03 (39.2, 5) | $681k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 0.01% Arbitrum | quote as base | 2023-06-10 to 2026-12-03 (20) | 2023-06-11 to 2026-12-03 (100%) | 2023-06-12 to 2026-12-03 (41.7, 5) | $5k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 1% Arbitrum | quote as base | 2023-06-12 to 2026-12-03 (485) | 2023-06-13 to 2026-12-03 (100%) | 2023-07-03 to 2026-12-03 (41.0, 5) | $26k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 0.3% Arbitrum | quote as base | 2023-06-09 to 2026-12-03 (73) | 2023-06-09 to 2026-12-03 (100%) | 2023-06-11 to 2026-12-03 (41.8, 5) | $543k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 0.05% Arbitrum | quote as base | 2023-06-09 to 2026-12-03 (3) | 2023-06-09 to 2026-12-03 (100%) | 2023-06-11 to 2026-12-03 (41.8, 5) | $23.03M | none | yes | yes | yes |
| WETH/USDT 0.01% Arbitrum | as named | 2023-03-08 to 2026-12-03 (142) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-12-03 (39.2, 5) | $3k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDT 1% Arbitrum | as named | 2021-09-19 to 2026-12-03 (1971) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-12-03 (39.2, 5) | $9k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDT 0.3% Arbitrum | as named | 2021-09-01 to 2026-12-03 (116) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-12-03 (39.2, 5) | $352k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDT 0.05% Arbitrum | as named | 2021-09-07 to 2026-12-03 (4) | 2023-08-28 to 2026-12-03 (53%) | 2023-08-29 to 2026-12-03 (39.2, 5) | $4.94M | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 0.01% Base | as named | 2023-09-16 to 2026-12-03 (110) | 2023-09-16 to 2026-12-03 (100%) | 2023-09-17 to 2026-12-03 (38.5, 4) | $0 | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 1% Base | as named | 2023-11-13 to 2026-12-03 (755) | 2023-11-12 to 2026-12-03 (100%) | 2024-04-09 to 2026-12-03 (31.8, 2) | $15k | 2024, 2025, 2026 | no | no | no |
| WETH/USDC 0.3% Base | as named | 2023-11-22 to 2026-12-03 (18) | 2023-11-18 to 2026-12-03 (100%) | 2023-12-05 to 2026-12-03 (35.9, 3) | $5k | 2023, 2024, 2025 | no | no | no |
| WETH/USDC 0.04% Base | as named | 2024-09-16 to 2026-12-03 (58) | 2024-09-16 to 2026-12-03 (100%) | 2024-09-18 to 2026-10-22 (25.1, 0) | $2k | 2024, 2025, 2026 | no | no | no |
| WETH/USDC 0.05% Base | as named | 2023-09-06 to 2026-12-03 (2) | 2023-09-06 to 2026-12-03 (100%) | 2023-09-07 to 2026-12-03 (38.9, 4) | $86k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDT 0.01% Base | as named | 2025-08-09 to 2026-12-01 (89) | 2025-08-09 to 2026-12-03 (100%) | 2025-08-10 to 2025-09-22 (1.4, 0) | $1k | 2025 | no | no | no |
| WETH/USDT 1% Base | as named | 2025-02-08 to 2026-11-06 (237) | 2025-01-02 to 2026-12-03 (100%) | none | n/a | n/a | no | no | no |
| WETH/USDT 0.3% Base | as named | 2024-08-30 to 2026-12-03 (65) | 2024-08-30 to 2026-12-03 (100%) | 2025-02-04 to 2026-12-03 (21.9, 0) | $12k | 2025, 2026 | no | no | no |
| WETH/USDC 0.01% Ethereum | as named | 2021-11-14 to 2026-12-03 (634) | 2023-06-22 to 2024-12-08 (99%) | 2023-06-23 to 2024-12-09 (17.6, 0) | $28k | 2023, 2024 | no | no | no |
| WETH/USDC 1% Ethereum | as named | 2021-05-06 to 2026-12-03 (1920) | 2023-06-22 to 2024-12-08 (99%) | 2023-06-23 to 2024-12-09 (17.6, 0) | $2.35M | 2023, 2024 | no | no | no |
| WETH/USDC 0.3% Ethereum | as named | 2021-05-06 to 2026-12-03 (29) | 2023-06-22 to 2024-12-08 (99%) | 2023-06-23 to 2024-12-09 (17.6, 0) | $71.31M | none | no | yes | no |
| WETH/USDC 0.05% Ethereum | as named | 2021-05-06 to 2026-12-03 (1) | 2023-06-22 to 2024-12-08 (99%) | 2023-06-23 to 2024-12-09 (17.6, 0) | $156.01M | none | no | yes | no |
| WETH/USDT 1% Ethereum | as named | 2021-05-06 to 2026-12-03 (2049) | 2023-06-23 to 2024-12-08 (99%) | 2023-06-24 to 2024-12-09 (17.5, 0) | $358k | 2023, 2024 | no | no | no |
| WETH/USDT 0.3% Ethereum | as named | 2021-05-06 to 2026-12-03 (26) | 2023-06-23 to 2024-12-08 (99%) | 2023-06-24 to 2024-12-09 (17.5, 0) | $54.49M | none | no | yes | no |
| WETH/USDT 0.05% Ethereum | as named | 2021-05-06 to 2026-12-03 (1) | 2021-05-05 to 2024-12-08 (100%) | 2021-05-06 to 2024-12-09 (43.1, 6) | $17.43M | 2021, 2022 | yes | no | no |

**Only one pool meets both criteria** (WETH/USDC 0.05% Arbitrum, native USDC). Of the 70 pools, 23 meet the history criterion alone (18 on Arbitrum, 3 on Ethereum mainnet, 2 on Base): they have a long enough series but were never deep enough. Four Ethereum mainnet pools meet the liquidity criterion alone because the data set's TVL for them stops on 2024-12-08 (below).

### Does the 2023-08-28 TVL start hold for every pool?

No. It is the start for 14 of the 70 pools, all of them on Arbitrum (the USDC.e and USDT pools). Of the other 56, 52 start on 39 other dates, from 2021-05-05 to 2026-11-29, and 4 have no series; the native Arbitrum pools start on 2023-06-09 to 2023-06-13, most Ethereum mainnet pools on 2023-06-22 to 2023-06-24, the Base pools between 2023-09 and 2026-11. The four with no series are the Ethereum mainnet WBTC/WETH pools, under either query. The priced window each pool leaves is in the "Priced window" column above: 41.8 months for the native pool, 39.2 months for the USDC.e and USDT pools that start on 2023-08-28.

Coverage inside a series also differs. The Arbitrum USDC.e and USDT pools have a TVL sample on only 53% of the days between their first and last sample (B03 saw this as bars with no usable sample), the native-USDC pools 100%.

## Ethereum mainnet: the TVL series stops in 2024

With `v1`, every Ethereum mainnet USD pool has TVL from mid-2023 to 2024-12-08 and nothing after, though its 4h candles run to 2026-12-03. That caps the priced window at about 17.5 months, so every mainnet dollar pool fails criterion 1, whatever its depth (WETH/USDC 0.05%: median TVL $200.0M in 2023 and $156.0M in 2024).

The data set has a second TVL query (`tvl_v2`, `--tvl-query v2`). It was tried after the `v1` mainnet series was seen to stop in 2024, so it is reported as a second run, not as a change to the criteria. On the 51 Arbitrum and Base pools it returns the same series as `v1` (the survey's tables are identical for them). For mainnet it returns different series:

| Pool | Listed as | 4h candles first to last (gaps) | TVL first to last (coverage) | Priced window (months, folds) | Worst-year median TVL | Years under floor | Meets history | Meets liquidity | Qualifies |
|---|---|---|---|---|---|---|---|---|---|
| WBTC/USDC 0.01% Ethereum | as named | 2022-11-20 to 2026-12-02 (195) | 2022-03-09 to 2026-12-01 (52%) | 2025-08-30 to 2026-04-22 (7.7, 0) | $5k | 2025, 2026 | no | no | no |
| WBTC/USDC 1% Ethereum | as named | 2021-06-12 to 2026-12-03 (1403) | 2024-11-04 to 2026-12-01 (96%) | 2025-02-02 to 2026-12-02 (21.9, 0) | $5k | 2025, 2026 | no | no | no |
| WBTC/USDC 0.3% Ethereum | as named | 2021-05-06 to 2026-12-03 (196) | 2024-11-04 to 2026-12-01 (96%) | 2024-11-05 to 2026-12-02 (24.9, 0) | $21.76M | 2024 | no | no | no |
| WBTC/USDC 0.05% Ethereum | as named | 2021-06-03 to 2026-12-03 (46) | 2024-11-04 to 2026-12-01 (96%) | 2024-11-05 to 2026-12-02 (24.9, 0) | $395k | 2024, 2025, 2026 | no | no | no |
| WBTC/USDT 0.01% Ethereum | as named | 2024-08-28 to 2026-12-02 (532) | 2022-03-09 to 2026-12-01 (94%) | 2024-12-12 to 2026-02-03 (13.7, 0) | $1k | 2024, 2025, 2026 | no | no | no |
| WBTC/USDT 1% Ethereum | as named | 2021-06-12 to 2026-12-03 (309) | 2024-11-04 to 2026-12-01 (30%) | 2025-03-14 to 2026-12-02 (20.6, 0) | $40k | 2025, 2026 | no | no | no |
| WBTC/USDT 0.3% Ethereum | as named | 2021-05-06 to 2026-12-03 (278) | 2024-11-04 to 2026-12-01 (96%) | 2024-11-05 to 2026-12-02 (24.9, 0) | $27.09M | 2024 | no | no | no |
| WBTC/USDT 0.05% Ethereum | as named | 2021-06-12 to 2026-12-03 (498) | 2024-11-04 to 2026-12-01 (96%) | 2024-11-05 to 2026-12-02 (24.9, 0) | $2.34M | 2024, 2025, 2026 | no | no | no |
| WETH/USDC 0.01% Ethereum | as named | 2021-11-14 to 2026-12-03 (634) | 2022-03-10 to 2026-12-01 (45%) | 2022-03-11 to 2026-12-02 (56.7, 10) | $0 | 2022, 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 1% Ethereum | as named | 2021-05-06 to 2026-12-03 (1920) | 2022-03-10 to 2026-12-01 (45%) | 2022-03-11 to 2026-12-02 (56.7, 10) | $0 | 2022, 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 0.3% Ethereum | as named | 2021-05-06 to 2026-12-03 (29) | 2022-03-10 to 2026-12-01 (45%) | 2022-03-11 to 2026-12-02 (56.7, 10) | $0 | 2023, 2026 | yes | no | no |
| WETH/USDC 0.05% Ethereum | as named | 2021-05-06 to 2026-12-03 (1) | 2022-03-10 to 2026-12-01 (45%) | 2022-03-11 to 2026-12-02 (56.7, 10) | $0 | 2023 | yes | no | no |
| WETH/USDT 1% Ethereum | as named | 2021-05-06 to 2026-12-03 (2049) | 2023-09-19 to 2026-12-01 (62%) | 2023-09-20 to 2026-12-02 (38.4, 4) | $0 | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDT 0.3% Ethereum | as named | 2021-05-06 to 2026-12-03 (26) | 2023-09-19 to 2026-12-01 (62%) | 2023-09-20 to 2026-12-02 (38.4, 4) | $0 | 2023 | yes | no | no |
| WETH/USDT 0.05% Ethereum | as named | 2021-05-06 to 2026-12-03 (1) | 2024-11-04 to 2026-12-01 (96%) | 2024-11-05 to 2026-12-02 (24.9, 0) | $8.29M | 2024, 2025, 2026 | no | no | no |

Under `v2` the selection is unchanged: WETH still has one qualifying pool (the Arbitrum native pool) and BTC has none. Mainnet WETH/USDC 0.05% has a window of 56.7 months but a TVL sample on only 45% of days, none at all in 2023, and fails criterion 2 for that reason, not for lack of depth. Mainnet WBTC/USDC 0.3% and WBTC/USDT 0.3% hold at least $20M in every year of their `v2` window ($21.8M and $27.1M), but the window starts on 2024-11-05 and is 24.9 months, which leaves no room for a test fold.

A lead that this survey does not rely on: joining `v1` (to 2024-12-08) and `v2` (from 2024-11-04) would give mainnet WBTC/USDC 0.3% a TVL series from 2023-06-24 to 2026-12-01 with yearly medians of $32.6M, $21.0M, $75.2M and $21.8M, about 41 months. The two queries disagree where they overlap, though: on the one day both have a value, `v1` is 63% of `v2` for that pool (and 98% for WETH/USDC 0.05%, 95% for WBTC/USDT 0.3%). Joining them would mix two different estimates, so the survey applies the criteria to each query alone. Settling which query is right needs a source outside this data set.

## Median TVL and volume by year (the best candidates)

The three best pools per asset by the selection's ranking, plus the B03 pool (WETH/USDC.e 0.05%) for reference. Years are calendar years inside the priced window, so 2023 is partial. The 2025 and 2026 rows include the plan's final 12-month holdout (2025-12-03 to 2026-12-03); these are liquidity statistics only, not strategy results. Volume is the median over days of the day's summed 4h candle volume.

| Pool | Year | Median TVL | Daily TVL samples | Median daily volume |
|---|---|---|---|---|
| WETH/USDC 0.05% Arbitrum | 2023 | $23.03M | 204 | $22.22M |
| WETH/USDC 0.05% Arbitrum | 2024 | $39.43M | 366 | $102.70M |
| WETH/USDC 0.05% Arbitrum | 2025 | $77.29M | 365 | $184.45M |
| WETH/USDC 0.05% Arbitrum | 2026 | $56.48M | 337 | $54.43M |
| WETH/USDC 0.05% Ethereum | 2023 | $199.98M | 192 | $187.86M |
| WETH/USDC 0.05% Ethereum | 2024 | $156.01M | 337 | $207.13M |
| WETH/USDC.e 0.05% Arbitrum | 2023 | $35.89M | 5 | $53.13M |
| WETH/USDC.e 0.05% Arbitrum | 2024 | $12.76M | 10 | $24.64M |
| WETH/USDC.e 0.05% Arbitrum | 2025 | $2.42M | 279 | $3.45M |
| WETH/USDC.e 0.05% Arbitrum | 2026 | $681k | 337 | $453k |
| WBTC/USDC 0.3% Ethereum | 2023 | $32.59M | 190 | $2.62M |
| WBTC/USDC 0.3% Ethereum | 2024 | $20.08M | 337 | $2.75M |
| WBTC/USDC.e 0.05% Arbitrum | 2023 | $827k | 5 | $773k |
| WBTC/USDC.e 0.05% Arbitrum | 2024 | $390k | 10 | $862k |
| WBTC/USDC.e 0.05% Arbitrum | 2025 | $116k | 279 | $88k |
| WBTC/USDC.e 0.05% Arbitrum | 2026 | $104k | 337 | $42k |
| WBTC/USDC 0.05% Ethereum | 2021 | $99k | 98 | $109k |
| WBTC/USDC 0.05% Ethereum | 2022 | $547k | 142 | $355k |
| WBTC/USDC 0.05% Ethereum | 2023 | $1.80M | 365 | $2.17M |
| WBTC/USDC 0.05% Ethereum | 2024 | $1.91M | 337 | $3.48M |

## Cost sweep (the B03 sweep, same reference trade)

Break-even win rate at 3R (gross 25.0%, and 25.0% at 0x costs in every row), reference trade $5,000 swap each way ($10,000 equity, 1% risk, 2% stop), 7-day TVL staleness, stop penalty 10 bps. "1x f1" is the 1x cost multiplier at concentration factor 1 (the no-concentration-credit baseline), "2x f10" the 2x multiplier at factor 10; 10 and 50 are sensitivity points, not estimates. Usable bars are 4h bars with a TVL sample no older than 7 days; the rest are skipped and counted. The 2025 and 2026 rows include the final holdout window. The WETH/USDC.e 0.05% rows reproduce B03's table (2026: 65.2% at 1x, factor 1).

WETH/USDC 0.05% Arbitrum, gas $0.05 per swap

| Pool | Year | Usable bars | Median TVL | Gas share at 1x | 1x f1 | 2x f1 | 1x f10 | 2x f10 | 1x f50 | 2x f50 |
|---|---|---|---|---|---|---|---|---|---|---|
| WETH/USDC 0.05% Arbitrum | 2023 | 1224 of 1235 | $23.00M | 1.1% | 28.9% | 32.7% | 27.4% | 29.7% | 27.2% | 29.4% |
| WETH/USDC 0.05% Arbitrum | 2024 | 2196 of 2196 | $39.33M | 1.3% | 28.0% | 30.9% | 27.3% | 29.5% | 27.2% | 29.3% |
| WETH/USDC 0.05% Arbitrum | 2025 | 2177 of 2177 | $77.25M | 1.6% | 27.5% | 30.0% | 27.2% | 29.4% | 27.2% | 29.3% |
| WETH/USDC 0.05% Arbitrum | 2026 | 1951 of 1951 | $56.16M | 1.5% | 27.6% | 30.2% | 27.2% | 29.4% | 27.2% | 29.3% |

WETH/USDC 0.05% Ethereum, gas $3 per swap

| Pool | Year | Usable bars | Median TVL | Gas share at 1x | 1x f1 | 2x f1 | 1x f10 | 2x f10 | 1x f50 | 2x f50 |
|---|---|---|---|---|---|---|---|---|---|---|
| WETH/USDC 0.05% Ethereum | 2023 | 1152 of 2190 | $200.11M | 52.2% | 28.8% | 32.4% | 28.7% | 32.2% | 28.6% | 32.2% |
| WETH/USDC 0.05% Ethereum | 2024 | 2090 of 2196 | $156.01M | 51.5% | 28.8% | 32.5% | 28.7% | 32.2% | 28.6% | 32.2% |

WETH/USDC.e 0.05% Arbitrum, gas $0.05 per swap

| Pool | Year | Usable bars | Median TVL | Gas share at 1x | 1x f1 | 2x f1 | 1x f10 | 2x f10 | 1x f50 | 2x f50 |
|---|---|---|---|---|---|---|---|---|---|---|
| WETH/USDC.e 0.05% Arbitrum | 2023 | 159 of 2190 | $28.51M | 1.2% | 28.2% | 31.3% | 27.3% | 29.5% | 27.2% | 29.4% |
| WETH/USDC.e 0.05% Arbitrum | 2024 | 344 of 2196 | $12.94M | 0.8% | 30.5% | 35.8% | 27.5% | 30.0% | 27.3% | 29.4% |
| WETH/USDC.e 0.05% Arbitrum | 2025 | 1748 of 2177 | $2.48M | 0.2% | 40.8% | 56.3% | 28.6% | 32.0% | 27.5% | 29.9% |
| WETH/USDC.e 0.05% Arbitrum | 2026 | 1951 of 1951 | $682k | 0.1% | 65.2% | 104.5% | 31.0% | 36.8% | 27.9% | 30.8% |

WBTC/USDC 0.3% Ethereum, gas $3 per swap

| Pool | Year | Usable bars | Median TVL | Gas share at 1x | 1x f1 | 2x f1 | 1x f10 | 2x f10 | 1x f50 | 2x f50 |
|---|---|---|---|---|---|---|---|---|---|---|
| WBTC/USDC 0.3% Ethereum | 2023 | 1062 of 2077 | $32.44M | 15.4% | 35.7% | 46.0% | 34.9% | 44.6% | 34.8% | 44.4% |
| WBTC/USDC 0.3% Ethereum | 2024 | 2049 of 2154 | $20.48M | 14.7% | 35.9% | 46.6% | 34.9% | 44.6% | 34.8% | 44.4% |

WBTC/USDC.e 0.05% Arbitrum, gas $0.05 per swap

| Pool | Year | Usable bars | Median TVL | Gas share at 1x | 1x f1 | 2x f1 | 1x f10 | 2x f10 | 1x f50 | 2x f50 |
|---|---|---|---|---|---|---|---|---|---|---|
| WBTC/USDC.e 0.05% Arbitrum | 2023 | 159 of 2190 | $827k | 0.1% | 71.3% | 116.4% | 31.6% | 38.0% | 28.1% | 31.1% |
| WBTC/USDC.e 0.05% Arbitrum | 2024 | 344 of 2196 | $413k | 0.0% | 110.3% | 193.4% | 35.5% | 45.7% | 28.8% | 32.6% |
| WBTC/USDC.e 0.05% Arbitrum | 2025 | 1748 of 2177 | $118k | 0.0% | 232.6% | 435.1% | 47.7% | 69.9% | 31.3% | 37.4% |
| WBTC/USDC.e 0.05% Arbitrum | 2026 | 1950 of 1950 | $104k | 0.0% | 271.9% | 512.8% | 51.7% | 77.7% | 32.1% | 39.0% |

WBTC/USDC 0.05% Ethereum, gas $3 per swap

| Pool | Year | Usable bars | Median TVL | Gas share at 1x | 1x f1 | 2x f1 | 1x f10 | 2x f10 | 1x f50 | 2x f50 |
|---|---|---|---|---|---|---|---|---|---|---|
| WBTC/USDC 0.05% Ethereum | 2021 | 557 of 562 | $101k | 0.6% | 507.4% | 978.0% | 76.5% | 126.8% | 38.2% | 51.1% |
| WBTC/USDC 0.05% Ethereum | 2022 | 789 of 797 | $488k | 2.8% | 124.2% | 221.1% | 38.2% | 51.1% | 30.6% | 36.0% |
| WBTC/USDC 0.05% Ethereum | 2023 | 2190 of 2190 | $1.80M | 9.0% | 43.0% | 60.7% | 30.1% | 35.0% | 28.9% | 32.8% |
| WBTC/USDC 0.05% Ethereum | 2024 | 2090 of 2196 | $1.66M | 8.4% | 48.3% | 71.1% | 30.6% | 36.1% | 29.0% | 33.0% |

## Gas

Gas per swap is a parameter of the B03 model. The survey uses one stated value per chain. **All three are assumptions.**

| Chain | Gas per swap | Source |
|---|---|---|
| Arbitrum | $0.05 | The plan's section 3 figure, the value B03 used; not verified |
| Base | $0.05 | Assumed equal to the Arbitrum figure; no source |
| Ethereum mainnet | $3.00 | No source: about 150,000 gas per v3 swap at about 12 gwei with ETH near $1,650, all three assumed |

Share of a target-exit round trip's cost that is gas (B03 model, reference trade, the latest year's median TVL), and the break-even at 1x costs, factor 1, with gas at a low, the assumed and a high value:

| Pool | Gas per swap | Break-even at 1x, factor 1 | Gas share of round-trip cost |
|---|---|---|---|
| WBTC/USDC 0.3% Ethereum (2024) | $1 | 34.9% | 5.4% |
| WBTC/USDC 0.3% Ethereum (2024) | $3 | 35.9% | 14.7% |
| WBTC/USDC 0.3% Ethereum (2024) | $10 | 39.4% | 36.4% |
| WBTC/USDC.e 0.05% Arbitrum (2026) | $0.02 | 271.9% | 0.0% |
| WBTC/USDC.e 0.05% Arbitrum (2026) | $0.05 | 271.9% | 0.0% |
| WBTC/USDC.e 0.05% Arbitrum (2026) | $0.2 | 272.0% | 0.0% |
| WBTC/USDC 0.05% Ethereum (2024) | $1 | 47.4% | 3.0% |
| WBTC/USDC 0.05% Ethereum (2024) | $3 | 48.3% | 8.4% |
| WBTC/USDC 0.05% Ethereum (2024) | $10 | 51.8% | 23.5% |
| WETH/USDC 0.05% Arbitrum (2026) | $0.02 | 27.6% | 0.6% |
| WETH/USDC 0.05% Arbitrum (2026) | $0.05 | 27.6% | 1.5% |
| WETH/USDC 0.05% Arbitrum (2026) | $0.2 | 27.7% | 5.6% |
| WETH/USDC 0.05% Ethereum (2024) | $1 | 27.8% | 26.2% |
| WETH/USDC 0.05% Ethereum (2024) | $3 | 28.8% | 51.5% |
| WETH/USDC 0.05% Ethereum (2024) | $10 | 32.3% | 78.0% |
| WETH/USDC.e 0.05% Arbitrum (2026) | $0.02 | 65.2% | 0.0% |
| WETH/USDC.e 0.05% Arbitrum (2026) | $0.05 | 65.2% | 0.1% |
| WETH/USDC.e 0.05% Arbitrum (2026) | $0.2 | 65.3% | 0.3% |

On Arbitrum gas is 1.1% to 1.6% of cost for the native pool at $0.05 and 0.6% to 5.6% across the $0.02 to $0.20 range, and the break-even moves by 0.1 percentage points, so the answer does not depend on it. On Ethereum mainnet it is the largest single cost: at $3 per swap gas is 51.5% of the round trip for WETH/USDC 0.05% and the break-even rises from 27.8% (at $1) to 32.3% (at $10) in 2024. The high Ethereum value is a range, not a forecast.

## Recommendation

- **WETH:** WETH/USDC 0.05% on Arbitrum, the native-USDC pool. It is the only pool of 70 that meets both criteria under the default TVL query, and it is the only one that does under `v2` too. At the 1x baseline its break-even win rate is 27.5% to 28.9% in every year, so the costs on this pool are close to what the plan assumed. Conditions on the choice:
  - Its median TVL in 2023 is $23.0M and the pool had launched in June 2023 and its TVL was still finding its level: the monthly medians were $19.4M in 2023-12, $19.6M in 2024-01, $17.0M in 2024-02 and $21.4M in 2024-03, so some months are under the floor even though the years pass. (These monthly medians were computed ad hoc from the same series and are not in the script's output.)
  - The data set lists it with the quote token as the base. Its 4h candles price USDC (close near 1.0), with the WETH/USD rate in the `exchange_rate` column. Anyone who builds execution on these candles must invert them or take prices from the Binance series the plan builds zones on; the cost model needs only the TVL.
  - The pool's first TVL sample (2023-06-09) is $0.04 and the second $306k; the survey ignores samples under $1,000.
- **WBTC / BTC: none qualifies.** If the lane keeps BTC in V1, the options the data allows are: run V1 on WETH only; or test BTC on Ethereum mainnet WBTC/USDC 0.3% only after the question of which TVL query to trust is settled, and with gas at $3 per swap taking about 15% of cost there (break-even 35.9% at 1x in 2024). Stopping the DEX track is the lane's call and is not something this survey shows.

## Limits

- **TVL is not in-range liquidity.** Uniswap v3 liquidity is concentrated. The data gives total value locked per day, and no tick data. A $23M pool may hold far less liquidity near the price, or more. The concentration factors 10 and 50 only show how far the answer moves. A keyless public source for the pool's in-range liquidity (an RPC read of the pool's current liquidity and ticks) would settle this; it is a follow-up and was not built here.
- **The result depends on the floor.** The native pool's worst year (2023) is $23.0M, so it passes at $20M and would fail at $30M on that year alone; it passes at a $15M floor too. No other pool is within reach of $20M under the default query.
- **Volume is pool volume, not capacity.** The yearly volume column is the median of daily sums of 4h candle volume; it says nothing about volume at an executable price.
- **The floor is a plan value, not derived from order size.** With the model's price impact, a $5,000 swap in a $20M pool costs about 5 bps per swap (2 x 5,000 / 20,000,000), against a stop of 200 bps.
- **The break-even figures are a lower bound on cost, not a forecast.** The price-impact term uses total TVL, with no in-range liquidity (B03's model), and the sweep prices each pool alone.
- **Venue choice used holdout-period TVL, and one pool was picked out of 70.** The criteria read the whole window, including the final 12 months, so the chosen pool's holdout-period liquidity is by construction not independent evidence. Any later V1 result should say so.
- **Two median TVLs per pool-year.** The survey table's yearly median is over daily TVL samples in the window; the sweep's median is over the 4h bars that had a usable sample, so they differ slightly (2023: $23.03M and $23.00M).
- **The gas figures have no date or percentile.** They are round assumptions; whoever reruns the survey refreshes them by editing `GAS_USD_BY_CHAIN`. Nothing in the data set supplies them.
- **No routing.** Each pool is priced alone. Aggregators split orders across fee tiers and venues, so a real swap can cost less than the single-pool figure.
- **No MEV, no latency** between the 4h close and the swap, and no cost for the exit being sized at the entry notional (B03's simplifications).
- **The `v1` and `v2` TVL queries disagree** on the mainnet pools; the survey reports both and combines neither.
- The data set is raw and not cleaned. The staleness rule, the $1,000 dust threshold, the reference trade, gas and the 36-month and $20M criteria are assumptions or plan values, not measurements.
- The liquidity and cost statistics here include the plan's final holdout year (2025-12-03 to 2026-12-03). They carry no strategy information.
- The pool list is the data set's. A pool it does not list, or lists under another token, was not seen.

## Run it

Needs the framework environment ([environment.md](./environment.md)) and a Trading Strategy API key in the environment. From the repository root:

```shell
TRADING_STRATEGY_API_KEY=<your key> BASE_BINANCE_API_URL=https://data-api.binance.vision \
.venv/bin/python -m strategies.supply_demand_v1.dex_venue_survey --raw-dir <folder> --detail all
```

`--raw-dir` keeps each pool's raw series so a second run does not download again, and a run that stopped part-way resumes from the files already there. A fetch that returns no rows is not cached and is asked again next run, and is listed in the output as "returned no rows" (a pool with no TVL series shows up this way). A fetch that raises is listed as a fetch error with its kind (candles or tvl), the survey then says its selection is not valid, and the script exits with a non-zero status. **To refresh the data, point `--raw-dir` at a new folder or delete the old one**: files are never re-checked, so a second run into the same folder returns the first run's data. Pick a folder outside the repository: the files are provider market data, are read back without any check, and should be treated as trusted-local. The first full run on 2026-12-03 took a few minutes. A re-run will print different numbers, because the data set keeps growing; the tables in this doc are a dated snapshot, not a fixture. `--cache-path` (or the `TS_CACHE_PATH` environment variable) sets the client's own cache folder, which should also be outside the repository. The code needs Python 3.11 or later (`dt.UTC`); the repository's environment uses 3.14. `--tvl-query v2` runs the second TVL query, `--chains` limits it, `--detail top` prints the sweep for the three best pools per asset only. The key is read from the environment and never printed or written. The survey loads only the candidate pairs, six at a time, one chain at a time.
