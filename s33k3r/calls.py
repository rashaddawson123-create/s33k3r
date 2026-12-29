"""The bot's calls: every time a switched-on strategy says "buy UP" or "buy DOWN", we note the side
and Kalshi's price at that moment, then check it when the round settles.

No money, balances or sizes: you place your own trades on Kalshi. This is only how you see whether
the bot's calls are worth trusting. Results are per contract (1 contract pays $1 if it wins), after
Kalshi's fee, at the price you would have paid when the call came in.
"""
from __future__ import annotations

import math
import sqlite3
import time

from .store import BOOK_TICK

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT, opened_ts REAL, close_ts REAL,
    side TEXT, price REAL, fee REAL,
    secs_left REAL, edge REAL, p REAL, btc REAL,
    result TEXT DEFAULT '', pnl REAL, settled_ts REAL,
    strategy TEXT DEFAULT 'math', grade TEXT
);
CREATE INDEX IF NOT EXISTS calls_ticker ON calls(ticker);
"""


def _block(rs: list[dict]) -> dict:
    """Scoreboard for a set of settled calls: count, win rate, avg price, cents per contract."""
    m = len(rs)
    tot = sum(c["pnl"] for c in rs)
    wins = sum(1 for c in rs if c["pnl"] > 0)
    return {"calls": m, "right": wins, "right_rate": (wins / m) if m else None,
            "avg_price": (sum(c["price"] for c in rs) / m) if m else None,
            "per_contract": (tot / m) if m else None, "total_per_contract": round(tot, 4)}


def fee_per_contract(price: float, rate: float = 0.07, contracts: int = 10) -> float:
    """Kalshi's taker fee per contract (on a typical 10-contract order, rounded up to the cent)."""
    if price <= 0 or price >= 1:
        return 0.0
    return math.ceil(rate * contracts * price * (1 - price) * 100 - 1e-9) / 100 / contracts


class CallLog:
    def __init__(self, db: sqlite3.Connection, fee_rate: float = 0.07) -> None:
        self.db = db
        self.fee_rate = fee_rate
        self._real_since: float | None = None
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(calls)")}
        if "grade" not in cols:
            self.db.execute("ALTER TABLE calls ADD COLUMN grade TEXT")
        if "rules_sig" not in cols:      # fingerprint of the strategy's rules when the call was made
            self.db.execute("ALTER TABLE calls ADD COLUMN rules_sig TEXT")
        if "ask_size" not in cols:       # contracts sitting at that ask (could you really have bought?)
            self.db.execute("ALTER TABLE calls ADD COLUMN ask_size REAL")
        if "mid60" not in cols:          # Kalshi's middle YES price about 60 s after the call (see proof.py)
            self.db.execute("ALTER TABLE calls ADD COLUMN mid60 REAL")
        self.db.commit()

    def made(self, ticker: str, strategy: str) -> bool:
        return self.db.execute("SELECT 1 FROM calls WHERE ticker=? AND strategy=? LIMIT 1",
                               [ticker, strategy]).fetchone() is not None

    def add(self, ticker: str, close_ts: float, side: str, tick: dict, strategy: str = "math") -> dict | None:
        """Note a call: one per strategy per round (the first one counts)."""
        if side not in ("YES", "NO") or self.made(ticker, strategy):
            return None
        price = tick.get("yes_ask") if side == "YES" else tick.get("no_ask")
        if price is None:
            return None
        from . import rules as rules_mod
        p = tick.get("p_fair")
        edge = tick.get("edge_yes") if side == "YES" else tick.get("edge_no")
        c = {"ticker": ticker, "opened_ts": time.time(), "close_ts": close_ts, "side": side, "price": price,
             "fee": fee_per_contract(price, self.fee_rate), "secs_left": tick.get("secs_left"),
             "edge": edge, "p": (p if side == "YES" else 1 - p) if p is not None else None, "btc": tick.get("btc"),
             "strategy": strategy, "grade": rules_mod.grade(edge, tick.get("agree", 0)),
             "rules_sig": tick.get("rules_sig"),
             "ask_size": tick.get("yes_ask_size") if side == "YES" else tick.get("no_ask_size")}
        cols = list(c)
        cur = self.db.execute(f"INSERT INTO calls ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                              [c[k] for k in cols])
        self.db.commit()
        return {**c, "id": cur.lastrowid}

    def mark(self, ticker: str, now: float, yes_bid: float | None, yes_ask: float | None) -> int:
        """Note Kalshi's middle price 60 s after a call, once. Only a real two-sided price counts (5¢ wide at most),
        and only within 15 s of the minute: a later price would not be the same test."""
        if yes_bid is None or yes_ask is None or not 0 <= yes_ask - yes_bid <= 0.05 + 1e-9:
            return 0
        n = self.db.execute("UPDATE calls SET mid60=? WHERE ticker=? AND mid60 IS NULL AND opened_ts BETWEEN ? AND ?",
                            [(yes_bid + yes_ask) / 2, ticker, now - 75, now - 60]).rowcount
        if n:
            self.db.commit()
        return n

    def settle(self, ticker: str, result: str) -> int:
        rows = self.db.execute("SELECT * FROM calls WHERE ticker=? AND result=''", [ticker]).fetchall()
        for r in rows:
            won = (result == "yes") == (r["side"] == "YES")
            pnl = (1.0 if won else 0.0) - r["price"] - r["fee"]
            self.db.execute("UPDATE calls SET result=?, pnl=?, settled_ts=? WHERE id=?",
                            [result, pnl, time.time(), r["id"]])
        self.db.commit()
        return len(rows)

    def unsettled_tickers(self, before_ts: float) -> list[str]:
        return [r[0] for r in self.db.execute(
            "SELECT DISTINCT ticker FROM calls WHERE result='' AND close_ts < ?", [before_ts])]

    def recent_sides(self, strategy: str, n: int) -> list[str]:
        rows = self.db.execute("SELECT side FROM calls WHERE strategy=? ORDER BY opened_ts DESC LIMIT ?",
                               [strategy, n]).fetchall()
        return [r[0] for r in reversed(rows)]

    def real_since(self) -> float:
        """When this recorder first saved an order book price (0 if it has none). Calls before that were scored at
        Kalshi's late list prices, which nobody could buy at. Asked of the ticks, not of `rules_sig`: the first day
        of calls on real prices was made before that mark existed."""
        if self._real_since is None:
            try:
                r = self.db.execute(f"SELECT ts FROM ticks WHERE {BOOK_TICK} ORDER BY rowid LIMIT 1").fetchone()
            except sqlite3.OperationalError:          # no recorder tables in this database
                r = None
            self._real_since = r[0] if r else None
        return self._real_since or 0.0

    def summary(self, strategy: str | None = None, since: float | None = None) -> dict:
        """How the calls did: right / wrong, average price, result per contract after fees.
        Only calls made at real order book prices are scored; `late` says how many older ones were left out."""
        first = self.real_since()
        late = self.db.execute("SELECT COUNT(*) FROM calls WHERE result!='' AND opened_ts<? AND opened_ts>=? AND "
                               "(? IS NULL OR strategy=?)", [first, since or 0, strategy, strategy]).fetchone()[0]
        since = max(since or 0, first)
        where, args = ["1=1"], []
        if strategy:
            where.append("strategy=?"); args.append(strategy)
        if since:
            where.append("opened_ts>=?"); args.append(since)
        w = " AND ".join(where)
        done = [dict(r) for r in self.db.execute(f"SELECT * FROM calls WHERE result!='' AND {w} ORDER BY opened_ts", args)]
        open_ = [dict(r) for r in self.db.execute(f"SELECT * FROM calls WHERE result='' AND {w} ORDER BY opened_ts DESC", args)]
        by_grade = {g: _block([c for c in done if c["grade"] == g]) for g in ("A", "B", "C")}
        return {**_block(done), "by_grade": by_grade, "late": late, "real_since": first or None,
                "open": open_, "recent": list(reversed(done[-12:]))}

    def streak(self, strategy: str) -> dict:
        """The run this strategy's newest calls are on. Calls made on the old, late prices don't count."""
        from .practice import streak
        from .proof import QUOTES
        return streak([r[0] > 0 for r in self.db.execute(
            "SELECT pnl FROM calls WHERE strategy=? AND result!='' AND rules_sig LIKE ? ORDER BY opened_ts",
            [strategy, QUOTES + "%"])])

    def grade_a_by_edge(self, strategy: str, since: float | None = None) -> dict:
        """The settled grade-A calls for one strategy, graded on edge alone (agree=0) to match the
        blend backtest exactly — so the live watch compares apples to apples with the +5¢ it promised."""
        from . import rules as rules_mod
        where, args = ["result!=''", "strategy=?"], [strategy]
        if since:
            where.append("opened_ts>=?"); args.append(since)
        rows = [dict(r) for r in self.db.execute(
            f"SELECT * FROM calls WHERE {' AND '.join(where)} ORDER BY opened_ts", args)]
        from .proof import QUOTES          # calls made on the old, late prices don't count
        a = [c for c in rows if c["edge"] is not None and rules_mod.grade(c["edge"]) == "A"
             and (c.get("rules_sig") or "").startswith(QUOTES)]
        return _block(a)

    def markers(self, since_ts: float) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT ticker, opened_ts, close_ts, side, price, result, pnl, strategy, grade FROM calls WHERE opened_ts >= ?",
            [since_ts])]
