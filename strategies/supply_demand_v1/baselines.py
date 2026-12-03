"""Baselines for variant V1: buy-and-hold and random entry (task B06)

The go/no-go gate of the plan (docs/plans/supply-demand-dex-backtest-plan.md, section 6) asks whether V1
beats the 95th percentile of a random-entry baseline and beats buy-and-hold on a risk-adjusted basis. This
module builds both, plus the pieces they need: an exit simulator that exits the way the framework run did, a
replay check that proves it, an account that sizes and prices trades the way V1 does, and the statistics.

Pure Python (numpy and pandas), no Trading Strategy framework. Everything runs on arrays, so 1,000 seeds
need no framework call. The design follows the sister repo's baselines
(https://github.com/gitchrisqueen/trading-app/blob/master/docs/backtest-baselines.md) and metrics
(https://github.com/gitchrisqueen/trading-app/blob/master/docs/backtest-metrics.md). See docs/v1-baselines.md.

Exit mechanics (the first run, docs/v1-trades.md): the framework reads the open of each 15m candle, not its
low or high. A stop triggers at the first open at or below it and fills at that open, so a fall that gaps
fills past the stop. A target triggers at the first open at or above it and fills at that open. The first
check after an entry at decision time T is the open of the next 15m candle. Between 4h decision times the
stop is fixed; at a decision time the breakeven rule of ``v1_rules.breakeven_stop`` (called here, not
copied) may move it to the entry price, from the next check on.
"""

from __future__ import annotations

import dataclasses
import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from . import v1_rules as rules
from .dex_cost_model import DexCostModel, LiquidityUnavailable
from .strategy_core import SupplyDemandParameters

V1_DEFAULTS = SupplyDemandParameters(long_only=True)  # the same defaults as v1_backtest.V1_DEFAULTS

N_SEEDS = 1000
BASE_SEED = 49  # fixed: the seed of run i is the pair (BASE_SEED, i)
MAX_DRAWS = 1000  # draws per trade before a window is called too crowded
SINGLE_TRADE_DRAWS = 3000  # lone random trades for the holding-time diagnostic
SINGLE_TRADE_STREAM = 10**9  # its random stream: the pair (base seed, this), apart from the seeds 0 to N - 1
MULTIPLIERS = (0.0, 1.0, 2.0)
MULTIPLIER_KEYS = ("0x", "1x", "2x")
PERIODS_PER_YEAR = 6 * 365  # 4h marks, every day of the year (crypto trades every day)
REPLAY_GROSS_R_TOLERANCE = 1e-6
_NOISE = 1e-12  # below this a curve's drawdown or return volatility is float noise
START_EQUITY = 10_000.0

_NS_15M = int(rules.M15.value)
_NS_4H = int(rules.H4.value)
_NS_DAY = int(pd.Timedelta(days=1).value)

LIMITS = (
    "One in-sample window with default parameters: this proves nothing about an edge.",
    "Random entries test the whole entry rule (gate, zone and trigger) against random timing, not each part; "
    "the window's market direction helps random longs as it helps the strategy.",
    "Few trades make the random-entry distribution wide; the gate needs at least 100 out-of-sample trades.",
    "Stop distances and target R are the strategy's own, resampled: they test entry timing and price, not the "
    "distances.",
    "Random trades still open at the end of the window are redrawn, as the strategy's open trades are left out of "
    "its figures; this slightly favours short holds near the end.",
    "Breakeven is supported, the technical trail is not (it is off by default and absent from the logs replayed).",
    "Costs use one pool's TVL with a constant-product impact approximation (docs/dex-cost-model.md).",
    "An entry logged at a decision time with no 15m candle (no swap in that quarter hour) is placed on the first "
    "candle after it inside the same 4h candle, whose open priced the framework's entry; such entries are counted "
    "in entries_moved. The framework's stop checks inside that gap read the last open before it; the replay does not.",
)


class WindowTooCrowded(RuntimeError):
    """A random run could not place its trades: the window cannot hold that many."""


# ---------------------------------------------------------------------------
# Prices
# ---------------------------------------------------------------------------

@dataclass(frozen=True, eq=False)
class PriceSeries:
    """15m candles of the execution pool on arrays. ``decision_indices`` are the candles that open on a 4h
    boundary: the strategy's decision times."""
    times_ts: pd.DatetimeIndex
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    ns: np.ndarray = field(repr=False)
    decision_indices: np.ndarray = field(repr=False)

    @classmethod
    def from_frame(cls, frame: pd.DataFrame) -> "PriceSeries":
        for column in ("open", "high", "low", "close"):
            if column not in frame.columns:
                raise ValueError(f"price series needs a {column!r} column")
        index = pd.DatetimeIndex(frame.index)
        if index.tz is not None:
            index = index.tz_convert("UTC").tz_localize(None)
        if len(index) == 0:
            raise ValueError("price series is empty")
        if not index.is_monotonic_increasing or index.has_duplicates:
            raise ValueError("price series must be sorted by time with no duplicate candle")
        arrays = {c: frame[c].to_numpy(dtype=float) for c in ("open", "high", "low", "close")}
        for name, values in arrays.items():
            if not np.isfinite(values).all() or (values <= 0).any():
                raise ValueError(f"price series {name!r} must be finite and above zero")
        ns = index.as_unit("ns").asi8
        decisions = np.nonzero(ns % _NS_4H == 0)[0]
        return cls(index, arrays["open"], arrays["high"], arrays["low"], arrays["close"], ns, decisions)

    def __len__(self) -> int:
        return len(self.open)

    def index_of(self, t) -> int:
        """Index of the candle that opens exactly at ``t``; KeyError when there is none."""
        value = pd.Timestamp(t).as_unit("ns").value
        i = int(np.searchsorted(self.ns, value))
        if i >= len(self.ns) or self.ns[i] != value:
            raise KeyError(f"{pd.Timestamp(t).isoformat()} is not in the price series")
        return i

    def entry_index_of(self, t) -> Tuple[int, bool]:
        """Index of the candle whose open priced a framework entry at decision time ``t``, and whether it was moved.

        The framework prices an entry at decision time T with the open of the pair's 4h candle at T, the first swap in
        [T, T + 4h). Usually that is the open of the 15m candle at T: the index is ``index_of(t)`` and ``moved`` is
        False. A DEX 15m series has no candle for a quarter hour with no swap; when the one at T is missing, the 4h
        open is the open of the first 15m candle after T inside [T, T + 4h), which is returned with ``moved`` True.
        KeyError when ``t`` is not a 4h decision time or no 15m candle opens in [T, T + 4h): a real mismatch.
        """
        try:
            return self.index_of(t), False
        except KeyError:
            pass
        value = pd.Timestamp(t).as_unit("ns").value
        shown = pd.Timestamp(t).isoformat()
        if value % _NS_4H:
            raise KeyError(f"{shown} is not in the price series and is not a 4h decision time")
        i = int(np.searchsorted(self.ns, value))
        if i >= len(self.ns) or self.ns[i] >= value + _NS_4H:
            raise KeyError(f"no 15m candle opens in the 4h candle at {shown}")
        return i, True

    @property
    def end_time(self) -> pd.Timestamp:
        """The close of the last candle."""
        return self.times_ts[-1] + rules.M15

    @property
    def window_days(self) -> float:
        return float((self.end_time - self.times_ts[self.decision_indices[0]]) / pd.Timedelta(days=1))


def _py(t: pd.Timestamp):
    return pd.Timestamp(t).to_pydatetime()


# ---------------------------------------------------------------------------
# The exit simulator
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ExitResult:
    exit_index: int
    exit_time: pd.Timestamp
    exit_price: float
    reason: str
    gross_r: float
    hold: pd.Timedelta
    stop_moves: Tuple[Tuple[pd.Timestamp, float], ...]


def simulate_long_exit(series: PriceSeries, entry_index: int, stop: float, target: float,
                       parameters: SupplyDemandParameters = V1_DEFAULTS,
                       entry_price: Optional[float] = None) -> Optional[ExitResult]:
    """Exit of a long entered at the open of candle ``entry_index`` (a decision time), as the framework run exits.

    Walks 4h segments. Within a segment the stop is fixed and the checks are the opens of the candles that
    opened in (D, D + 4h]; the open at D + 4h is checked against the old stop, then the breakeven decision runs
    at D + 4h with the highest high of the candles closed by then and the price at D + 4h
    (``v1_rules.breakeven_stop``). A gap in the series is read as the framework reads it: the first candle after
    the gap decides, and the price at a decision time inside a gap is the last open before it. Returns None when
    no exit comes before the series ends (the trade is open at the end). An entry candle that is not on a 4h
    boundary (``PriceSeries.entry_index_of`` moved it) keeps the decision times of the 4h candle it opens in.
    """
    if parameters.trail_mode != "off":
        raise ValueError("the baseline exit simulator supports breakeven only; trail_mode must be 'off'")
    entry = float(series.open[entry_index] if entry_price is None else entry_price)
    if not stop < entry:
        raise ValueError(f"stop {stop} is not below the entry {entry}")
    ns, opens, highs = series.ns, series.open, series.high
    t0 = int(ns[entry_index])
    t0 -= t0 % _NS_4H  # the decision time: the entry candle itself when it exists, else the one entry_index_of moved
    last_ns = int(ns[-1])
    current = stop
    moves: List[Tuple[pd.Timestamp, float]] = []
    # No exit can come later than the first open at or below the initial stop or at or above the target: the
    # stop only moves up, and the target does not move
    tail = opens[entry_index + 1:]
    first_hit = np.nonzero((tail <= stop) | (tail >= target))[0]
    bound = entry_index + 1 + int(first_hit[0]) if first_hit.size else None
    lo = entry_index + 1
    k = 1
    while True:
        boundary = t0 + k * _NS_4H
        hi = int(np.searchsorted(ns, boundary, side="right"))
        if hi > lo:
            segment = opens[lo:hi]
            hit = (segment <= current) | (segment >= target)
            if hit.any():
                j = lo + int(hit.argmax())
                price = float(opens[j])
                if price <= current:
                    reason = rules.EXIT_BREAKEVEN if moves else rules.EXIT_STOP
                else:
                    reason = rules.EXIT_TARGET
                exit_time = series.times_ts[j]
                return ExitResult(j, exit_time, price, reason, rules.gross_r(entry, price, stop),
                                  exit_time - series.times_ts[entry_index], tuple(moves))
            lo = hi
        if boundary > last_ns or (bound is not None and hi > bound):
            return None
        usable = int(np.searchsorted(ns, boundary - _NS_15M, side="right"))
        if usable > entry_index:
            highest = float(highs[entry_index:usable].max())
            price_now = float(opens[hi - 1])
            new_stop = rules.breakeven_stop(entry, stop, current, highest, price_now, parameters)
            if new_stop is not None:
                current = new_stop
                moves.append((pd.Timestamp(boundary, unit="ns"), new_stop))
        k += 1


# ---------------------------------------------------------------------------
# Replay: the strategy's own entries through the simulator
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ReplayRow:
    position_id: Any
    reproduced: bool
    why: str
    expected_reason: str
    got_reason: Optional[str]
    expected_exit_time: str
    got_exit_time: Optional[str]
    expected_gross_r: float
    got_gross_r: Optional[float]


@dataclass(frozen=True)
class ReplayReport:
    total: int
    reproduced: int
    rows: Tuple[ReplayRow, ...]
    max_abs_gross_r_difference: float
    tolerance: float = REPLAY_GROSS_R_TOLERANCE
    entry_price_differences: Tuple[Tuple[Any, float], ...] = ()
    entries_moved: Tuple[Dict[str, Any], ...] = ()

    @property
    def not_reproduced(self) -> List[ReplayRow]:
        return [r for r in self.rows if not r.reproduced]

    def to_dict(self) -> Dict[str, Any]:
        return {"total": self.total, "reproduced": self.reproduced, "tolerance_gross_r": self.tolerance,
                "max_abs_gross_r_difference": self.max_abs_gross_r_difference,
                "entry_price_differs_from_series_open": [{"position_id": p, "relative_difference": d}
                                                         for p, d in self.entry_price_differences],
                "entries_moved": [dict(m) for m in self.entries_moved],
                "not_reproduced": [dataclasses.asdict(r) for r in self.not_reproduced]}


def replay_exits(rows: Sequence[Mapping[str, Any]], series: PriceSeries,
                 parameters: SupplyDemandParameters = V1_DEFAULTS,
                 tolerance: float = REPLAY_GROSS_R_TOLERANCE) -> ReplayReport:
    """Feed each logged entry (time, entry price, initial stop, target) through the simulator and compare the exit.

    The simulator starts from the logged entry price, not the candle's open (the framework's price at a
    decision time can differ from the 15m open by a basis point; the report lists such entries). A trade
    reproduces when the exit reason and the exit time are the same and the gross R differs by at most
    ``tolerance``. Every row is reported; one that does not reproduce says why and is never dropped. An entry at a
    decision time with no 15m candle starts on the candle ``PriceSeries.entry_index_of`` names, and is listed.
    """
    out: List[ReplayRow] = []
    worst = 0.0
    off: List[Tuple[Any, float]] = []
    moved: List[Dict[str, Any]] = []
    for row in rows:
        pid = row.get("position_id")
        expected_reason = str(row["exit_reason"])
        expected_time = pd.Timestamp(row["exit_time"]).isoformat()
        expected_r = float(row["gross_r"])

        def fail(why, got=None):
            out.append(ReplayRow(pid, False, why, expected_reason, got.reason if got else None, expected_time,
                                 got.exit_time.isoformat() if got else None, expected_r,
                                 got.gross_r if got else None))

        try:
            entry_index, was_moved = series.entry_index_of(row["entry_time"])
        except KeyError:
            fail("entry time is not in the price series")
            continue
        if was_moved:
            moved.append(_moved(row, series, entry_index))
        gap = abs(float(series.open[entry_index]) / float(row["entry_price"]) - 1.0)
        if gap > 1e-9:
            off.append((pid, gap))
        try:
            got = simulate_long_exit(series, entry_index, float(row["initial_stop"]), float(row["target"]),
                                     parameters, entry_price=float(row["entry_price"]))
        except ValueError as e:
            fail(f"simulator refused the entry: {e}")
            continue
        if got is None:
            fail("no exit before the price series ends")
            continue
        diff = abs(got.gross_r - expected_r)
        worst = max(worst, diff)
        problems = []
        if got.reason != expected_reason:
            problems.append(f"exit reason {got.reason} instead of {expected_reason}")
        if got.exit_time != pd.Timestamp(row["exit_time"]):
            problems.append(f"exit time {got.exit_time.isoformat()} instead of {expected_time}")
        if diff > tolerance:
            problems.append(f"gross R differs by {diff:.6g}")
        if problems:
            fail("; ".join(problems), got)
        else:
            out.append(ReplayRow(pid, True, "", expected_reason, got.reason, expected_time,
                                 got.exit_time.isoformat(), expected_r, got.gross_r))
    return ReplayReport(len(out), sum(1 for r in out if r.reproduced), tuple(out), worst, tolerance, tuple(off),
                        tuple(moved))


def _moved(row: Mapping[str, Any], series: PriceSeries, entry_index: int) -> Dict[str, Any]:
    return {"position_id": row.get("position_id"), "entry_time": pd.Timestamp(row["entry_time"]).isoformat(),
            "placed_at": series.times_ts[entry_index].isoformat()}


# ---------------------------------------------------------------------------
# Account: size, price and compound trades the way V1 does
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlacedTrade:
    entry_index: int
    stop: float
    result: ExitResult
    target: float = float("nan")
    entry_moved: bool = False  # the entry's decision time had no 15m candle (``PriceSeries.entry_index_of``)


@dataclass
class Account:
    trades: List[Dict[str, Any]]
    final_equity: float
    curve: Optional[np.ndarray] = None

    @property
    def mean_net_r(self) -> float:
        return float(np.mean([t["net_r"] for t in self.trades])) if self.trades else float("nan")


def mark_prices(series: PriceSeries) -> np.ndarray:
    """Prices at the account's marks: the open at each 4h decision time, then the last close."""
    return np.concatenate([series.open[series.decision_indices], [series.close[-1]]])


def run_account(trades: Sequence[PlacedTrade], series: PriceSeries, model: DexCostModel, multiplier: float,
                equity: float = START_EQUITY, parameters: SupplyDemandParameters = V1_DEFAULTS,
                curve: bool = False) -> Account:
    """Trades one after another from ``equity``: each is sized as V1 sizes it (1% risk, notional capped at 1x
    equity), charged through the B03 model at ``multiplier`` and compounded.

    ``net_r = gross_r - multiplier x round-trip cost fraction / stop distance`` (the trade log's formula), and the
    profit in dollars is the notional times the price move less the same cost. With ``curve`` the account is also
    marked to market at each decision time, costs taken at the exit, ending with a mark at the last close.
    Trades must not overlap. Raises ``LiquidityUnavailable`` when a trade cannot be priced.
    """
    if model.params.cost_multiplier != 1.0:
        raise ValueError("pass a model at multiplier 1; the multiplier argument scales the costs")
    ordered = sorted(trades, key=lambda t: t.entry_index)
    for a, b_ in zip(ordered, ordered[1:]):
        if b_.entry_index < a.result.exit_index:
            raise ValueError("trades overlap: one open position at a time")
    current = float(equity)
    log: List[Dict[str, Any]] = []
    for t in ordered:
        entry = float(series.open[t.entry_index])
        notional, capped = rules.position_notional(current, entry, t.stop, parameters)
        parts = rules.round_trip_costs(model, _py(series.times_ts[t.entry_index]), _py(t.result.exit_time),
                                       notional, t.result.reason in rules.FORCED_EXITS)
        distance = (entry - t.stop) / entry
        net = rules.net_r(t.result.gross_r, multiplier * parts["total"], distance)
        pnl = notional * ((t.result.exit_price / entry - 1.0) - multiplier * parts["total"])
        log.append({"entry_index": t.entry_index, "exit_index": t.result.exit_index, "notional": notional,
                    "capped": capped, "net_r": net, "pnl": pnl, "cost_fraction": parts["total"],
                    "equity_before": current})
        current += pnl
    marks = None
    if curve:
        idx = series.decision_indices
        marks = np.full(len(idx) + 1, float(equity))
        prices = series.open[idx]
        for t, row in zip(ordered, log):
            entry = float(series.open[t.entry_index])
            closed = idx >= t.result.exit_index
            held = (idx >= t.entry_index) & ~closed
            marks[:-1] += np.where(closed, row["pnl"], 0.0) + np.where(held, row["notional"] * (prices / entry - 1.0),
                                                                       0.0)
        marks[-1] = current
    return Account(log, current, marks)


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

def equity_metrics(values: Sequence[float], days: float) -> Dict[str, Optional[float]]:
    """Return, drawdown, Sharpe and Calmar of an equity curve marked every 4h (the strategy's decision cycle).

    - ``total_return``: last / first - 1.
    - ``max_drawdown``: the largest fall from a running peak, as a fraction of the peak (the first mark is a peak).
    - ``sharpe``: mean / sample standard deviation (ddof 1) of the per-mark returns, times
      ``sqrt(PERIODS_PER_YEAR)`` (6 marks a day, 365 days); risk-free rate 0. None with fewer than two returns or
      zero volatility.
    - ``annualised_return``: ``(last / first) ** (365 / days) - 1``, compounded; ``days`` is the span of the marks.
    - ``calmar``: annualised return / max drawdown; None when there is no drawdown.
    """
    v = np.asarray(values, dtype=float)
    out: Dict[str, Optional[float]] = {"total_return": float(v[-1] / v[0] - 1.0), "max_drawdown": 0.0,
                                       "sharpe": None, "annualised_return": None, "calmar": None,
                                       "marks": int(len(v))}
    if len(v) > 1:
        peak = np.maximum.accumulate(v)
        drawdown = float(((peak - v) / peak).max())
        out["max_drawdown"] = drawdown if drawdown > _NOISE else 0.0  # float noise on a flat curve is no drawdown
        r = v[1:] / v[:-1] - 1.0
        if len(r) >= 2 and r.std(ddof=1) > _NOISE:
            out["sharpe"] = float(r.mean() / r.std(ddof=1) * math.sqrt(PERIODS_PER_YEAR))
    if days > 0 and v[0] > 0 and v[-1] > 0:
        out["annualised_return"] = float((v[-1] / v[0]) ** (365.0 / days) - 1.0)
        if out["max_drawdown"] and out["max_drawdown"] > 0:
            out["calmar"] = out["annualised_return"] / out["max_drawdown"]
    return out


def percentile_rank(values: Sequence[float], x: float) -> float:
    """Share of ``values`` the figure ``x`` beats, in percent, a tie counting half."""
    v = np.asarray(values, dtype=float)
    return float(100.0 * ((v < x).sum() + 0.5 * (v == x).sum()) / len(v))


def mc_p_value(values: Sequence[float], x: float) -> float:
    """One-sided Monte Carlo p-value ``(1 + runs at least as good as x) / (N + 1)``: never zero."""
    v = np.asarray(values, dtype=float)
    return float((1 + (v >= x).sum()) / (len(v) + 1))


def distribution(values: Sequence[float]) -> Dict[str, float]:
    v = np.asarray(values, dtype=float)
    return {"mean": float(v.mean()), "median": float(np.median(v)), "std": float(v.std(ddof=1)) if len(v) > 1 else 0.0,
            "p05": float(np.percentile(v, 5)), "p50": float(np.percentile(v, 50)),
            "p95": float(np.percentile(v, 95)), "min": float(v.min()), "max": float(v.max())}


def ks_distance(a: Sequence[float], b: Sequence[float]) -> float:
    """Two-sample Kolmogorov-Smirnov distance: the largest gap between the two empirical distribution functions."""
    x, y = np.sort(np.asarray(a, dtype=float)), np.sort(np.asarray(b, dtype=float))
    both = np.concatenate([x, y])
    fx = np.searchsorted(x, both, side="right") / len(x)
    fy = np.searchsorted(y, both, side="right") / len(y)
    return float(np.abs(fx - fy).max())


# ---------------------------------------------------------------------------
# Buy and hold
# ---------------------------------------------------------------------------

def _first_priced_decision(series: PriceSeries, model: DexCostModel) -> int:
    for pos, i in enumerate(series.decision_indices):
        try:
            model.tvl_at(_py(series.times_ts[i]))
            return pos
        except LiquidityUnavailable:
            continue
    raise LiquidityUnavailable("no decision time in the series has usable pool liquidity")


def _constant_quantity(metrics: Dict[str, Any]) -> Dict[str, Any]:
    """Asset-terms buy-and-hold: the quantity held never changes, so its only moves are the two swap costs.
    Sharpe and Calmar of two steps and a flat line say nothing, so they are left undefined."""
    metrics = dict(metrics, sharpe=None, calmar=None)
    metrics["note"] = "quantity of the asset is constant between the two swaps; Sharpe and Calmar are undefined"
    return metrics


def buy_and_hold(series: PriceSeries, model: DexCostModel, equity: float = START_EQUITY,
                 multiplier: float = 1.0) -> Dict[str, Any]:
    """Buy the asset at the first decision time that has liquidity data, hold, sell at the last close.

    The entry and the exit are swaps through the cost model at ``multiplier`` (pool fee, price impact from TVL,
    gas), sized at the whole equity. Marked at each 4h decision time on the same marks as the strategy.

    - ``usd``: the account in dollars: ``equity`` becomes ``equity (1 - c_in) / price`` units, worth ``units x
      price`` at each mark, and ``units x last close x (1 - c_out)`` after the sale.
    - ``asset``: the same account counted in units of the asset (value / price): holding the asset leaves its
      quantity unchanged, so the only change is the two swap costs.
    """
    m = DexCostModel(dataclasses.replace(model.params, cost_multiplier=multiplier), model.liquidity)
    first = _first_priced_decision(series, model)
    idx = series.decision_indices[first:]
    p0 = float(series.open[idx[0]])
    c_in = m.swap_cost_fraction(_py(series.times_ts[idx[0]]), equity)
    units = equity * (1.0 - c_in) / p0
    value_end = units * float(series.close[-1])
    c_out = m.swap_cost_fraction(_py(series.end_time), value_end)
    usd = np.concatenate([[equity], units * series.open[idx[1:]], [value_end * (1.0 - c_out)]])
    prices = np.concatenate([series.open[idx], [series.close[-1]]])
    asset = usd / prices
    asset[0] = equity / p0
    days = float((series.end_time - series.times_ts[idx[0]]) / pd.Timedelta(days=1))
    return {"entry": {"time": series.times_ts[idx[0]].isoformat(), "price": p0, "cost_fraction": c_in},
            "exit": {"time": series.end_time.isoformat(), "price": float(series.close[-1]), "cost_fraction": c_out},
            "usd": equity_metrics(usd, days), "asset": _constant_quantity(equity_metrics(asset, days))}


# ---------------------------------------------------------------------------
# Random entry
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TradeSpec:
    """What a random trade takes from one of the strategy's trades."""
    stop_distance: float  # (entry - stop) / entry
    target_r: float  # (target - entry) / (entry - stop)


@dataclass
class RandomRun:
    placed: Tuple[PlacedTrade, ...]
    mean_net_r: Tuple[float, float, float]
    final_equity: Tuple[float, float, float]
    draws: Dict[str, int]
    mean_gross_r: float = float("nan")


def random_entry_run(seed, series: PriceSeries, model: DexCostModel, specs: Sequence[TradeSpec], n_trades: int,
                     parameters: SupplyDemandParameters = V1_DEFAULTS, max_draws: int = MAX_DRAWS,
                     equity: float = START_EQUITY) -> RandomRun:
    """One random version of a strategy run: ``n_trades`` long trades at random 4h decision times.

    Each trade takes the stop distance and target R of a strategy trade drawn with replacement from ``specs``,
    enters at the open of a uniformly drawn decision candle, and exits through ``simulate_long_exit`` (the same
    15m open checks, gap fills and breakeven at 2R). A draw is redrawn when the entry lies inside a trade already
    placed or the new trade would run into one (one position at a time; a new entry may follow the exit tick),
    when no exit comes before the series ends, and when the cost model has no liquidity sample at the entry or the
    exit. After ``max_draws`` failed draws for one trade the run stops with ``WindowTooCrowded``.
    """
    rng = np.random.default_rng(seed)
    decisions = series.decision_indices
    placed: List[PlacedTrade] = []
    spans: List[Tuple[int, int]] = []
    draws: Counter = Counter({"total": 0, "overlap": 0, "unresolved": 0, "unpriced": 0})
    for _ in range(n_trades):
        spec = specs[int(rng.integers(len(specs)))]
        for _attempt in range(max_draws):
            draws["total"] += 1
            i = int(decisions[int(rng.integers(len(decisions)))])
            if any(a <= i < e for a, e in spans):
                draws["overlap"] += 1
                continue
            entry = float(series.open[i])
            stop = entry * (1.0 - spec.stop_distance)
            target = entry + spec.target_r * (entry - stop)
            result = simulate_long_exit(series, i, stop, target, parameters)
            if result is None:
                draws["unresolved"] += 1
                continue
            if any(i < e and a < result.exit_index for a, e in spans):
                draws["overlap"] += 1
                continue
            try:
                model.tvl_at(_py(series.times_ts[i]))
                model.tvl_at(_py(result.exit_time))
            except LiquidityUnavailable:
                draws["unpriced"] += 1
                continue
            placed.append(PlacedTrade(i, stop, result, target))
            spans.append((i, result.exit_index))
            break
        else:
            raise WindowTooCrowded(f"could not place trade {len(placed) + 1} of {n_trades} in {max_draws} draws: "
                                   "the window cannot hold that many trades")
    placed.sort(key=lambda t: t.entry_index)
    means, finals = [], []
    for m in MULTIPLIERS:
        acct = run_account(placed, series, model, m, equity, parameters)
        means.append(acct.mean_net_r)
        finals.append(acct.final_equity)
    gross = float(np.mean([t.result.gross_r for t in placed])) if placed else float("nan")
    return RandomRun(tuple(placed), tuple(means), tuple(finals), dict(draws), gross)


# ---------------------------------------------------------------------------
# The comparison
# ---------------------------------------------------------------------------

def single_trade_holds(series: PriceSeries, specs: Sequence[TradeSpec], rng: np.random.Generator, draws: int,
                       parameters: SupplyDemandParameters = V1_DEFAULTS) -> List[float]:
    """Holding times (hours) of lone random trades, with no one-position rule: each draw is one spec and one decision
    time, kept when it exits before the series ends. It shows what the overlap redraw does to holding times."""
    out = []
    for _ in range(draws):
        spec = specs[int(rng.integers(len(specs)))]
        i = int(series.decision_indices[int(rng.integers(len(series.decision_indices)))])
        entry = float(series.open[i])
        stop = entry * (1.0 - spec.stop_distance)
        result = simulate_long_exit(series, i, stop, entry + spec.target_r * (entry - stop), parameters)
        if result is not None:
            out.append(result.hold / pd.Timedelta(hours=1))
    return out


def _is_blank(value) -> bool:
    return value is None or value == "" or (isinstance(value, float) and math.isnan(value))


def _placed_from_log(row: Mapping[str, Any], series: PriceSeries) -> PlacedTrade:
    """A logged trade as a placed trade, with the exit the framework run recorded (not re-simulated).

    The entry candle is the one whose open priced the framework's entry (``PriceSeries.entry_index_of``); the hold is
    measured from the logged entry time. The exit time must be a candle in the series (``index_of``)."""
    i, moved = series.entry_index_of(row["entry_time"])
    j = series.index_of(row["exit_time"])
    t = pd.Timestamp(row["exit_time"])
    result = ExitResult(j, t, float(row["exit_price"]), str(row["exit_reason"]), float(row["gross_r"]),
                        t - pd.Timestamp(row["entry_time"]), ())
    return PlacedTrade(i, float(row["initial_stop"]), result, float(row["target"]), moved)


def entries_moved(rows: Sequence[Mapping[str, Any]], placed: Sequence[PlacedTrade],
                  series: PriceSeries) -> Dict[str, Any]:
    """The placed trades whose entry ``PriceSeries.entry_index_of`` moved, counted and listed (``rows`` and ``placed``
    are in step)."""
    trades = [_moved(r, series, p.entry_index) for r, p in zip(rows, placed) if p.entry_moved]
    return {"count": len(trades), "trades": trades}


def _spec(row: Mapping[str, Any]) -> TradeSpec:
    entry, stop, target = float(row["entry_price"]), float(row["initial_stop"]), float(row["target"])
    return TradeSpec((entry - stop) / entry, (target - entry) / (entry - stop))


def _exposure(spans_hours: Sequence[float], window_days: float) -> float:
    return float(sum(spans_hours) / (window_days * 24.0))


def compare(rows: Sequence[Mapping[str, Any]], series: PriceSeries, model: DexCostModel, seeds: int = N_SEEDS,
            base_seed: int = BASE_SEED, parameters: SupplyDemandParameters = V1_DEFAULTS,
            equity: float = START_EQUITY, max_draws: int = MAX_DRAWS) -> Dict[str, Any]:
    """The strategy beside both baselines, from a trade log (rows with the log's column names).

    The strategy's figures are recomputed here by the same account that runs the random trades (same sizing,
    same cost model), so the two are like for like; the log's own mean net R is shown beside it. Open trades and
    trades the cost model could not price are left out, as the run summary leaves them out, and counted.
    """
    rows = [dict(r) for r in rows]
    closed = [r for r in rows if r["exit_reason"] != rules.EXIT_OPEN]
    priced = [r for r in closed if _is_blank(r.get("unpriced_reason"))]
    excluded = {"unpriced": len(closed) - len(priced), "open_at_end": len(rows) - len(closed)}
    if not priced:
        raise ValueError("the trade log holds no priced closed trade")
    replay = replay_exits(closed, series, parameters)
    strat_placed = [_placed_from_log(r, series) for r in priced]
    specs = [_spec(r) for r in priced]
    n = len(priced)
    window_days = series.window_days
    marks = mark_prices(series)
    days_all = float((series.end_time - series.times_ts[series.decision_indices[0]]) / pd.Timedelta(days=1))

    strat_usd, strat_asset, strat_mean, strat_ret, strat_exposure = {}, {}, {}, {}, None
    for key, m in zip(MULTIPLIER_KEYS, MULTIPLIERS):
        acct = run_account(strat_placed, series, model, m, equity, parameters, curve=True)
        strat_usd[key] = equity_metrics(acct.curve, days_all)
        strat_asset[key] = equity_metrics(acct.curve / marks, days_all)
        strat_mean[key] = acct.mean_net_r
        strat_ret[key] = acct.final_equity / equity - 1.0
    strat_gross = float(np.mean([p.result.gross_r for p in strat_placed]))
    holds_strategy = [p.result.hold / pd.Timedelta(hours=1) for p in strat_placed]
    strat_exposure = _exposure(holds_strategy, window_days)
    strat_mix = Counter(p.result.reason for p in strat_placed)
    logged = [float(r["net_r_1x"]) for r in priced if not _is_blank(r.get("net_r_1x"))]

    random_mean = {k: [] for k in MULTIPLIER_KEYS}
    random_ret = {k: [] for k in MULTIPLIER_KEYS}
    random_holds: List[float] = []
    random_mix: Counter = Counter()
    random_draws: Counter = Counter()
    random_exposure = []
    random_cost_r = []
    for i in range(seeds):
        run = random_entry_run([base_seed, i], series, model, specs, n, parameters, max_draws, equity)
        for key, mean_r, final in zip(MULTIPLIER_KEYS, run.mean_net_r, run.final_equity):
            random_mean[key].append(mean_r)
            random_ret[key].append(final / equity - 1.0)
        holds = [p.result.hold / pd.Timedelta(hours=1) for p in run.placed]
        random_holds += holds
        random_exposure.append(_exposure(holds, window_days))
        random_cost_r.append(run.mean_gross_r - run.mean_net_r[1])
        random_mix.update(p.result.reason for p in run.placed)
        random_draws.update(run.draws)

    mean_block, return_block = {}, {}
    for key in MULTIPLIER_KEYS:
        values = random_mean[key]
        pct = percentile_rank(values, strat_mean[key])
        p = pct / 100.0
        mean_block[key] = {**distribution(values), "strategy": strat_mean[key], "strategy_percentile": pct,
                           "p_value": mc_p_value(values, strat_mean[key]),
                           "mc_se_of_percentile": math.sqrt(p * (1 - p) / len(values)) * 100.0}
        return_block[key] = {**distribution(random_ret[key]), "strategy": strat_ret[key],
                             "strategy_percentile": percentile_rank(random_ret[key], strat_ret[key])}
    total_random = sum(random_mix.values())
    holding = {"strategy_median_hours": float(np.median(holds_strategy)),
               "random_median_hours": float(np.median(random_holds)),
               "strategy_mean_hours": float(np.mean(holds_strategy)),
               "random_mean_hours": float(np.mean(random_holds)),
               "random_p05_hours": float(np.percentile(random_holds, 5)),
               "random_p95_hours": float(np.percentile(random_holds, 95)),
               "ks_distance": ks_distance(holds_strategy, random_holds),
               "median_difference_hours": float(np.median(random_holds) - np.median(holds_strategy)),
               "ks_critical_5pct": float(1.36 / math.sqrt(len(holds_strategy)))}
    lone_rng = np.random.default_rng([base_seed, SINGLE_TRADE_STREAM])
    lone = single_trade_holds(series, specs, lone_rng, SINGLE_TRADE_DRAWS, parameters)
    holding["random_single_trade_median_hours"] = float(np.median(lone))
    holding["random_single_trade_mean_hours"] = float(np.mean(lone))
    holding["single_trade_draws"] = SINGLE_TRADE_DRAWS
    bh = {key: buy_and_hold(series, model, equity, m) for key, m in zip(MULTIPLIER_KEYS, MULTIPLIERS)}
    out = {
        "window": {"first_decision": series.times_ts[series.decision_indices[0]].isoformat(),
                   "end": series.end_time.isoformat(), "days": window_days,
                   "decision_times": int(len(series.decision_indices)), "candles": int(len(series))},
        "starting_equity": equity,
        "strategy": {"trades": n, "excluded": excluded, "mean_gross_r": float(np.mean([p.result.gross_r
                                                                                       for p in strat_placed])),
                     "mean_net_r": strat_mean, "logged_mean_net_r_1x": float(np.mean(logged)) if logged else None,
                     "total_return": strat_ret, "usd": strat_usd, "asset": strat_asset,
                     "exit_mix": dict(strat_mix), "exposure": strat_exposure,
                     "entries_moved": entries_moved(priced, strat_placed, series)},
        "random_entry": {
            "seeds": seeds, "base_seed": base_seed, "trades_per_seed": n, "resampling_pool_size": len(specs),
            "mean_net_r": mean_block, "total_return": return_block, "holding_time": holding,
            "exit_mix": {k: v / total_random for k, v in sorted(random_mix.items())},
            "exposure": {"strategy": strat_exposure, "random_mean": float(np.mean(random_exposure))},
            "cost_r_per_trade_1x": {"strategy": float(strat_gross - strat_mean["1x"]),
                                    "random_mean": float(np.mean(random_cost_r))},
            "draws": {"trades_placed": total_random, **{k: int(v) for k, v in sorted(random_draws.items())}},
            "passes_p95": bool(strat_mean["1x"] > mean_block["1x"]["p95"]),
        },
        "buy_and_hold": {"usd": {k: v["usd"] for k, v in bh.items()}, "asset": {k: v["asset"] for k, v in bh.items()},
                         "entry": bh["1x"]["entry"], "exit": bh["1x"]["exit"],
                         "costs": {k: {"entry_fraction": v["entry"]["cost_fraction"],
                                       "exit_fraction": v["exit"]["cost_fraction"]} for k, v in bh.items()}},
        "replay": replay.to_dict(),
        "limits": list(LIMITS),
    }
    out["warnings"] = _warnings(out, series)
    return _clean(out)


def _warnings(out: Dict[str, Any], series: PriceSeries) -> List[str]:
    w = []
    n = out["strategy"]["trades"]
    d = out["random_entry"]["mean_net_r"]["1x"]
    if n < 100:
        w.append(f"{n} trades, below the gate's 100: with this few the random-entry mean net R spans "
                 f"{d['p05']:.2f} to {d['p95']:.2f} R (5th to 95th percentile).")
    if n < 30:
        w.append(f"Fewer than 30 trades ({n}): the strategy's own mean net R is a weak estimate.")
    if out["strategy"]["excluded"]["unpriced"] or out["strategy"]["excluded"]["open_at_end"]:
        w.append(f"Left out of every figure: {out['strategy']['excluded']}.")
    moved = out["strategy"]["entries_moved"]["count"]
    if moved:
        w.append(f"{moved} entries were at a decision time with no 15m candle; each is placed on the first candle "
                 "after it in the same 4h candle; see strategy.entries_moved.")
    r = out["replay"]
    if r["reproduced"] != r["total"]:
        w.append(f"The replay reproduced {r['reproduced']} of {r['total']} logged exits; see replay.not_reproduced.")
    h = out["random_entry"]["holding_time"]
    if h["ks_distance"] > 0.25:
        w.append(f"Holding times differ (KS distance {h['ks_distance']:.2f}; median {h['strategy_median_hours']:.0f} h "
                 f"for the strategy, {h['random_median_hours']:.0f} h random).")
    c_in = out["buy_and_hold"]["costs"]["1x"]["entry_fraction"]
    if c_in > 0.01:
        w.append(f"Buy-and-hold pays {c_in * 100:.1f}% to enter at 1x costs (the cost pool was thin at the window "
                 "start); the 0x rows show it with no costs.")
    entry = pd.Timestamp(out["buy_and_hold"]["entry"]["time"])
    if entry != series.times_ts[series.decision_indices[0]]:
        w.append(f"Buy-and-hold starts at {entry.isoformat()}, the first decision time with pool liquidity data.")
    return w


def _clean(value):
    """JSON-safe copy: numpy scalars to Python, NaN and infinity to None."""
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, (np.floating, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    return value
