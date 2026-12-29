"""Practice trading: buy UP or DOWN with pretend money at the real Kalshi prices.

Kept apart from everything else on purpose. These are YOUR practice picks: they never touch the bot's calls, the
grades, Proof or your real Kalshi account, and nothing here can place a real order. Prices come from the live
order book, so a big order pays the worse prices a real one would, and Kalshi's fee is included.
"""
from __future__ import annotations

import math
import sqlite3
import time

START = 100.0
SCHEMA = """
CREATE TABLE IF NOT EXISTS practice (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT, coin TEXT, opened_ts REAL, close_ts REAL,
    side TEXT, contracts INTEGER, price REAL, cost REAL,   -- cost includes the fee
    status TEXT DEFAULT 'open',                            -- open, won, lost, sold
    paid REAL, pnl REAL, closed_ts REAL, account INTEGER
);
CREATE TABLE IF NOT EXISTS practice_accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, started_ts REAL, start REAL);
"""


class PracticeError(ValueError):
    """Something the user can fix; the message is shown as it is."""


def fee(contracts: int, price: float, rate: float = 0.07) -> float:
    return math.ceil(rate * contracts * price * (1 - price) * 100 - 1e-9) / 100


def asks(book: dict | None, side: str) -> list[tuple[float, float]]:
    """What's for sale, cheapest first. Kalshi lists bids only: a DOWN bid at 40¢ is UP for sale at 60¢."""
    return [(round(1 - p, 4), q) for p, q in (book or {}).get("no" if side == "YES" else "yes", [])]


def bids(book: dict | None, side: str) -> list[tuple[float, float]]:
    return [(p, q) for p, q in (book or {}).get("yes" if side == "YES" else "no", [])]


def fill(levels: list[tuple[float, float]], contracts: int) -> float | None:
    """Total dollars for this many contracts, level by level. None if there aren't enough."""
    left, total = contracts, 0.0
    for p, q in levels:
        n = min(left, int(q))
        total += n * p
        left -= n
        if left <= 0:
            return total
    return None


def quote(book: dict | None, side: str, dollars: float, rate: float = 0.07) -> dict:
    """The most whole contracts these dollars buy right now, fee included."""
    lv = asks(book, side)
    best = {"contracts": 0, "price": lv[0][0] if lv else None, "cost": 0.0, "fee": 0.0, "win": 0.0, "side": side}
    if not lv or lv[0][0] <= 0:
        return best
    lo, hi = 0, min(int(dollars / lv[0][0]), int(sum(q for _, q in lv)))
    while lo < hi:                                         # cost only goes up with size, so search for the top
        mid = (lo + hi + 1) // 2
        t = fill(lv, mid)
        if t is not None and t + fee(mid, t / mid, rate) <= dollars + 1e-9:
            lo = mid
        else:
            hi = mid - 1
    if not lo:
        return best
    t = fill(lv, lo)
    f = fee(lo, t / lo, rate)
    return {"contracts": lo, "price": t / lo, "cost": round(t + f, 2), "fee": f, "win": float(lo), "side": side}


def streak(wins: list[bool]) -> dict:
    """The run the newest results are on. `wins` is oldest first."""
    n = 0
    for w in reversed(wins):
        if w != wins[-1]:
            break
        n += 1
    best = run = 0
    for w in wins:
        run = run + 1 if w else 0
        best = max(best, run)
    return {"n": n, "won": wins[-1] if wins else None, "best": best, "last": wins[-10:]}


class Practice:
    def __init__(self, db: sqlite3.Connection, rate: float = 0.07) -> None:
        self.db, self.rate = db, rate
        db.executescript(SCHEMA)
        db.commit()

    def account(self) -> dict:
        r = self.db.execute("SELECT * FROM practice_accounts ORDER BY id DESC LIMIT 1").fetchone()
        return dict(r) if r else self.reset()

    def reset(self) -> dict:
        """Start over with $100. Older practice trades stay in the database but stop counting."""
        self.db.execute("INSERT INTO practice_accounts (started_ts, start) VALUES (?,?)", [time.time(), START])
        self.db.commit()
        return self.account()

    def rows(self, status: str | None = None) -> list[dict]:
        q = "SELECT * FROM practice WHERE account=?" + (
            " AND status='open'" if status == "open" else " AND status!='open'" if status else "")
        return [dict(r) for r in self.db.execute(q + " ORDER BY id DESC", [self.account()["id"]])]

    def balance(self) -> float:
        r = self.db.execute("SELECT COALESCE(SUM(COALESCE(paid,0) - cost), 0) FROM practice WHERE account=?",
                            [self.account()["id"]]).fetchone()
        return round(self.account()["start"] + r[0], 2)

    def buy(self, market: dict | None, book: dict | None, side: str, dollars: float, coin: str) -> dict:
        if side not in ("YES", "NO"):
            raise PracticeError("Pick UP or DOWN.")
        if not market or not book:
            raise PracticeError("No fresh Kalshi prices right now. Try again in a few seconds.")
        if market["close_ts"] - time.time() < 5:
            raise PracticeError("This round is closing. Wait for the next one.")
        if not isinstance(dollars, (int, float)) or not math.isfinite(dollars) or dollars < 1:
            raise PracticeError("Use at least $1.")
        if dollars > self.balance() + 1e-9:
            raise PracticeError(f"You have ${self.balance():.2f} of practice money left.")
        q = quote(book, side, float(dollars), self.rate)
        if not q["contracts"]:
            raise PracticeError("Nobody is selling that side at a price this amount can buy.")
        self.db.execute(
            "INSERT INTO practice (ticker,coin,opened_ts,close_ts,side,contracts,price,cost,account) VALUES (?,?,?,?,?,?,?,?,?)",
            [market["ticker"], coin, time.time(), market["close_ts"], side, q["contracts"], q["price"], q["cost"],
             self.account()["id"]])
        self.db.commit()
        return q

    def sell(self, tid: int, market: dict | None, book: dict | None) -> dict:
        r = self.db.execute("SELECT * FROM practice WHERE id=? AND status='open'", [tid]).fetchone()
        if not r:
            raise PracticeError("That practice trade is already finished.")
        if not market or market["ticker"] != r["ticker"] or not book or market["close_ts"] - time.time() < 5:
            raise PracticeError("Too late to sell this one. It settles when the round's result comes in.")
        got = fill(bids(book, r["side"]), r["contracts"])
        if got is None:
            raise PracticeError("Not enough buyers right now to sell all of it.")
        got = round(got - fee(r["contracts"], got / r["contracts"], self.rate), 2)
        self._close(r, "sold", got)
        return {"paid": got, "pnl": round(got - r["cost"], 2)}

    def _close(self, r, status: str, paid: float) -> None:
        self.db.execute("UPDATE practice SET status=?, paid=?, pnl=?, closed_ts=? WHERE id=?",
                        [status, paid, round(paid - r["cost"], 2), time.time(), r["id"]])
        self.db.commit()

    def settle(self, ticker: str, result: str) -> int:
        rows = self.db.execute("SELECT * FROM practice WHERE ticker=? AND status='open'", [ticker]).fetchall()
        for r in rows:
            won = (result == "yes") == (r["side"] == "YES")
            self._close(r, "won" if won else "lost", float(r["contracts"]) if won else 0.0)
        return len(rows)

    def unsettled(self, before: float) -> list[str]:
        return [r[0] for r in self.db.execute(
            "SELECT DISTINCT ticker FROM practice WHERE status='open' AND close_ts < ?", [before])]

    def state(self, market: dict | None, book: dict | None) -> dict:
        done, live = self.rows("done"), self.rows("open")
        for r in live:
            same = market and market["ticker"] == r["ticker"]
            got = fill(bids(book, r["side"]), r["contracts"]) if same else None
            r["worth"] = round(got - fee(r["contracts"], got / r["contracts"], self.rate), 2) if got else None
        wins = [r["pnl"] > 0 for r in reversed(done)]
        return {"start": self.account()["start"], "balance": self.balance(), "open": live, "done": done[:50],
                "n": len(done), "wins": sum(wins), "pnl": round(sum(r["pnl"] for r in done), 2),
                "fees": round(sum(fee(r["contracts"], r["price"], self.rate) for r in done), 2),
                "streak": streak(wins),
                "curve": self._curve(done)}

    def _curve(self, done: list[dict]) -> list[float]:
        out = [self.account()["start"]]
        for r in reversed(done):
            out.append(round(out[-1] + r["pnl"], 2))
        return out[-200:]
