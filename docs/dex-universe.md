# Tradable DEX universe for V1

Task B03b of the [supply/demand DEX backtest plan](./plans/supply-demand-dex-backtest-plan.md). The [venue survey](./dex-venue-survey.md) (task B03a) found one pool that can carry variant V1: WETH/USDC 0.05% on Arbitrum, native USDC. The plan's go/no-go gate (section 6, item 4) needs at least 100 out-of-sample trades and says that if the planned pairs cannot reach it, other 0.05% pairs with at least $20M in liquidity are added and the gate is never lowered. Pairs added after a strategy result exists could be picked because they look good. So the list of pairs that may be added is fixed here, from liquidity alone, before any strategy result exists. This task runs no strategy and reports no strategy result.

Code: `strategies/supply_demand_v1/dex_universe.py`. Data file: `strategies/supply_demand_v1/dex_universe.json`. Tests: `tests/test_dex_universe.py` (selection logic on synthetic data, written first, and a check that every entry in the committed file meets the criteria it records). The tables below were measured on 2026-12-03 from the Trading Strategy data set and are not reproduced by CI, which has no API key.

## Result

- **The universe is one pool: Uniswap v3 WETH/USDC 0.05% on Arbitrum, native USDC** (pool contract `0xC6962004f452bE9203591991D15f6b388e09E8D0`), the pool V1 already uses. Its priced window is 2023-06-11 to 2026-12-03 (41.8 months); its median TVL is $23.0M (2023), $39.4M, $77.3M and $56.5M (2026), on 204, 366, 365 and 337 daily samples. **No other pair qualifies, so there is no pair to add.** An empty list of additions is the answer the data gives.
- 710 pools were checked: every Uniswap v3 pool in the data set on Arbitrum (86), Base (256) and Ethereum mainnet (368) with a fee of 0.05% or less and native USDC or USDT on one side. Two meet both criteria under the default TVL query. One of them is the WETH pool. The other, FRAX/USDC 0.05% on Ethereum mainnet ($85.3M in its worst year), is a dollar stablecoin pool and is left out by rule 1 below. Under the second TVL query (`v2`) one pool qualifies, the same WETH pool.
- **Binance spot has the matching pair for the one pool:** ETHUSDT, status TRADING, first daily candle 2017-08-17 (WETH is priced against ETH). It was read from one request to the exchange-info and one to the klines endpoint; no candles were downloaded.
- **Added pairs would not add independent trades anyway.** V1's signals come from Binance ETHUSDT. A second pool for the same asset would repeat the same signals, so only a different underlying asset could add trades. No other asset has a pool that meets the criteria, in either TVL query. The gate therefore rests on WETH alone, and if WETH does not reach 100 out-of-sample trades the gate is not reached.
- **The mainnet TVL series ending in 2024 decides nothing here, but it is where the result is least certain.** See "What the Ethereum mainnet TVL series does".

## The rule, fixed before the numbers were read

Selection uses `SurveyCriteria` and `evaluate` from the venue survey, unchanged:

| # | Criterion | Value |
|---|---|---|
| 1 | Priced history | At least 36 months with both a 4h candle and a usable TVL sample (12 training, 4 test folds of 3 months, 12 final holdout) |
| 2 | Liquidity | Median daily TVL of at least $20M in every calendar year the window touches, each year's median on at least 30 daily samples |

The pool set is every Uniswap v3 pool of the three chains with a fee of 0.05% or less (0.01%, 0.04% and 0.05% tiers exist in the data set) and the native USDC token or USDT on one side, found by token contract address, because the data set sometimes lists the quote token as the base. Bridged USDC.e is not a dollar side in this task; a pool of USDC.e against USDT is left out by rule 1. Every pool is evaluated against the criteria, whether or not a rule excludes it. Two rules then remove pools from the universe:

1. **Both sides are dollar stablecoins.** Decided by token address when both tokens are USDC, USDC.e or USDT, and by the pool's own prices otherwise: the token counts as a dollar stablecoin when the 2nd to 98th percentile of its dollar price in the pool's 4h candles stays within 5% of one dollar (at least 30 prices needed; fewer means unknown, and unknown stays in). The dollar price is the candle `close` times the candle `exchange_rate`, which gives the other token's price whichever way the pool is listed. Stablecoins pegged to another currency (for example XSGD) are not dollar stablecoins and stay in as an asset.
2. **A staked or wrapped form of ETH or BTC**, other than WETH and WBTC themselves, which the survey already covers. Found by token symbol from a fixed list in the code (`ETH_FORMS`, `BTC_FORMS`). A wrapper whose symbol is not on the list stays in and is judged by the criteria like any asset.

The universe is the pools that qualify under the default TVL query (`v1`, the one the framework's liquidity loader and the cost model use) and are not left out by a rule. A pool that qualifies only under `v2` is listed apart in the data file (`v2_only`) and is not in the universe: the venue survey found the two queries disagree on mainnet, and the criteria are applied to each alone, never combined. No pool qualifies only under `v2`, so the list is empty.

What the rules removed (the pools they removed meet the criteria in only one case, below):

- both tokens are dollar stablecoins: 9 pools. Other token (pools): USDT (5), USDC (4)
- staked or wrapped form of BTC, which the survey already covers: 11 pools. Other token (pools): cbBTC (11)
- staked or wrapped form of ETH, which the survey already covers: 9 pools. Other token (pools): aBasWETH (2), weETH (2), wstETH (2), cbETH (1), osETH (1), stETH (1)
- the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin): 180 pools. Other token (pools): DAI (11), GHO (6), USDS (6), FRAX (5), USDe (5), AUSD (4), BUSD (4), PYUSD (4), TUSD (4), UST (4), FEI (3), LUSD (3), MIM (3), USD0 (3), USDGLO (3), USDP (3), USDbC (3), sUSD (3), BOB (2), CPI (2), DYAD (2), FIDD (2), FUN (2), RLUSD (2), RSV (2), USD1 (2), USDC (2), USDD (2), USDN (2), USDV (2), USDa (2), USDai (2), USDf (2), crvUSD (2), oUSDT (2), omUSD (2), sp-ysUSDC (2), 3Crv (1), AIUSD (1), BOLD (1), BUDS (1), Bold (1), BtcUSD (1), CHOICE (1), DOC (1), DSU (1), DUSD (1), EMAUSD (1), FDUSD (1), GUSD (1), GYD (1), INDEX (1), LUAUSD (1), MAI (1), MNEE (1), MUSD (1), MfT (1), O (1), OUSD (1), PRGT (1), R (1), SBC (1), UDS (1), URM (1), URWA.Ai (1), USAD (1), USAT (1), USD+ (1), USD2 (1), USDCV (1), USDG (1), USDKG (1), USDM (1), USDQ (1), USDT (1), USDm (1), USD₮0 (1), USN (1), USSD (1), USSI (1), USTT (1), VUSD (1), WATER (1), XUSD (1), YUSD (1), ZUSD (1), aEthUSDC (1), aUSDC (1), deUSD (1), eUSD (1), iUSD (1), ltPARA (1), msUSD (1), oneBTC (1), oneFOX (1), oneFUSE (1), oneICHI (1), oneOJA (1), oneWING (1), rUSD (1), thBILL (1), wM (1)

The one removed pool that meets both criteria under `v1`:

| Pool | Rule | Worst-year median TVL | Priced window (months) |
|---|---|---|---|
| FRAX/USDC 0.05% Ethereum (`0xc63b0708e2f7e69cb8a1df0e1389a98c35a76d52`) | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) | $85.28M | 43.1 |

Under `v2` no removed pool meets the criteria.

## Pools checked

Counts per chain. "Meet history", "meet liquidity" and "qualify" count every pool, removed or not. "No TVL series" is a pool for which the data set returned no daily TVL.

TVL query `v1`:

| Chain | Pools checked | Stable to stable | Staked or wrapped ETH/BTC | Pegged by their prices | Left to judge | No TVL series | Meet history | Meet liquidity | Qualify |
|---|---|---|---|---|---|---|---|---|---|
| arbitrum | 86 | 6 | 3 | 17 | 60 | 0 | 15 | 1 | 1 |
| base | 256 | 1 | 11 | 46 | 198 | 0 | 4 | 0 | 0 |
| ethereum | 368 | 2 | 6 | 117 | 243 | 134 | 6 | 6 | 1 |
| all | 710 | 9 | 20 | 180 | 501 | 134 | 25 | 7 | 2 |

TVL query `v2`:

| Chain | Pools checked | Stable to stable | Staked or wrapped ETH/BTC | Pegged by their prices | Left to judge | No TVL series | Meet history | Meet liquidity | Qualify |
|---|---|---|---|---|---|---|---|---|---|
| arbitrum | 86 | 6 | 3 | 17 | 60 | 0 | 15 | 1 | 1 |
| base | 256 | 1 | 11 | 46 | 198 | 0 | 4 | 0 | 0 |
| ethereum | 368 | 2 | 6 | 117 | 243 | 0 | 14 | 0 | 0 |
| all | 710 | 9 | 20 | 180 | 501 | 0 | 33 | 1 | 1 |

## The universe

| Pool | Pool contract | Listed as | Priced window (months) | Median TVL by year | Binance spot | Underlying |
|---|---|---|---|---|---|---|
| WETH/USDC 0.05% Arbitrum | `0xc6962004f452be9203591991d15f6b388e09e8d0` | quote as base | 2023-06-11 to 2026-12-03 (41.8) | 2023: $23.03M, 2024: $39.43M, 2025: $77.29M, 2026: $56.48M | ETHUSDT since 2017-08-17 (TRADING) | ETH |

The data file holds, for the pool: the chain, pool contract, both token addresses, fee, the priced window, the yearly median TVL and the number of daily samples behind each, whether the listing prints the quote token as the base ("quote as base": the data set lists this pool as USDC/WETH, so a lookup for base WETH and quote USDC misses it), and the Binance pair. Its candles price USDC (close near 1.0), with the WETH/USD rate in the `exchange_rate` column, so anyone building execution on them must invert them or take prices from the Binance series; the cost model needs only the TVL.

## Pools that meet one criterion but not both

Every pool that meets the history criterion or the liquidity criterion alone, deepest worst year first, with whether a rule removes it. These are the nearest misses.

TVL query `v1`:

| Pool | Priced window (months) | Worst-year median TVL | Years under floor | Meets history | Meets liquidity | Excluded by a rule |
|---|---|---|---|---|---|---|
| WETH/USDC 0.05% Ethereum (`0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640`) | 2023-06-23 to 2024-12-09 (17.6) | $156.01M | none | no | yes | no |
| DAI/USDC 0.01% Ethereum (`0x5777d92f208679db4b9778590fa3cab3ac9e2168`) | 2023-06-24 to 2024-12-09 (17.5) | $73.30M | none | no | yes | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| USDT/USDC 0.01% Ethereum (`0x3416cf6c708da44db2624d63ea0aaef7113527c6`) | 2023-06-23 to 2024-12-09 (17.6) | $24.97M | none | no | yes | both tokens are dollar stablecoins |
| DAI/USDC 0.05% Ethereum (`0x6c6bc977e13df9b0de53b251522280bb72383700`) | 2023-06-24 to 2024-12-09 (17.5) | $23.19M | none | no | yes | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| USDM/USDT 0.05% Ethereum (`0x4a25dbdf9629b1782c3e2c7de3bdce41f1c7f801`) | 2023-11-10 to 2024-12-09 (12.9) | $20.00M | none | no | yes | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| WETH/USDT 0.05% Ethereum (`0x11b815efb8f581194ae79006d24e0d814b7697f6`) | 2021-05-06 to 2024-12-09 (43.1) | $17.43M | 2021, 2022 | yes | no | no |
| WETH/USDT 0.05% Arbitrum (`0x641c00a822e8b671738d32a431a4fb6074e5c79d`) | 2023-08-29 to 2026-12-03 (39.2) | $4.94M | 2023, 2024, 2025, 2026 | yes | no | no |
| XSGD/USDC 0.05% Ethereum (`0x6279653c28f138c8b31b8a0f6f8cd2c58e8c1705`) | 2021-06-10 to 2024-12-09 (42.0) | $1.24M | 2021, 2022, 2023, 2024 | yes | no | no |
| FRAX/USDT 0.05% Ethereum (`0xc2a856c3aff2110c1171b8f942256d40e980c726`) | 2021-08-16 to 2024-12-09 (39.8) | $944k | 2021, 2022, 2023, 2024 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| USDT/USDC 0.01% Arbitrum (`0xbe3ad6a5669dc0b8b12febc03608860c31e2eef6`) | 2023-08-29 to 2026-12-03 (39.2) | $782k | 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| DAI/USDT 0.01% Arbitrum (`0x7f580f8a02b759c350e6b8340e7c2d4b8162b6a9`) | 2023-08-29 to 2026-12-03 (39.2) | $144k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| DAI/USDC 0.01% Arbitrum (`0x7cf803e8d82a50504180f417b8bc7a493c0a0503`) | 2023-08-29 to 2026-12-03 (39.2) | $126k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| WBTC/USDC 0.05% Ethereum (`0x9a772018fbd77fcd2d25657e5c547baff3fd7d16`) | 2021-06-04 to 2024-12-09 (42.2) | $99k | 2021, 2022, 2023, 2024 | yes | no | no |
| WETH/USDC 0.05% Base (`0xd0b53d9277642d899df5c87a3966a349a798f224`) | 2023-09-07 to 2026-12-03 (38.9) | $86k | 2023, 2024, 2025, 2026 | yes | no | no |
| USDC/USDC 0.01% Arbitrum (`0x8e295789c9465487074a65b1ae9ce0351172393f`) | 2023-08-29 to 2026-12-03 (39.2) | $79k | 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| USDC/USDT 0.05% Arbitrum (`0x13398e27a21be1218b6900cbedf677571df42a48`) | 2023-08-29 to 2026-12-03 (39.2) | $32k | 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| USDbC/USDC 0.01% Base (`0x06959273e9a65433de71f5a452d529544e07ddd0`) | 2023-09-14 to 2026-12-03 (38.6) | $19k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| USDC/USDT 0.01% Arbitrum (`0x8c9d230d45d6cfee39a6680fb7cb7e8de7ea8e71`) | 2023-08-29 to 2026-12-03 (39.2) | $18k | 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| ARB/USDT 0.05% Arbitrum (`0xb791ad21ba45c76629003b4a2f04c0d544406e37`) | 2023-08-29 to 2026-12-03 (39.2) | $7k | 2023, 2024, 2025, 2026 | yes | no | no |
| MIM/USDT 0.05% Arbitrum (`0x27807dd7adf218e1f4d885d54ed51c70efb9de50`) | 2023-08-29 to 2026-11-27 (39.0) | $5k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 0.01% Arbitrum (`0x6f38e884725a116c9c7fbf208e79fe8828a2595f`) | 2023-06-12 to 2026-12-03 (41.7) | $5k | 2023, 2024, 2025, 2026 | yes | no | no |
| USDbC/USDC 0.05% Base (`0x92722287d2819012dd8ec07b4e426ac00dd11103`) | 2023-09-08 to 2026-11-09 (38.0) | $5k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| USDT/USDC 0.05% Arbitrum (`0xbce73c2e5a623054b0e8e2428e956f4b9d0412a5`) | 2023-08-29 to 2026-12-03 (39.2) | $4k | 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| WETH/USDT 0.01% Arbitrum (`0x42161084d0672e1d3f26a9b53e653be2084ff19c`) | 2023-08-29 to 2026-12-03 (39.2) | $3k | 2023, 2024, 2025, 2026 | yes | no | no |
| DAI/USDT 0.05% Arbitrum (`0x6387b0d5853184645cc9a77d6db133355d2eb4e4`) | 2023-08-29 to 2026-12-03 (39.2) | $3k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| WBTC/USDT 0.05% Ethereum (`0x56534741cd8b152df6d48adf7ac51f75169a83b2`) | 2021-06-12 to 2024-12-09 (41.9) | $2k | 2021, 2022, 2023, 2024 | yes | no | no |
| WETH/USDC 0.01% Base (`0xb4cb800910b228ed3d0834cf79d697127bbb00e5`) | 2023-09-17 to 2026-12-03 (38.5) | $0 | 2023, 2024, 2025, 2026 | yes | no | no |
| ARB/USDT 0.01% Arbitrum (`0xdb9f3540955b3c5df246dba83b96727fcb3424a1`) | 2023-08-29 to 2026-10-10 (37.4) | $0 | 2023, 2024, 2025, 2026 | yes | no | no |

TVL query `v2`:

| Pool | Priced window (months) | Worst-year median TVL | Years under floor | Meets history | Meets liquidity | Excluded by a rule |
|---|---|---|---|---|---|---|
| WETH/USDT 0.05% Arbitrum (`0x641c00a822e8b671738d32a431a4fb6074e5c79d`) | 2023-08-29 to 2026-12-03 (39.2) | $4.94M | 2023, 2024, 2025, 2026 | yes | no | no |
| USDT/USDC 0.01% Arbitrum (`0xbe3ad6a5669dc0b8b12febc03608860c31e2eef6`) | 2023-08-29 to 2026-12-03 (39.2) | $782k | 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| FRAX/USDC 0.05% Ethereum (`0xc63b0708e2f7e69cb8a1df0e1389a98c35a76d52`) | 2023-07-12 to 2026-12-02 (40.7) | $440k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| DAI/USDT 0.01% Arbitrum (`0x7f580f8a02b759c350e6b8340e7c2d4b8162b6a9`) | 2023-08-29 to 2026-12-03 (39.2) | $144k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| DAI/USDC 0.01% Arbitrum (`0x7cf803e8d82a50504180f417b8bc7a493c0a0503`) | 2023-08-29 to 2026-12-03 (39.2) | $126k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| WETH/USDC 0.05% Base (`0xd0b53d9277642d899df5c87a3966a349a798f224`) | 2023-09-07 to 2026-12-03 (38.9) | $86k | 2023, 2024, 2025, 2026 | yes | no | no |
| USDC/USDC 0.01% Arbitrum (`0x8e295789c9465487074a65b1ae9ce0351172393f`) | 2023-08-29 to 2026-12-03 (39.2) | $79k | 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| FLOAT/USDC 0.05% Ethereum (`0x7ee092fd479185dd741e3e6994f255bb3624f765`) | 2023-01-22 to 2026-07-30 (42.2) | $53k | 2023, 2024, 2025, 2026 | yes | no | no |
| USDC/USDT 0.05% Arbitrum (`0x13398e27a21be1218b6900cbedf677571df42a48`) | 2023-08-29 to 2026-12-03 (39.2) | $32k | 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| USDbC/USDC 0.01% Base (`0x06959273e9a65433de71f5a452d529544e07ddd0`) | 2023-09-14 to 2026-12-03 (38.6) | $19k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| USDC/USDT 0.01% Arbitrum (`0x8c9d230d45d6cfee39a6680fb7cb7e8de7ea8e71`) | 2023-08-29 to 2026-12-03 (39.2) | $18k | 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| ARB/USDT 0.05% Arbitrum (`0xb791ad21ba45c76629003b4a2f04c0d544406e37`) | 2023-08-29 to 2026-12-03 (39.2) | $7k | 2023, 2024, 2025, 2026 | yes | no | no |
| MIM/USDT 0.05% Arbitrum (`0x27807dd7adf218e1f4d885d54ed51c70efb9de50`) | 2023-08-29 to 2026-11-27 (39.0) | $5k | 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 0.01% Arbitrum (`0x6f38e884725a116c9c7fbf208e79fe8828a2595f`) | 2023-06-12 to 2026-12-03 (41.7) | $5k | 2023, 2024, 2025, 2026 | yes | no | no |
| USDbC/USDC 0.05% Base (`0x92722287d2819012dd8ec07b4e426ac00dd11103`) | 2023-09-08 to 2026-11-09 (38.0) | $5k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| USDT/USDC 0.05% Arbitrum (`0xbce73c2e5a623054b0e8e2428e956f4b9d0412a5`) | 2023-08-29 to 2026-12-03 (39.2) | $4k | 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| WETH/USDT 0.01% Arbitrum (`0x42161084d0672e1d3f26a9b53e653be2084ff19c`) | 2023-08-29 to 2026-12-03 (39.2) | $3k | 2023, 2024, 2025, 2026 | yes | no | no |
| DAI/USDT 0.05% Arbitrum (`0x6387b0d5853184645cc9a77d6db133355d2eb4e4`) | 2023-08-29 to 2026-12-03 (39.2) | $3k | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| USDT/USDC 0.01% Ethereum (`0x3416cf6c708da44db2624d63ea0aaef7113527c6`) | 2022-03-11 to 2026-12-02 (56.7) | $0 | 2023, 2026 | yes | no | both tokens are dollar stablecoins |
| USDT/USDC 0.05% Ethereum (`0x7858e59e0c01ea06df3af3d20ac7b0003275d4bf`) | 2022-03-11 to 2026-12-02 (56.7) | $0 | 2022, 2023, 2024, 2025, 2026 | yes | no | both tokens are dollar stablecoins |
| WETH/USDC 0.05% Ethereum (`0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640`) | 2022-03-11 to 2026-12-02 (56.7) | $0 | 2023 | yes | no | no |
| NCR/USDC 0.05% Ethereum (`0xdd005650ac6805457f4fa6ee1816813ce815e914`) | 2022-03-11 to 2026-12-02 (56.7) | $0 | 2022, 2023, 2024, 2025, 2026 | yes | no | no |
| WETH/USDC 0.01% Ethereum (`0xe0554a476a092703abdb3ef35c80e0d76d32939f`) | 2022-03-11 to 2026-12-02 (56.7) | $0 | 2022, 2023, 2024, 2025, 2026 | yes | no | no |
| XSGD/USDC 0.05% Ethereum (`0x6279653c28f138c8b31b8a0f6f8cd2c58e8c1705`) | 2023-07-16 to 2026-12-02 (40.6) | $0 | 2023, 2024, 2025, 2026 | yes | no | no |
| GUSD/USDC 0.05% Ethereum (`0x5aa1356999821b533ec5d9f79c23b8cb7c295c61`) | 2023-08-09 to 2026-12-02 (39.8) | $0 | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| WETH/USDC 0.01% Base (`0xb4cb800910b228ed3d0834cf79d697127bbb00e5`) | 2023-09-17 to 2026-12-03 (38.5) | $0 | 2023, 2024, 2025, 2026 | yes | no | no |
| DAI/USDT 0.01% Ethereum (`0x48da0965ab2d2cbf1c17c09cfb5cbe67ad5b1406`) | 2023-09-20 to 2026-12-02 (38.4) | $0 | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| USDP/USDC 0.05% Ethereum (`0x5720eb958685deeeb5aa0b34f677861ce3a8c7f5`) | 2023-09-20 to 2026-12-02 (38.4) | $0 | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| DAI/USDC 0.01% Ethereum (`0x5777d92f208679db4b9778590fa3cab3ac9e2168`) | 2023-09-20 to 2026-12-02 (38.4) | $0 | 2023, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| DAI/USDC 0.05% Ethereum (`0x6c6bc977e13df9b0de53b251522280bb72383700`) | 2023-09-20 to 2026-12-02 (38.4) | $0 | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| DAI/USDT 0.05% Ethereum (`0x6f48eca74b38d2936b02ab603ff4e36a6c0e3a77`) | 2023-09-20 to 2026-12-02 (38.4) | $0 | 2023, 2024, 2025, 2026 | yes | no | the pool's prices keep the other token within 5% of one dollar (treated as a dollar stablecoin) |
| ARB/USDT 0.01% Arbitrum (`0xdb9f3540955b3c5df246dba83b96727fcb3424a1`) | 2023-08-29 to 2026-10-10 (37.4) | $0 | 2023, 2024, 2025, 2026 | yes | no | no |


## What the Ethereum mainnet TVL series does

The data set's `v1` TVL series for Ethereum mainnet ends on 2024-12-08, though the 4h candles run to 2026-12-03. A mainnet pool whose series starts in mid-2023 therefore has a priced window of about 17.5 months and fails the history criterion under `v1`, whatever its depth (mainnet WETH/USDC 0.05% has 17.6 months). Pools whose series starts earlier keep a longer window: 6 of the 368 mainnet pools still meet the history criterion under `v1` (windows of 39.8 to 43.1 months), but none of them is deep enough except FRAX/USDC. 134 of the 368 mainnet pools have no `v1` series at all (all 134 have a `v2` series). Under `v1`, six mainnet pools meet the liquidity criterion (WETH/USDC 0.05% at $156.0M in its worst year, and DAI/USDC 0.01%, DAI/USDC 0.05%, USDT/USDC 0.01%, USDM/USDT 0.05% and FRAX/USDC 0.05%, which are dollar stablecoin pools; FRAX/USDC is the one that also has the history). Of those six, the only pool with a non-dollar asset is mainnet WETH/USDC 0.05%.

Under `v2` the series is long (14 mainnet pools meet the history criterion) but sparse: it has a sample on well under every day, so a calendar year often has fewer than 30 samples and fails. No mainnet pool meets the liquidity criterion under `v2`, and mainnet WETH/USDC 0.05% fails it on 2023 alone (worst-year median shown as $0 because that year is thin, not because the pool is empty).

What this does to the result: the universe contains no mainnet pool because of the data set's TVL series, not because of the pools' depth. If the right TVL series for mainnet were known, mainnet WETH/USDC 0.05% could meet both criteria. It would still be a second pool for ETH and would add no independent trades (see "Result"). The two queries disagree where they overlap (the venue survey measured the `v1` value at 63% of `v2` for mainnet WBTC/USDC 0.3% on the one day both queries have a value), and which one is right needs a source outside this data set. This task does not settle it and does not join the two queries.

## Limits

- **The native pool's 2023 window start is checked, not assumed.** The data set's first swap for the pool is on 2023-06-09, its first candle is 2023-06-09 and its first TVL sample above the $1,000 dust level is 2023-06-10, so its priced window starts 2023-06-11. The other native-USDC pools in the data set start between 2023-06-09 and 2023-06-13 (venue survey). The pools that start on 2023-08-29 are the USDC.e and USDT pools, whose `v1` series starts on 2023-08-28 in this data set, so the later start is a property of those pools' series, not evidence that the native pool's early samples are false. The pool's creation block and the date native USDC first moved on Arbitrum were not checked on an explorer. As a sensitivity, measured on 2026-12-03 from the same series and not part of the script's output: the 2023 median TVL over only the samples from 2023-08-29 (125 samples) is $22.9M, against $23.0M for the 80 samples before that date, and a window starting 2023-08-29 is 39.2 months. The pool clears both criteria on either start.
- **The data set's TVL was not cross-checked against an independent source.** Some values look low next to what such pools are generally believed to hold (Base WETH/USDC 0.05% at $86k in its worst year, mainnet WBTC/USDC 0.05% at $99k). No explorer or subgraph check was made in this task, so the universe is "what the data set's TVL says", and the "nothing to add" result rests on that series.
- **A different asset is not an independent source of trades.** ETH, BTC and other crypto assets are highly correlated, so a pair added later from another asset would still add correlated trades. The gate counts trades; it does not correct for that.
- **The pair set is limited to the task's rule.** Only pools with a fee of 0.05% or less and native USDC or USDT on one side were surveyed here. Pools of other fee tiers or quoted in WETH are outside "no other pair qualifies".
- **TVL is not in-range liquidity.** The data gives total value locked per day and no tick data. A pool above $20M may hold less liquidity near the price. The floor is the plan's own value.
- **The criteria read the whole window, including the final 12 months (2025-12-03 to 2026-12-03).** The liquidity statistics here cover the holdout window, and the universe was chosen with them. They carry no strategy information, but any later V1 result should say that the venue choice used holdout-period liquidity.
- **The exclusion rules rest on prices and symbols.** The stablecoin test reads the pool's own candles, so a token with a dollar price held near 1.0 by an illiquid pool is treated as a stablecoin (the removed list includes tokens that are not stablecoins by name). That only matters for a pool that meets both criteria, and the only one is FRAX/USDC, a real stablecoin. The wrapper list is a fixed list of symbols.
- **Three cbBTC pools on Base (0.04% USDC, 0.04% USDT, 0.01% USDT) were read from the first survey's cache.** A fetch of their 4h candles alone returns no data today, though the first survey's cache holds rows for them from earlier on 2026-12-03. Their rows therefore carry no price columns, so the stablecoin test has no prices for them (unknown, so not removed by it). Rule 2 removes all three as cbBTC, and each fails the liquidity criterion by a wide margin ($82k, $14k and $2k worst-year median TVL in the venue survey).
- The pair set is the data set's. A pool it does not list was not seen. The fee ceiling (0.05%) and the two dollar sides are the task's, and pools of 0.3% and 1% are not in this universe (the venue survey covers them for WETH and BTC).
- Costs were not priced in this task. The cost sweep for the one pool is in the [venue survey](./dex-venue-survey.md).

## Run it

Needs the framework environment ([environment.md](./environment.md)) and a Trading Strategy API key in the environment. From the repository root:

```shell
TRADING_STRATEGY_API_KEY=<your key> BASE_BINANCE_API_URL=https://data-api.binance.vision \
.venv/bin/python -m strategies.supply_demand_v1.dex_universe --raw-dir <folder> --write-json <file>
```

`--raw-dir` keeps each pool's raw series (pick a folder outside the repository; to refresh the data, point it at a new folder, as for the venue survey). A re-run prints different numbers because the data set keeps growing; this doc is a dated snapshot. The run asks Binance's public endpoint for the pairs of the qualifying pools only (`--skip-binance` skips it; the base URL must be https). The key is read from the environment and never printed or written; supply it through a secrets manager's run command or a prompt rather than typing it into a shell line that lands in history.

**The committed `dex_universe.json` is the binding list**, fixed on 2026-12-03 before any V1 result. A rerun must write to a scratch path outside the repository, never over it. A rerun whose `universe` list differs does not replace the file: it is recorded as a new dated amendment in the plan (section 10), written before any result for an added pair exists. A rerun will not reproduce the three cbBTC Base pools described under Limits, so small differences in the "pegged" and "no price" counts are expected; only a change in the `universe` list matters. The script writes `--write-json` only when every fetch succeeded, and leaves an existing file untouched otherwise. If the Binance check fails (a geo-block or a timeout), rerun with `--skip-binance` and read the pair from Binance's public site by hand; the raw-dir cache makes the rerun cheap. A fetch that fails is listed, and the script then exits with a non-zero status and says the universe is not valid. The first full run took about 20 minutes on a loaded machine, because the data service rate-limits bursts.
