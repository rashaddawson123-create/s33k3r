"""The four Kalshi pillars as exact, testable rules. Each returns pass/fail, a plain reason and, when it
fails, the one price or event that would make it pass.

The side is set by where price sits against the strike: at or above → YES, below → NO.

1. HTF trend      the spot engine's 1H/4H rule (structure, 4H not against it, right side of the 1H 50 EMA
                  or 4H 200 EMA) must point the same way as the side. A range backs neither side.
2. Strike buffer  price at least 1 × the 1-minute ATR away from the strike on the side's side. Closer
                  than that is no man's land: one normal minute of noise can flip the result.
3. Momentum       on closed 1m candles: the last 5 minutes moved at least ½ × 1m ATR away from the strike,
                  the last minute gave back no more than half of that, and 1m RSI(14) isn't extreme.
4. Edge & sanity  engine chance − Kalshi ask − fee ≥ 3¢ per contract; ask ≤ 90¢; 1–14 minutes left;
                  at least 1 contract fits the budget; exchanges agree; data fresh; no scheduled release or
                  volatility jump (news.py); macro news cleared by you.
"""
from __future__ import annotations

import statistics

from ..indicators import rsi
from ..spot import pillars as SP
from ..spot.pillars import Pillar

STRIKE_BUFFER_ATR = 1.0
PUSH_ATR = 0.5
GIVEBACK = 0.5
RSI_HIGH, RSI_LOW = 80.0, 20.0
MIN_EDGE = 0.03           # $ per contract after fees
MAX_PRICE = 0.90          # above this you risk 90¢+ to win 10¢ or less: one model miss wipes out many wins
MIN_SECS_LEFT = 60        # time to place the order by hand
MAX_SECS_LEFT = 840       # skip the first minute: the strike is still settling and odds are thin
MAX_SPREAD_PCT = 0.10
MAX_DATA_AGE = 180        # newest closed 1m candle must have closed within this many seconds

NAMES = ("HTF Trend (1H/4H)", "Strike Buffer", "Momentum (1–5m)", "Edge & Execution Sanity")


def _k(side: str) -> int:
    return 1 if side == "yes" else -1


def htf(side: str, h1: list[dict], h4: list[dict], price: float, ctx: dict | None = None) -> Pillar:
    """`ctx` = a precomputed `spot.pillars.htf_context` (the backtest passes one per hour)."""
    base = SP.htf_from(ctx, price) if ctx is not None else SP.htf_trend(h1, h4, price)
    trend = base.data.get("direction")
    want = "long" if side == "yes" else "short"
    if not base.passed:
        return Pillar(NAMES[0], False, base.reason, base.wait_for, base.data)
    if trend != want:
        word = "up" if trend == "long" else "down"
        return Pillar(NAMES[0], False, f"HTF trend is {word} but price is on the {side.upper()} side of the strike: "
                      f"buying {side.upper()} fights the trend",
                      f"price crossing to the {'YES' if trend == 'long' else 'NO'} side of the strike", base.data)
    return Pillar(NAMES[0], True, f"{base.reason}: backs {side.upper()}", data=base.data)


def strike_buffer(side: str, price: float, strike: float | None, atr1: float | None) -> Pillar:
    if not strike:
        return Pillar(NAMES[1], False, "Kalshi hasn't published this window's strike yet", "the strike to post")
    if not atr1:
        return Pillar(NAMES[1], False, "not enough 1m candles for the ATR", "more data")
    k = _k(side)
    buf, need = (price - strike) * k, STRIKE_BUFFER_ATR * atr1
    data = {"buffer": buf, "need": need, "atr_1m": atr1, "strike": strike}
    word = "above" if k > 0 else "below"
    if buf >= need:
        return Pillar(NAMES[1], True, f"${buf:,.0f} {word} the ${strike:,.2f} strike ({buf / atr1:.1f}× the "
                      f"1m ATR of ${atr1:,.0f})", data=data)
    return Pillar(NAMES[1], False, f"no man's land: only ${abs(price - strike):,.0f} from the ${strike:,.2f} strike "
                  f"(needs ${need:,.0f}, 1 × 1m ATR)",
                  f"{'at or above' if k > 0 else 'at or below'} ${strike + k * need:,.0f}", data)


def momentum(side: str, m1: list[dict], atr1: float | None) -> Pillar:
    if len(m1) < 20 or not atr1:
        return Pillar(NAMES[2], False, "not enough 1m candles", "more data")
    k = _k(side)
    c = [b["c"] for b in m1]
    move5, move1 = (c[-1] - c[-6]) * k, (c[-1] - c[-2]) * k
    r = rsi(c[-100:])
    data = {"move_5m": move5, "move_1m": move1, "rsi_1m": r, "need": PUSH_ATR * atr1}
    away = "up" if k > 0 else "down"           # away from the strike
    if r is not None and ((k > 0 and r > RSI_HIGH) or (k < 0 and r < RSI_LOW)):
        return Pillar(NAMES[2], False, f"1m RSI {r:.0f} is overextended: a snap-back toward the strike is likely",
                      f"1m RSI back {'under' if k > 0 else 'over'} {RSI_HIGH if k > 0 else RSI_LOW:.0f}", data)
    if move5 < PUSH_ATR * atr1:
        return Pillar(NAMES[2], False, f"5m move {'+' if move5 >= 0 else '−'}${abs(move5):,.0f} away from the strike "
                      f"(needs +${PUSH_ATR * atr1:,.0f}, ½ × 1m ATR)",
                      f"a 1m close {'above' if k > 0 else 'below'} ${c[-6] + k * PUSH_ATR * atr1:,.0f}", data)
    if move1 < -GIVEBACK * move5:
        return Pillar(NAMES[2], False, f"last minute gave back ${-move1:,.0f} of the ${move5:,.0f} push: "
                      "momentum is turning toward the strike", "a 1m candle closing away from the strike again", data)
    why = f"5m push ${move5:,.0f} {away}, last 1m {move1:+,.0f}"
    return Pillar(NAMES[2], True, why + (f", RSI {r:.0f}" if r is not None else ""), data=data)


def edge(side: str, prob_win: float, ask: float | None, size: dict, edge_val: float | None, secs_left: float,
         quotes: dict[str, float], data_age: float, news_clear: bool, news_block: str | None = None,
         min_edge: float = MIN_EDGE) -> Pillar:
    spread = (max(quotes.values()) - min(quotes.values())) / statistics.median(quotes.values()) * 100 \
        if len(quotes) >= 2 else None
    data = {"prob_win": prob_win, "ask": ask, "edge": edge_val, "spread_pct": spread, "data_age": data_age}
    S = side.upper()
    if ask is None:
        return Pillar(NAMES[3], False, f"nobody is selling {S} right now", f"a {S} ask on Kalshi", data)
    need_ask = prob_win - min_edge - 0.02          # rough: fee on one contract is ≤ 2¢
    if edge_val is None or edge_val < min_edge:
        return Pillar(NAMES[3], False, f"no edge: engine {prob_win:.0%} vs Kalshi {S} {ask * 100:.0f}¢ "
                      f"→ {(edge_val or 0) * 100:+.1f}¢ after fees (needs +{min_edge * 100:.0f}¢)",
                      f"{S} ask at or under {max(need_ask, 0.01) * 100:.0f}¢" if need_ask > 0.01 else "a bigger move away from the strike",
                      data)
    if ask > MAX_PRICE:
        return Pillar(NAMES[3], False, f"{S} costs {ask * 100:.0f}¢ to win {100 - ask * 100:.0f}¢: payoff too thin",
                      f"{S} at or under {MAX_PRICE * 100:.0f}¢", data)
    if secs_left < MIN_SECS_LEFT:
        return Pillar(NAMES[3], False, f"only {secs_left:.0f}s left in the window", "the next window", data)
    if secs_left > MAX_SECS_LEFT:
        return Pillar(NAMES[3], False, "window just opened: odds and strike still settling",
                      f"{(secs_left - MAX_SECS_LEFT):.0f}s from now", data)
    if size["contracts"] < 1:
        return Pillar(NAMES[3], False, "budget doesn't cover one contract", "a lower price", data)
    if spread is None:
        return Pillar(NAMES[3], False, "fewer than 2 exchanges answered", "exchange quotes back", data)
    if spread > MAX_SPREAD_PCT:
        return Pillar(NAMES[3], False, f"exchanges disagree by {spread:.2f}% (abnormal)",
                      f"spread back under {MAX_SPREAD_PCT}%", data)
    if data_age > MAX_DATA_AGE:
        return Pillar(NAMES[3], False, f"price data is {data_age / 60:.0f} min old", "fresh data", data)
    if news_block:
        return Pillar(NAMES[3], False, f"skipped: {news_block}", "the next window after it", data)
    if not news_clear:
        return Pillar(NAMES[3], False, f"edge +{edge_val * 100:.1f}¢ OK, but macro calendar not confirmed clear",
                      "confirm no CPI/FOMC/NFP etc. before this window closes (tick the news box / --news-clear)", data)
    return Pillar(NAMES[3], True, f"engine {prob_win:.0%} vs {S} {ask * 100:.0f}¢ → edge +{edge_val * 100:.1f}¢ "
                  f"after fees, {secs_left / 60:.1f} min left, spread {spread:.3f}%, news clear", data=data)
