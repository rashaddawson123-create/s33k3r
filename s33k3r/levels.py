"""Support and resistance levels for the chart.

A level is a price where the market turned around at least twice recently:
  1. find swing highs and lows on FINISHED candles (a swing needs `wing` calmer bars on both sides,
     so a level can only appear after the turn is confirmed: no peeking ahead);
  2. group swings that sit at nearly the same price (the tolerance follows how jumpy the market is);
  3. count separate visits, not bars, and keep groups with 2+ visits.
Above the price it is resistance, below it is support. A broken resistance therefore becomes support.

If a side has no such level, the highest high / lowest low of the lookback is shown instead, marked
kind="extreme" so the dashboard can say it's only an edge of the range, not a tested level.

CONTEXT ONLY. The full-year backtest of trading S/R breaks and bounces lost money after fees
(-2.1 and -1.8 cents a contract), so nothing here feeds a signal or a grade.
"""
from __future__ import annotations

from statistics import median


def _tolerance(bars: list[dict], price: float) -> float:
    """How close two turns must be to count as the same level: ~1 typical bar's range."""
    ranges = [b["h"] - b["l"] for b in bars[-60:]]
    return max(median(ranges) if ranges else 0.0, price * 0.0001)


def swings(bars: list[dict], wing: int = 4) -> list[tuple[int, float]]:
    """(bar index, price) of each confirmed swing high and low. Flat stretches are not swings."""
    out = []
    for i in range(wing, len(bars) - wing):
        around = bars[i - wing:i] + bars[i + 1:i + wing + 1]
        h, lo = bars[i]["h"], bars[i]["l"]
        if h >= max(b["h"] for b in around) and h > min(b["h"] for b in around):
            out.append((i, h))
        if lo <= min(b["l"] for b in around) and lo < max(b["l"] for b in around):
            out.append((i, lo))
    return out


def find_levels(bars: list[dict], spot: float | None, period: int = 60, wing: int = 4,
                per_side: int = 2, min_touches: int = 2) -> list[dict]:
    """Nearest levels around `spot`, highest price first. `bars` = candles oldest first; the last one
    is still forming and is ignored."""
    done = bars[:-1]
    if not spot or len(done) < wing * 2 + 1:
        return []
    tol = _tolerance(done, spot)

    groups: list[list[tuple[int, float]]] = []
    for i, p in sorted(swings(done, wing), key=lambda s: s[1]):
        if groups and p - groups[-1][0][1] <= tol:      # measured from the group's floor, so it can't creep
            groups[-1].append((i, p))
        else:
            groups.append([(i, p)])

    found = []
    for g in groups:
        visits, last = 0, None
        for i in sorted(i for i, _ in g):
            if last is None or i - last > wing:         # turns right next to each other = one visit
                visits += 1
            last = i
        if visits < min_touches:
            continue
        prices = [p for _, p in g]
        mid = sum(prices) / len(prices)
        half = min(max((max(prices) - min(prices)) / 2, tol / 6), tol / 3)
        found.append({"price": mid, "low": mid - half, "high": mid + half, "touches": visits,
                      "last_ts": done[last]["t"] + period, "kind": "level"})

    # two levels nearly on top of each other are one level: keep the one with more visits
    kept: list[dict] = []
    for x in sorted(found, key=lambda x: (-x["touches"], -x["last_ts"])):
        if all(abs(x["price"] - k["price"]) >= 1.5 * tol for k in kept):
            kept.append(x)
    found = kept

    out = []
    for side in ("resistance", "support"):
        up = side == "resistance"
        mine = sorted((x for x in found if (x["price"] > spot) == up), key=lambda x: abs(x["price"] - spot))
        if not mine:
            ext = max(b["h"] for b in done) if up else min(b["l"] for b in done)
            if (ext > spot) == up and ext != spot:
                at = max(b["t"] for b in done if (b["h"] if up else b["l"]) == ext)
                mine = [{"price": ext, "low": ext - tol / 6, "high": ext + tol / 6, "touches": 1,
                         "last_ts": at + period, "kind": "extreme"}]
        for n, x in enumerate(mine[:per_side], 1):
            out.append({**x, "side": side, "name": f"{'R' if up else 'S'}{n}",
                        "testing": x["low"] - tol / 6 <= spot <= x["high"] + tol / 6})
    return sorted(out, key=lambda x: -x["price"])


def shift(levels: list[dict], by: float) -> list[dict]:
    """Move levels by the gap between the exchange the candles come from and the price on the chart."""
    return [{**x, **{k: x[k] + by for k in ("price", "low", "high")}} for x in levels]
