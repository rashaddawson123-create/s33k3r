"""Candles for the Charts page, from 1 second up to 1 day.

The second-by-second candles are built from Coinbase's own list of trades (public, no key). Nobody needs them
while no chart is open, so the trades are only read while a dashboard is looking; the rest of the time the bot's
regular 2-second price readings keep the line going, so a chart never opens empty. Charts only: no signal,
grade or Proof number uses these.
"""
from __future__ import annotations

import time

from . import config
from .feeds import parse_ts

SECOND_TFS = (1, 5, 10, 15, 30)
MINUTE_TFS = (60, 300, 900, 3600, 14400, 86400)
TFS = SECOND_TFS + MINUTE_TFS
KEEP_SECS = 3 * 3600
SHOW = 600                # most candles sent for one chart
FILL_GAP = 180            # quiet seconds with no trade are drawn flat; a longer hole means "not recorded"
WATCH_SECS = 45           # a chart that hasn't asked for this long is closed


def roll(bars: list[dict], tf: int) -> list[dict]:
    """Join small candles into bigger ones."""
    out: list[dict] = []
    for b in bars:
        t = int(b["t"] // tf * tf)
        if out and out[-1]["t"] == t:
            o = out[-1]
            o["h"], o["l"], o["c"], o["v"] = max(o["h"], b["h"]), min(o["l"], b["l"]), b["c"], o["v"] + b["v"]
        else:
            out.append({**b, "t": t})
    return out


def parse_coinbase_trades(rows: list[dict]) -> list[dict]:
    """Coinbase trades, oldest first: [{id, ts, price, size}]."""
    out = []
    for r in rows or []:
        try:
            out.append({"id": int(r["trade_id"]), "ts": parse_ts(r["time"]), "price": float(r["price"]),
                        "size": float(r["size"])})
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda t: t["id"])


class SecondBars:
    """One coin's 1-second candles, kept in memory for the last few hours."""

    def __init__(self) -> None:
        self.by_sec: dict[int, dict] = {}
        self.real: set[int] = set()        # seconds built from real trades (readings never overwrite these)
        self.last_id = 0
        self.asked = 0.0                   # when a chart last wanted this coin

    def watched(self, now: float | None = None) -> bool:
        return (now or time.time()) - self.asked < WATCH_SECS

    def add_trades(self, trades: list[dict]) -> int:
        new = [t for t in trades if t["id"] > self.last_id and t["ts"]]
        for t in new:
            s, p = int(t["ts"]), t["price"]
            b = self.by_sec.get(s)
            if b is None or s not in self.real:
                self.by_sec[s] = {"t": s, "o": p, "h": p, "l": p, "c": p, "v": t["size"]}
                self.real.add(s)
            else:
                b["h"], b["l"], b["c"], b["v"] = max(b["h"], p), min(b["l"], p), p, b["v"] + t["size"]
            self.last_id = max(self.last_id, t["id"])
        self._trim()
        return len(new)

    def add_price(self, ts: float, price: float) -> None:
        s = int(ts)
        if s not in self.real:
            b = self.by_sec.setdefault(s, {"t": s, "o": price, "h": price, "l": price, "c": price, "v": 0.0})
            b["h"], b["l"], b["c"] = max(b["h"], price), min(b["l"], price), price
        self._trim()

    def _trim(self) -> None:
        if len(self.by_sec) > KEEP_SECS * 1.1:
            cut = max(self.by_sec) - KEEP_SECS
            self.by_sec = {s: b for s, b in self.by_sec.items() if s >= cut}
            self.real = {s for s in self.real if s >= cut}

    def last_price(self) -> float | None:
        return self.by_sec[max(self.by_sec)]["c"] if self.by_sec else None

    def bars(self, tf: int, n: int = SHOW, now: float | None = None) -> list[dict]:
        since = int((now or time.time()) - tf * (n + 1))
        out: list[dict] = []
        for s in sorted(k for k in self.by_sec if k >= since):
            if out and 1 < s - out[-1]["t"] <= FILL_GAP:
                c = out[-1]["c"]
                out += [{"t": x, "o": c, "h": c, "l": c, "c": c, "v": 0.0} for x in range(out[-1]["t"] + 1, s)]
            out.append(dict(self.by_sec[s]))
        return roll(out, tf)[-n:]


class BarDesk:
    """Every coin's candles, for whichever charts are open."""

    def __init__(self, feeds) -> None:
        self.feeds = feeds
        self.sec: dict[str, SecondBars] = {}
        self.cache: dict[tuple, tuple[float, list]] = {}

    def coin(self, coin: str) -> SecondBars:
        return self.sec.setdefault(coin, SecondBars())

    async def poll(self) -> None:
        """Read new trades for the coins somebody is looking at."""
        now = time.time()
        for coin, sb in list(self.sec.items()):
            if not sb.watched(now):
                if coin != config.COIN and now - sb.asked > 1800:
                    self.sec.pop(coin, None)
                continue
            await self._read(coin, sb)

    async def _read(self, coin: str, sb: SecondBars) -> None:
        if not config.COINS[coin].get("coinbase"):
            return
        rows = await self.feeds.coin_trades(coin, 200 if sb.last_id else 1000)
        if sb.last_id and rows and rows[0]["id"] > sb.last_id + 1:      # busy market: fetch what was missed
            rows = await self.feeds.coin_trades(coin, 1000)
        sb.add_trades(rows)

    async def candles(self, coin: str, tf: int) -> list[dict]:
        sb, now = self.coin(coin), time.time()
        fresh, sb.asked = not sb.watched(now), now
        if tf in SECOND_TFS:
            if fresh:
                await self._read(coin, sb)
            return sb.bars(tf)
        hit = self.cache.get((coin, tf))
        if not hit or now - hit[0] > min(60, max(8, tf / 10)):
            hit = (now, await self.feeds.coin_candles(coin, tf, 300))
            self.cache[(coin, tf)] = hit
        out = [dict(b) for b in hit[1]]
        recent = sb.bars(1, tf + 120 if tf <= 3600 else 0) if out and tf <= 3600 else []
        for b in roll([b for b in recent if b["t"] >= out[-1]["t"]], tf):     # keep the newest candle moving
            if b["t"] == out[-1]["t"]:
                o = out[-1]
                o["h"], o["l"], o["c"] = max(o["h"], b["h"]), min(o["l"], b["l"]), b["c"]
            elif b["t"] > out[-1]["t"]:
                out.append(b)
        return [b for _, b in sorted({b["t"]: b for b in out}.items())]      # in order, one per time: a chart goes blank otherwise
