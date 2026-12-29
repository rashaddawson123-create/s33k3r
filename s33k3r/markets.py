"""Every coin's 15-minute Kalshi round at a glance, plus what the bot said about it.

Prices are read live for all coins, so the page works even for coins without a bot. The bot's calls and record come
from each coin's own database, opened read-only.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time

from . import config, prices
from .feeds import book_quotes
from .practice import streak
from .proof import QUOTES, coin_dir

TTL = 10.0                # these reads share Kalshi's request limit with the recorder, which must come first
AT_ONCE = 2               # so only this many coins are read at the same time
HEADLINE = "early_blend"


def record(db: sqlite3.Connection, close_ts: float | None, strategy: str = HEADLINE) -> dict:
    """The main signal's call in this round (if any) and how its calls have gone since prices were fixed."""
    db.row_factory = sqlite3.Row
    now_call = db.execute("SELECT side, price, grade, opened_ts, strategy FROM calls WHERE strategy=? AND "
                          "ABS(close_ts-?)<2 LIMIT 1", [strategy, close_ts or 0]).fetchone()
    done = db.execute("SELECT pnl FROM calls WHERE strategy=? AND result!='' AND rules_sig LIKE ? ORDER BY opened_ts",
                      [strategy, QUOTES + "%"]).fetchall()
    pnl = [r["pnl"] for r in done]
    tick = db.execute("SELECT MAX(ts) FROM ticks").fetchone()[0]
    return {"running": bool(tick and time.time() - tick < 60), "call": dict(now_call) if now_call else None,
            "n": len(pnl), "right": sum(p > 0 for p in pnl), "each": sum(pnl) / len(pnl) if pnl else None,
            "streak": streak([p > 0 for p in pnl])}


NO_BOT = {"running": False, "call": None, "n": 0, "right": 0, "each": None, "streak": streak([])}


class Markets:
    def __init__(self, feeds) -> None:
        self.feeds = feeds
        self.at = 0.0
        self.rows: list[dict] = []
        self.lock = asyncio.Lock()
        self.few = asyncio.Semaphore(AT_ONCE)

    def bot(self, coin: str, close_ts: float | None, own_db) -> dict:
        try:
            if coin == config.COIN:
                return {**record(own_db, close_ts), "running": True}
            path = coin_dir(coin) / "s33k3r.db"
            if not path.exists():
                return NO_BOT
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
            try:
                return record(db, close_ts)
            finally:
                db.close()
        except sqlite3.Error:
            return NO_BOT

    async def one(self, coin: str) -> dict:
        async with self.few:
            return await self._one(coin)

    async def _one(self, coin: str) -> dict:
        y, out = config.COINS[coin], {"coin": coin, "name": config.COINS[coin]["name"]}
        try:
            now = time.time()
            ms = [m for m in await self.feeds.open_markets(y["series"]) if m["open_ts"] and m["open_ts"] <= now < m["close_ts"]]
            spot = await prices.spot(self.feeds.http, y, most=2) if self.feeds.http else {"sim": self.feeds.coin_price(coin)}
            out["price"] = sorted(spot.values())[len(spot) // 2] if spot else None
            if not ms:
                return {**out, "error": "No open round right now."}
            m = min(ms, key=lambda x: x["close_ts"])
            q = book_quotes(await self.feeds.orderbook(m["ticker"]))
            return {**out, "open_ts": m["open_ts"], "close_ts": m["close_ts"], "strike": m["floor_strike"],
                    **{k: q[k] for k in ("yes_ask", "no_ask", "yes_bid", "no_bid")}}
        except Exception:  # noqa: BLE001  one coin failing shouldn't blank the page
            return {**out, "error": "Can't read this market right now."}

    async def all(self, own: dict | None, own_db) -> list[dict]:
        async with self.lock:                            # two open tabs share one read
            if time.time() - self.at > TTL:
                rest = [c for c in config.COINS if c != config.COIN]
                got = await asyncio.gather(*(self.one(c) for c in rest))
                self.rows, self.at = list(got), time.time()
        by = {r["coin"]: r for r in self.rows}
        if own:
            by[config.COIN] = own
        return [{**by[c], "bot": self.bot(c, by[c].get("close_ts"), own_db)} for c in config.COINS if c in by]
