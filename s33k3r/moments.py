"""Moments: a short live feed of what just happened in the round, in plain words.

Not signals. Nothing here is read by a strategy, a grade or the Proof record.

A feed is only useful if it's quiet, so every kind needs a real move (sized by how jumpy the market is
right now) and then has to wait before it can fire again. Runs inside the bot, not the page, so the
feed is already filled when the dashboard opens and survives a restart.
"""
from __future__ import annotations

import math
import sqlite3
from collections import deque

SCHEMA = """CREATE TABLE IF NOT EXISTS moments (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, ticker TEXT, kind TEXT, dir TEXT, text TEXT);
CREATE INDEX IF NOT EXISTS moments_ts ON moments(ts);"""

FAST_SIGMAS = 2.2          # a one-minute move this many times the normal one is "fast"
ODDS_JUMP = 0.15           # Kalshi's UP price moving 15¢ within a minute
FLOW_SHARE, FLOW_TRADES = 0.75, 10     # one side doing 75%+ of the last minute's contracts, over 10+ trades
WAIT = {"cross": 45, "fast": 90, "odds": 120, "flow": 180, "level": 300, "big": 60}
BIG_DOLLARS, BIG_RANK, BIG_NEED = 250, 0.99, 200     # a "big" trade: $250+ and bigger than 99% of the last 500
KEEP_DAYS = 7


def money(v: float, like: float | None = None) -> str:
    """Dollars at the precision that suits the coin (`like` = its price, when v is a small gap)."""
    return f"${v:,.0f}" if (like or v) >= 1000 else f"${v:,.2f}" if (like or v) >= 1 else f"${v:.4f}"


def nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


class Moments:
    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        db.executescript(SCHEMA)
        db.commit()
        rows = db.execute("SELECT id, ts, ticker, kind, dir, text FROM moments ORDER BY id DESC LIMIT 30").fetchall()
        self.items: deque[dict] = deque((dict(r) for r in reversed(rows)), maxlen=30)
        self.last: dict[str, float] = {}
        self.seen_levels: deque[tuple[float, float]] = deque(maxlen=20)      # (when, price) of levels talked about
        self.hist: deque[dict] = deque(maxlen=600)      # the last couple of minutes of snapshots
        self.sizes: deque[float] = deque(maxlen=500)    # what recent Kalshi trades cost, to know what "big" is today
        self._new_round("")

    def _new_round(self, ticker: str) -> None:
        self.ticker = ticker
        self.side: int | None = None                    # +1 above target, -1 below
        self.crosses = 0
        self.test: dict | None = None                   # level being tested
        self.done = {i["kind"] for i in self.items if i["ticker"] == ticker}    # once-a-round kinds already said

    def add(self, ts: float, ticker: str, kind: str, text: str, dir: str = "") -> None:
        cur = self.db.execute("INSERT INTO moments (ts, ticker, kind, dir, text) VALUES (?,?,?,?,?)",
                              [ts, ticker, kind, dir, text])
        self.db.execute("DELETE FROM moments WHERE ts < ?", [ts - KEEP_DAYS * 86400])
        self.db.commit()
        self.items.append({"id": cur.lastrowid, "ts": ts, "ticker": ticker, "kind": kind, "dir": dir, "text": text})

    def recent(self, n: int = 12) -> list[dict]:
        return list(self.items)[-n:][::-1]

    def _once(self, now: float, kind: str, text: str, dir: str = "") -> None:
        if kind not in self.done:
            self.done.add(kind)
            self.add(now, self.ticker, kind, text, dir)

    def _paced(self, now: float, kind: str, text: str, dir: str = "", key: str = "") -> bool:
        k = f"{kind}:{key}"
        if now - self.last.get(k, 0) < WAIT[kind]:
            return False
        self.last[k] = now
        self.add(now, self.ticker, kind, text, dir)
        return True

    def observe(self, s: dict) -> None:
        """One look at the market. `s`: now, ticker, open_ts, close_ts, price, strike, sigma (per √second),
        mid, levels, flow (yes, no, trades: totals this round), window (max, min seconds left), take."""
        now, price, strike, sigma = s["now"], s.get("price"), s.get("strike"), s.get("sigma")
        if s["ticker"] != self.ticker:
            self._new_round(s["ticker"])
        if not price or not sigma:
            return                                      # stale or missing prices: say nothing
        left = s["close_ts"] - now
        minute = sigma * math.sqrt(60)                  # normal one-minute move, as a fraction
        band = price * minute * 0.1                     # how far past a line counts as really past it

        if strike and now - s["open_ts"] < 90:
            self._once(now, "open", f"New round. Target is {money(strike)}")

        if strike:
            side = 1 if price > strike + band else -1 if price < strike - band else self.side
            if side != self.side:
                if self.side is not None:
                    self.crosses += 1
                    again = f", {nth(self.crosses)} time this round" if self.crosses > 2 else ""
                    self._paced(now, "cross", f"Price crossed {'above' if side > 0 else 'below'} the target{again}",
                                "up" if side > 0 else "down")
                self.side = side

        self._levels(now, price, band, s.get("levels") or [])

        ref = next((h for h in self.hist if 50 <= now - h["now"] <= 75), None)
        if ref:
            r = math.log(price / ref["price"])
            if abs(r) >= FAST_SIGMAS * minute:
                d = "up" if r > 0 else "down"
                self._paced(now, "fast", f"Fast move: {d} {abs(r) * 100:.2f}% in a minute", d, d)
            if ref["ticker"] == s["ticker"]:
                mid, was = s.get("mid"), ref.get("mid")
                if mid is not None and was is not None and abs(mid - was) >= ODDS_JUMP and left > 120:
                    d = "up" if mid > was else "down"
                    self._paced(now, "odds", f"Kalshi's UP price went from {was * 100:.0f}¢ to {mid * 100:.0f}¢", d)
                f, g = s.get("flow"), ref.get("flow")
                if f and g and g[2] and f[2] - g[2] >= FLOW_TRADES:
                    y, n = f[0] - g[0], f[1] - g[1]
                    share = max(y, n) / (y + n) if y + n > 0 else 0
                    if share >= FLOW_SHARE:
                        d = "up" if y > n else "down"
                        self._paced(now, "flow", f"Heavy {d.upper()} buying: {share * 100:.0f}% of the last minute", d, d)
        self.hist.append({k: s.get(k) for k in ("now", "ticker", "price", "mid", "flow")})

        w, take = s.get("window"), s.get("take")
        if w and w[1] < left <= w[0]:
            self._once(now, "window", "Bot's entry window is open", "bot")
        if take:
            self._once(now, "take", f"Grade-A call: {take[0]}" + (f" at {take[1] * 100:.0f}¢" if take[1] else ""), "bot")
        if strike and 90 < left <= 120:
            gap = price - strike
            self._once(now, "late", f"2 minutes left, price {money(abs(gap), price)} {'above' if gap >= 0 else 'below'} target",
                       "up" if gap >= 0 else "down")

    def trade(self, now: float, ticker: str, t: dict) -> None:
        """One Kalshi trade. Kalshi doesn't say who made it, so a big one is news, not a tip."""
        price = t["yes_price"] if t["side"] == "yes" else 1 - t["yes_price"]
        cost, past = t["count"] * price, list(self.sizes)
        self.sizes.append(cost)
        if len(past) < BIG_NEED or cost < BIG_DOLLARS or now - t["ts"] > 30:      # old trades read at start-up: skip
            return
        if sum(x < cost for x in past) >= BIG_RANK * len(past):
            d = "up" if t["side"] == "yes" else "down"
            k = f"big:{d}"
            if now - self.last.get(k, 0) >= WAIT["big"]:
                self.last[k] = now
                self.add(now, ticker, "big", f"Big {d.upper()} trade: ${cost:,.0f} at {price * 100:.0f}¢", d)

    def _levels(self, now: float, price: float, band: float, levels: list[dict]) -> None:
        t = self.test
        if t:                                           # follow the test to its end: broke, or turned back
            up = t["side"] == "resistance"
            past = price > t["high"] + band if up else price < t["low"] - band
            back = price < t["low"] - 3 * band if up else price > t["high"] + 3 * band
            if past or back:
                self.test = None
                d = "up" if past == up else "down"
                verb = ("Broke above" if up else "Broke below") if past else "Turned back from" if up else "Bounced off"
                self.seen_levels.append((now, t["price"]))
                self.add(now, self.ticker, "level", f"{verb} {t['side']} at {money(t['price'])}", d)
            return
        for x in levels:
            if x["kind"] == "level" and x["low"] <= price <= x["high"]:
                # levels are recalculated as candles come in, so the same one can move a few dollars: that's
                # still the same level, and it was already mentioned
                if any(now - t0 < WAIT["level"] and abs(x["price"] - p0) < 8 * band for t0, p0 in self.seen_levels):
                    return
                self.seen_levels.append((now, x["price"]))
                self.add(now, self.ticker, "level", f"Testing {x['side']} at {money(x['price'])}")
                self.test = dict(x)
                return

    def settled(self, now: float, ticker: str, result: str, pnl: float | None) -> None:
        text = f"Round settled {'UP' if result == 'yes' else 'DOWN'}"
        if pnl is not None:
            text += f". Bot's call {'won' if pnl > 0 else 'lost'} {'+' if pnl > 0 else '−'}{abs(pnl) * 100:.0f}¢"
        self.add(now, ticker, "settled", text, "up" if result == "yes" else "down")
