"""Trading Strategy framework wiring for the multi-timeframe indicators (task B04)

``create_indicators`` registers one per-pair OHLCV indicator, ``sd_mtf``, whose rows come from
``mtf_indicators.MtfIndicators``. The framework is imported only inside the functions that need
it, so this module imports without it; the row-building function ``sd_mtf_frame`` is plain pandas
and the ``unit-tests`` job covers it.

How the framework reads the rows. The framework indexes a per-pair indicator by candle open
time and, at a decision cycle stamped ts, ``StrategyInput.indicators.get_indicator_value`` reads
the row at ts minus one candle: the candle that has just closed. So the row at open time k holds
the indicators as of k + one base candle, the close of that candle, and a decision at ts sees
the indicators as of ts. No row reads a candle that closes after its own time.

Zones come from the pair's own candles (the DEX pool) by default. With ``zone_candles_path``
set, the indicators are built from other candles instead, for example Binance spot ETHUSDT for
WETH/USDC (plan section 4). The path is a parquet file of open/high/low/close candles indexed by
open time (or with a ``timestamp`` column); ``{base}`` in it is replaced by the pair's base
token symbol. All values of that indicator, the price included, then come from those candles.
"""

from __future__ import annotations

import json
from dataclasses import fields
from typing import Any, Dict, List, Optional

import pandas as pd

from .mtf_indicators import TIMEFRAMES, MtfIndicators, MtfSnapshot
from .strategy_core import SupplyDemandParameters, Zone, average_true_range
from .types import DistalSpan, ZoneType

INDICATOR_NAME = "sd_mtf"

# The SupplyDemandParameters fields the indicators read. Only these go to the framework, whose
# cache key is built from the parameter values.
INDICATOR_PARAMETERS = (
    "boring_body_ratio",
    "min_legin_candles",
    "min_base_candles",
    "min_legout_candles",
    "allow_continuation",
    "distal_span",
    "invalidate_depth",
    "atr_period",
    "pivot_len",
    "equal_tolerance_atr",
)

# Zone fields carried in the ``zones`` column (JSON), enough for scoring and targets in B05.
ZONE_FIELDS = ("zone_type", "proximal", "distal", "base_start_idx", "base_end_idx", "legout_start_idx",
               "legout_end_idx", "base_len", "legout_len", "legin_len", "pattern", "legout_range",
               "atr_at_base", "freshness_touches", "as_of_idx")


def indicator_parameters(parameters: Any) -> Dict[str, Any]:
    """The indicator-relevant values of a parameters object, as plain JSON-able values."""
    defaults = SupplyDemandParameters()
    out = {}
    for name in INDICATOR_PARAMETERS:
        value = _get(parameters, name, getattr(defaults, name))
        if isinstance(value, DistalSpan):
            value = value.value
        out[name] = value
    return out


def _parameters(values: Dict[str, Any]) -> SupplyDemandParameters:
    known = {f.name for f in fields(SupplyDemandParameters)}
    unknown = set(values) - known
    if unknown:
        raise ValueError(f"unknown strategy parameters {sorted(unknown)}")
    values = dict(values)
    if "distal_span" in values:
        values["distal_span"] = DistalSpan(values["distal_span"])
    return SupplyDemandParameters(**values)


def zones_to_json(zones: List[Zone], base_index: pd.DatetimeIndex, partial: Optional[List[bool]] = None) -> str:
    """Zones as a JSON list; indexes become zone-bar open times (ISO strings).

    ``partial`` (one flag per zone, task B05) adds a ``partial`` field: True when a bar the zone
    rests on was built from partial data (``MtfIndicators.zone_partial``).
    """
    rows = []
    for i, zone in enumerate(zones):
        row = {}
        for name in ZONE_FIELDS:
            value = getattr(zone, name)
            if isinstance(value, ZoneType):
                value = value.value
            elif name.endswith("_idx") and name != "as_of_idx":
                value = base_index[value].isoformat()
            row[name] = value
        row["as_of_bar"] = base_index[zone.as_of_idx].isoformat()
        if partial is not None:
            row["partial"] = bool(partial[i])
        rows.append(row)
    return json.dumps(rows, separators=(",", ":"))


def zones_from_json(text: Optional[str]) -> List[dict]:
    """The zones of one row, as dicts (zone_type is "supply" or "demand")."""
    if text is None or (isinstance(text, float) and pd.isna(text)):
        return []
    return json.loads(text)


# Columns of the indicator rows that are numbers; missing values are NaN.
FLOAT_COLUMNS = ("price", "curve_supply_proximal", "curve_demand_proximal", "atr",
                 "bar_open", "bar_high", "bar_low", "bar_close", "prev_bar_close")


def _bar_columns(snap: MtfSnapshot, ind: MtfIndicators) -> Dict[str, Any]:
    """The last closed zone bar, the one before it and ATR as of it (task B05: confirmation and stop)."""
    nan = float("nan")
    i = snap.zone_idx
    if i < 0:
        return {"bar_time": None, "bar_open": nan, "bar_high": nan, "bar_low": nan, "bar_close": nan,
                "prev_bar_close": nan, "atr": nan}
    bars = ind.zone_bars
    return {
        "bar_time": bars.index[i].isoformat(),
        "bar_open": float(bars["open"].iloc[i]),
        "bar_high": float(bars["high"].iloc[i]),
        "bar_low": float(bars["low"].iloc[i]),
        "bar_close": float(bars["close"].iloc[i]),
        "prev_bar_close": float(bars["close"].iloc[i - 1]) if i >= 1 else nan,
        "atr": average_true_range(ind.zone_timeline.candles, i, ind.parameters.atr_period),
    }


def _row(snap: MtfSnapshot, ind: MtfIndicators) -> Dict[str, Any]:
    fresh_demand = [z for z in snap.demand_zones() if z.freshness_touches == 0]
    fresh_supply = [z for z in snap.supply_zones() if z.freshness_touches == 0]
    return {
        **_bar_columns(snap, ind),
        "curve_partial": bool(snap.curve_partial),
        "trend_partial": bool(snap.trend_partial),
        "price": snap.price,
        "curve": snap.curve.value,
        "trend": snap.trend.value,
        "curve_supply_proximal": snap.curve_supply.proximal if snap.curve_supply else float("nan"),
        "curve_demand_proximal": snap.curve_demand.proximal if snap.curve_demand else float("nan"),
        "demand_zones": len(snap.demand_zones()),
        "supply_zones": len(snap.supply_zones()),
        "fresh_demand_zones": len(fresh_demand),
        "fresh_supply_zones": len(fresh_supply),
        "zones": zones_to_json(snap.zones, ind.zone_bars.index, [ind.zone_partial(z) for z in snap.zones]),
    }


def sd_mtf_frame(
    open: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    base_timeframe: str = "4h",
    zone_candles: Optional[pd.DataFrame] = None,
    **parameter_values,
) -> pd.DataFrame:
    """Rows of the ``sd_mtf`` indicator, indexed by candle open time (see the module docstring).

    The row at open time k holds the indicators as of k + one base candle. There is a row for
    every base-timeframe step from the first candle to the last, gaps included (a gap row
    repeats what is known), so the framework never has to look back past a missing row.
    """
    if zone_candles is None:
        zone_candles = pd.DataFrame({"open": open, "high": high, "low": low, "close": close})
    ind = MtfIndicators(zone_candles, base_timeframe, _parameters(parameter_values))
    step = TIMEFRAMES[base_timeframe]
    if ind.base.empty:
        return pd.DataFrame(columns=["price", "curve", "trend", "zones"])
    times = pd.date_range(ind.base.index[0] + step, ind.base.index[-1] + step, freq=step)
    rows = [_row(ind.at(t), ind) for t in times]
    frame = pd.DataFrame(rows, index=pd.DatetimeIndex(times - step, name="timestamp"))
    return frame.astype({column: float for column in FLOAT_COLUMNS})


def read_zone_candles(path_template: str, base_symbol: str) -> pd.DataFrame:
    """Candles from a parquet file; ``{base}`` in the path is the pair's base token symbol."""
    return pd.read_parquet(path_template.format(base=base_symbol))


def sd_mtf_indicator(
    open: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    pair=None,
    base_timeframe: str = "4h",
    zone_candles_path: Optional[str] = None,
    boring_body_ratio: float = 0.50,
    min_legin_candles: int = 1,
    min_base_candles: int = 1,
    min_legout_candles: int = 1,
    allow_continuation: bool = False,
    distal_span: str = DistalSpan.BASE_PLUS_FIRST_LEGOUT.value,
    invalidate_depth: float = 0.50,
    atr_period: int = 14,
    pivot_len: int = 2,
    equal_tolerance_atr: float = 0.25,
) -> pd.DataFrame:
    """The framework's per-pair OHLCV indicator function (``IndicatorSource.ohlcv``).

    The framework passes only arguments the function names, so every parameter in
    ``INDICATOR_PARAMETERS`` is an explicit argument here. The defaults are never used by
    ``create_indicators``, which passes all of them.
    """
    zone_candles = None
    if zone_candles_path:
        zone_candles = read_zone_candles(zone_candles_path, pair.base.token_symbol)
    parameter_values = {
        "boring_body_ratio": boring_body_ratio,
        "min_legin_candles": min_legin_candles,
        "min_base_candles": min_base_candles,
        "min_legout_candles": min_legout_candles,
        "allow_continuation": allow_continuation,
        "distal_span": distal_span,
        "invalidate_depth": invalidate_depth,
        "atr_period": atr_period,
        "pivot_len": pivot_len,
        "equal_tolerance_atr": equal_tolerance_atr,
    }
    return sd_mtf_frame(open, high, low, close, base_timeframe, zone_candles, **parameter_values)


def create_indicators(timestamp, parameters, strategy_universe, execution_context):
    """``create_indicators`` for ``run_backtest_inline`` (CreateIndicatorsProtocolV2).

    Reads from ``parameters`` the rule values in ``INDICATOR_PARAMETERS`` (defaults from
    ``SupplyDemandParameters``), ``base_timeframe`` (default "4h", the universe's candle time
    frame) and ``zone_candles_path`` (default none: the pair's own candles).
    """
    from tradeexecutor.strategy.pandas_trader.indicator import IndicatorSet, IndicatorSource

    values = indicator_parameters(parameters)
    values["base_timeframe"] = _get(parameters, "base_timeframe", "4h")
    zone_candles_path = _get(parameters, "zone_candles_path", None)
    if zone_candles_path:
        values["zone_candles_path"] = zone_candles_path
    indicators = IndicatorSet()
    indicators.add(INDICATOR_NAME, sd_mtf_indicator, values, IndicatorSource.ohlcv)
    return indicators


def _get(parameters: Any, name: str, default: Any) -> Any:
    """A value from a dict (the framework's StrategyParameters is one) or from an object."""
    if isinstance(parameters, dict):
        return parameters.get(name, default)
    return getattr(parameters, name, default)


# Variant V1 pools (plan section 4): Uniswap v3 0.05% on Arbitrum.
V1_PAIRS = (
    ("arbitrum", "uniswap-v3", "WETH", "USDC", 0.0005),
    ("arbitrum", "uniswap-v3", "WBTC", "USDC", 0.0005),
)


def create_trading_universe(timestamp, client, execution_context, universe_options):
    """The V1 universe: the two 0.05% pools on 4h candles (CreateTradingUniverseProtocol).

    No stop-loss candles are loaded: B04 needs none, and B05 adds the 15m series it uses.
    """
    from tradingstrategy.chain import ChainId
    from tradingstrategy.timebucket import TimeBucket
    from tradeexecutor.strategy.trading_strategy_universe import TradingStrategyUniverse, load_partial_data

    pairs = [(ChainId[chain], exchange, base, quote, fee) for chain, exchange, base, quote, fee in V1_PAIRS]
    dataset = load_partial_data(
        client,
        execution_context=execution_context,
        time_bucket=TimeBucket.h4,
        pairs=pairs,
        universe_options=universe_options,
        start_at=universe_options.start_at,
        end_at=universe_options.end_at,
    )
    return TradingStrategyUniverse.create_from_dataset(dataset, reserve_asset="USDC")
