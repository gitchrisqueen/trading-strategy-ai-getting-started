# Golden fixtures (copied from the sister repo)

These JSON files are copies of the golden fixtures in
[gitchrisqueen/trading-app](https://github.com/gitchrisqueen/trading-app), taken at commit
`133f3c44a182f7a4f37084e4e65221c2a2b94941` (the tip of master when they were copied). The fixture files were last
changed at `5bfeeccd0ff9a71724920f75df84983814dc6121`.

Source: [`__tests__/fixtures/golden/`](https://github.com/gitchrisqueen/trading-app/tree/133f3c44a182f7a4f37084e4e65221c2a2b94941/__tests__/fixtures/golden).
Each fixture names its rule id in the sister repo's registry,
[`eval/rules.json`](https://github.com/gitchrisqueen/trading-app/blob/133f3c44a182f7a4f37084e4e65221c2a2b94941/eval/rules.json).
The derivation of each expected result is in the comments of the JavaScript source file of the
same name. JSON keeps the data, not the comments.

`tests/test_golden_fixtures.py` runs them against `strategies/supply_demand_v1/strategy_core.py`.

## How the copy was made

Each source module (`candle-rules.js`, `zone-shape.js`, `zone-lines.js`, `freshness.js`,
`curve.js`, `trend.js`, `matrix.js`, `enhancers.js`, `atr.js`) was loaded with Node and its
exported list written out as JSON, unchanged apart from layout. Rows are
`[open, high, low, close]`.

## Coverage

- 123 fixtures copied, covering 121 of the registry's 156 rule ids.
- 121 fixtures run (119 rule ids). Two are not ported:
  - `curve.nearest_fresh.demand` and `curve.nearest_fresh.supply` run on the JavaScript engine's
    legacy zone detection (`zone_detection: legacy`). The fixture says spec detection would
    remove the zone they use. This repo has no legacy detection to run them on. The nearest-zone
    rule they check is tested in `tests/test_rule_functions.py` (`TestNearestFreshZone`).
- Not copied: `trades.js` and `sizing.js`, which hold the fixtures of the other 35 registry ids
  (under `trade`, `exit`, `sizing`, `rr`, `trail` and `entry`). They cover order placement,
  exits and sizing, which are later tasks (B03 to B05), not the pure rule functions.
  (`drivers.js` in the same folder runs the fixtures on the JavaScript engine; it holds no
  fixture data.)
