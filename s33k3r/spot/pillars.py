"""The four confluence pillars as exact, testable rules.

Every check works on closed candles only (a forming bar can still change), returns pass/fail with a
plain reason, and, when it fails, the one price or event that would make it pass later.

1. HTF trend    1H market structure (higher highs + higher lows, or lower highs + lower lows), 4H not
                against it, and price on the right side of the 1H 50 EMA or the 4H 200 EMA.
2. Location     price within half a 15m ATR of a liquidity level on the right side: prior UTC day
                high/low, today's VWAP, or a 15m / 1H swing shelf. Anywhere else is no man's land.
3. Momentum     on closed 5m candles: a close breaking the last 5m swing (or a volume-expansion candle
                in the trade's direction), without RSI(14) overextended (>75 for longs, <25 for shorts).
4. R:R & exec   stop beyond structure plus an ATR buffer, at least 1 × 15m ATR from entry; reward to the
                first major opposing level (prior day high/low, VWAP, 1H / 4H swing) ≥ 2R; exchanges agree on price; data fresh; macro calendar cleared.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from ..indicators import ema, rsi, vwap
from ..setups import _pivots

PIVOT = 3                 # swing = highest/lowest of 3 bars either side (same as setups.py)
LOCATION_ATR = 0.5        # how close to a level counts as "at" it, in 15m ATRs
STOP_BUFFER_ATR = 0.5     # stop sits this many 15m ATRs beyond the structure level
MIN_STOP_ATR = 1.0        # and at least this many 15m ATRs from entry (outside normal noise)
VOL_EXPANSION = 1.5       # breakout-candle volume vs the 20-bar average
RSI_LONG_MAX, RSI_SHORT_MIN = 75.0, 25.0
MAX_SPREAD_PCT = 0.10     # max gap between exchanges, % of price
MAX_DATA_AGE = 15 * 60    # newest 5m candle must have closed within this many seconds
TP1_R = 1.5               # first target, in R
# targets and R:R use major levels only; minor 15m swings count for location, not as the "first major opposing level"
MAJOR_LEVELS = {"prior day high", "prior day low", "VWAP", "1H swing high", "1H swing low", "4H swing high", "4H swing low"}


@dataclass
class Pillar:
    name: str
    passed: bool
    reason: str
    wait_for: str = ""                    # what would make it pass, when it fails
    data: dict = field(default_factory=dict)


# ---------------------------------------------------------------- building blocks
def closed(bars: list[dict], tf: int, now: float) -> list[dict]:
    """Drop the last bar if it hasn't closed yet."""
    return bars[:-1] if bars and bars[-1]["t"] + tf > now else list(bars)


def atr(bars: list[dict], n: int = 14) -> float | None:
    """Wilder's Average True Range."""
    if len(bars) < n + 1:
        return None
    trs = [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(bars, bars[1:])]
    v = sum(trs[:n]) / n
    for tr in trs[n:]:
        v = (v * (n - 1) + tr) / n
    return v


def swings(bars: list[dict]) -> tuple[list[float], list[float]]:
    """Confirmed swing high and low prices, oldest first."""
    his, los = _pivots(bars, PIVOT, PIVOT)
    return _dedupe(his, max), _dedupe(los, min)


def _dedupe(piv: list[tuple[int, float]], pick) -> list[float]:
    """Equal highs/lows on neighbouring bars count as one swing (keep the more extreme price)."""
    out: list[list] = []
    for i, p in piv:
        if out and i - out[-1][0] <= PIVOT:
            out[-1] = [i, pick(out[-1][1], p)]
        else:
            out.append([i, p])
    return [p for _, p in out]


def structure(bars: list[dict]) -> tuple[str, dict]:
    """"up" (higher high + higher low), "down" (lower high + lower low) or "range", from the last two swings."""
    his, los = swings(bars)
    info = {"highs": his[-2:], "lows": los[-2:]}
    if len(his) < 2 or len(los) < 2:
        return "range", info
    if his[-1] > his[-2] and los[-1] > los[-2]:
        return "up", info
    if his[-1] < his[-2] and los[-1] < los[-2]:
        return "down", info
    return "range", info


def levels(m15: list[dict], h1: list[dict], h4: list[dict], now: float) -> list[tuple[float, str]]:
    """Liquidity levels: prior UTC day high/low, today's VWAP, 15m / 1H / 4H swing shelves."""
    out: list[tuple[float, str]] = []
    day = now // 86400 * 86400
    prev = [b for b in m15 if day - 86400 <= b["t"] < day]
    if prev:
        out += [(max(b["h"] for b in prev), "prior day high"), (min(b["l"] for b in prev), "prior day low")]
    v = vwap(m15, day)
    if v:
        out.append((v, "VWAP"))
    for bars, tf, keep in ((m15, "15m", 96), (h1, "1H", 120), (h4, "4H", 90)):
        his, los = swings(bars[-keep:])
        out += [(p, f"{tf} swing high") for p in his[-4:]] + [(p, f"{tf} swing low") for p in los[-4:]]
    return out


def _side(direction: str) -> int:
    return 1 if direction == "long" else -1


# ---------------------------------------------------------------------- pillars
def htf_context(h1: list[dict], h4: list[dict]) -> dict:
    """The price-independent part of the HTF rule (structures and EMAs). Changes once an hour, so a backtest
    can work it out once per hour and reuse it."""
    s1, i1 = structure(h1)
    s4, _ = structure(h4)
    c1 = [b["c"] for b in h1]
    c4 = [b["c"] for b in h4]
    return {"s1": s1, "i1": i1, "s4": s4, "e50": ema(c1, 50)[-1] if len(c1) >= 50 else None,
            "e200": ema(c4, 200)[-1] if len(c4) >= 200 else None}


def htf_trend(h1: list[dict], h4: list[dict], price: float) -> Pillar:
    return htf_from(htf_context(h1, h4), price)


def htf_from(ctx: dict, price: float) -> Pillar:
    s1, i1, s4, e50, e200 = ctx["s1"], ctx["i1"], ctx["s4"], ctx["e50"], ctx["e200"]
    data = {"structure_1h": s1, "structure_4h": s4, "ema50_1h": e50, "ema200_4h": e200, "direction": None}
    if s1 == "range":
        hi, lo = (i1["highs"] or [None])[-1], (i1["lows"] or [None])[-1]
        wait = (f"1H close above ${hi:,.0f} or below ${lo:,.0f} to set a clear trend" if hi and lo
                else "a clear 1H swing structure")
        return Pillar("HTF Trend (1H/4H)", False, f"1H structure is a range (4H: {s4})", wait, data)
    direction = "long" if s1 == "up" else "short"
    data["direction"] = direction
    word = "higher highs/lows" if direction == "long" else "lower highs/lows"
    against = "down" if direction == "long" else "up"
    if s4 == against:
        return Pillar("HTF Trend (1H/4H)", False, f"1H {word} but 4H trend is {s4}: fighting the higher timeframe",
                      f"4H structure turning {s1} or flat", data)
    k = _side(direction)
    ok = [name for name, e in (("1H 50 EMA", e50), ("4H 200 EMA", e200)) if e and (price - e) * k > 0]
    if not ok:
        ref = e50 or e200
        side = "above" if direction == "long" else "below"
        return Pillar("HTF Trend (1H/4H)", False, f"1H {word} but price is on the wrong side of the 50/200 EMA",
                      f"1H close {side} the 50 EMA (${ref:,.0f})" if ref else "enough history for the EMAs", data)
    return Pillar("HTF Trend (1H/4H)", True, f"1H {word}, 4H {s4}, price {'above' if k > 0 else 'below'} "
                  + " and ".join(ok), data=data)


def key_location(direction: str, price: float, lvls: list[tuple[float, str]], atr15: float) -> Pillar:
    """Long: price sitting on support just below or at it. Short: just under resistance."""
    k = _side(direction)
    tol = LOCATION_ATR * atr15
    near = [(p, n) for p, n in lvls if abs(price - p) <= tol and (price - p) * k >= -0.25 * tol]
    data = {"tolerance": tol}
    if near:
        p, n = min(near, key=lambda x: abs(price - x[0]))
        data["level"], data["level_name"] = p, n
        return Pillar("Key Location", True, f"at {n} ${p:,.0f} (within {tol:,.0f}, ½ ATR)", data=data)
    behind = [(p, n) for p, n in lvls if (price - p) * k > 0]           # support below a long / resistance above a short
    if behind:
        p, n = min(behind, key=lambda x: abs(price - x[0]))
        data["next_level"] = p
        what = "pullback" if k > 0 else "rally"
        return Pillar("Key Location", False, f"no man's land: nearest {n} ${p:,.0f} is {abs(price - p):,.0f} away",
                      f"{what} to {n} ${p:,.0f}", data)
    return Pillar("Key Location", False, "no clear level on the right side", "a clean support/resistance shelf", data)


def momentum(direction: str, m5: list[dict]) -> Pillar:
    k = _side(direction)
    if len(m5) < 30:
        return Pillar("Momentum & Volatility", False, "not enough 5m candles", "more data")
    his, los = _pivots(m5, PIVOT, PIVOT)
    n = len(m5)
    pivots = his if k > 0 else los
    known = [p for i, p in pivots if i + PIVOT < n - 3]         # swing confirmed before the last 3 candles
    level = known[-1] if known else None
    broke = level is not None and any(
        (m5[j]["c"] - level) * k > 0 and (m5[j - 1]["c"] - level) * k <= 0 for j in range(n - 3, n)
    ) and (m5[-1]["c"] - level) * k > 0
    last = m5[-1]
    avg_v = statistics.fmean(b["v"] for b in m5[-21:-1])
    expansion = avg_v > 0 and last["v"] >= VOL_EXPANSION * avg_v and (last["c"] - last["o"]) * k > 0
    r = rsi([b["c"] for b in m5[-100:]])
    data = {"break_level": level, "broke": broke, "vol_expansion": expansion, "rsi_5m": r, "atr_5m": atr(m5)}
    if r is not None and ((k > 0 and r > RSI_LONG_MAX) or (k < 0 and r < RSI_SHORT_MIN)):
        lim = RSI_LONG_MAX if k > 0 else RSI_SHORT_MIN
        return Pillar("Momentum & Volatility", False, f"5m RSI {r:.0f} is overextended",
                      f"RSI back {'under' if k > 0 else 'over'} {lim:.0f} on a pullback", data)
    if broke or expansion:
        why = []
        if broke:
            why.append(f"5m close broke swing ${level:,.0f}")
        if expansion:
            why.append(f"volume {last['v'] / avg_v:.1f}× average")
        return Pillar("Momentum & Volatility", True, ", ".join(why) + (f", RSI {r:.0f}" if r is not None else ""),
                      data=data)
    word = "above" if k > 0 else "below"
    return Pillar("Momentum & Volatility", False, "no 5m structure break or volume expansion yet",
                  f"5m close {word} ${level:,.0f}" if level else "a 5m break of structure", data)


def plan(direction: str, price: float, location_level: float | None, m5: list[dict],
         lvls: list[tuple[float, str]], atr15: float) -> dict:
    """Entry, stop (structure + ATR buffer, at least 1 ATR away), first opposing level, TP1 and R:R."""
    k = _side(direction)
    _, los = _pivots(m5, PIVOT, PIVOT)
    his, _ = _pivots(m5, PIVOT, PIVOT)
    recent = [p for _, p in (los if k > 0 else his) if (price - p) * k > 0][-1:]
    anchors = [x for x in [location_level, *recent] if x is not None and (price - x) * k > 0]
    base = (min(anchors) if k > 0 else max(anchors)) if anchors else price
    stop = base - k * STOP_BUFFER_ATR * atr15
    if abs(price - stop) < MIN_STOP_ATR * atr15:
        stop = price - k * MIN_STOP_ATR * atr15
    risk = abs(price - stop)
    ahead = [(p, n) for p, n in lvls if (p - price) * k > 0.25 * atr15 and n in MAJOR_LEVELS]
    target = min(ahead, key=lambda x: abs(x[0] - price)) if ahead else None
    rr = abs(target[0] - price) / risk if target else None
    return {"entry": price, "stop": stop, "risk": risk, "target": target[0] if target else None,
            "target_name": target[1] if target else None, "rr": rr, "tp1": price + k * TP1_R * risk}


def execution(direction: str, p: dict, quotes: dict[str, float], data_age: float, news_clear: bool,
              min_rr: float) -> Pillar:
    k = _side(direction)
    spread = (max(quotes.values()) - min(quotes.values())) / statistics.median(quotes.values()) * 100 \
        if len(quotes) >= 2 else None
    data = {**p, "spread_pct": spread, "data_age": data_age}
    if p["target"] is None:
        return Pillar("R:R & Execution Sanity", False, "no opposing level found to measure R:R",
                      "a clear opposing level for the target", data)
    if p["rr"] < min_rr:
        # entry where reward/risk reaches min_rr with the same stop and target: (T - E) = rr·(E - S)
        better = (p["target"] + min_rr * p["stop"]) / (1 + min_rr)
        return Pillar("R:R & Execution Sanity", False,
                      f"R:R {p['rr']:.2f} to {p['target_name']} ${p['target']:,.0f} (needs {min_rr:g})",
                      f"entry {'at or below' if k > 0 else 'at or above'} ${better:,.0f}", data)
    if spread is None:
        return Pillar("R:R & Execution Sanity", False, "fewer than 2 exchanges answered", "exchange quotes back", data)
    if spread > MAX_SPREAD_PCT:
        return Pillar("R:R & Execution Sanity", False, f"exchanges disagree by {spread:.2f}% (abnormal)",
                      f"spread back under {MAX_SPREAD_PCT}%", data)
    if data_age > MAX_DATA_AGE:
        return Pillar("R:R & Execution Sanity", False, f"price data is {data_age / 60:.0f} min old", "fresh data", data)
    if not news_clear:
        return Pillar("R:R & Execution Sanity", False,
                      f"R:R {p['rr']:.2f} OK, but macro calendar not confirmed clear",
                      "confirm no CPI/FOMC/NFP etc. in the next hour (re-run with --news-clear)", data)
    return Pillar("R:R & Execution Sanity", True,
                  f"R:R {p['rr']:.2f} to {p['target_name']} ${p['target']:,.0f}, spread {spread:.3f}%, news clear",
                  data=data)
