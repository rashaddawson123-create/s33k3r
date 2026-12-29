"""Auto paper trader: v2 opens and settles paper tickets by itself, from the BRTI rule.

The rule is fixed in advance and is the one the second-by-second lab measures (research.brti_fair / brti_pick):
price the window from BRTI, the index Kalshi settles on, and buy the side that is at least 4¢ cheaper than its
fair chance after the fee. It does NOT use the four pillars; its trades are logged as "brti-book" so they never
mix with the live rules' results.

How a paper fill works (harsher than the lab, on purpose):
1. A look shows the edge → a pretend limit order at that ask + 1¢.
2. The NEXT look decides. Ask still at or under the limit → filled at the full limit price, for no more contracts
   than were on offer. Ask gone → missed, nothing logged as a trade. The edge isn't re-checked at the fill, because a
   real order couldn't be taken back either.

Risk: 1% of its own paper balance per ticket, one ticket at a time (yours or its own), one entry per window. It has
no session lock: Rashad asked for it to keep going after losses (2026-12-22), to collect more data. That applies to
these paper tickets only. Your own tickets keep both locks, and so does real money (golive.py). Windows touching scheduled
news and volatility jumps are skipped.

Prices come from Kalshi's order book. Until 2026-12-28 they came from its market list, which ran about 25 seconds late,
so the results and the missed count start over from the fix (older tickets stay in the journal as "brti-auto").

Data: the v1 recorder's database, opened read-only, while the recorder runs. Otherwise Kalshi's API directly, which
needs the read-only key in .env. Nothing here can place an order.
"""
from __future__ import annotations

import json
import math
import sqlite3
import statistics
import time
from pathlib import Path

import httpx

from .. import config
from ..spot import journal
from ..spot.risk import RiskRuleError
from ..store import BOOK_TICK
from . import assets, data, market, news, paper, research
from .risk import FEE_RATE, contracts_for, fee_total

STRATEGY = "brti"
MIN_EDGE = research.BRTI_RULE_EDGE
SLIP = research.SLIP
MIN_SECS_LEFT = 10          # a real order needs a few seconds to get there
MAX_AGE = 10.0              # quotes or BRTI older than this aren't traded on
MIN_INDEX_VALUES = 120
HISTORY_SECS = 7200         # BRTI kept for the volatility-jump check
LOOP_SECS = 2.0
MIN_FOR_RANGE = 20          # tickets before a 95% range is shown


# ------------------------------------------------------------------------------- on/off switch
def _path(path: Path | None = None) -> Path:
    return (path or journal.folder()) / "kalshi_auto.json"


def load(path: Path | None = None) -> dict:
    p = _path(path)
    s = {"on": False, "missed": 0, **(json.loads(p.read_text()) if p.exists() else {})}
    if s.get("quotes") != "book":        # saved before the price fix: its misses belong to the old results
        s["missed"] = 0
    return {**s, "quotes": "book"}


def save(changes: dict, path: Path | None = None) -> dict:
    s = {**load(path), **changes}
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(s, indent=2))
    return s


# --------------------------------------------------------------------------------------- data
def _db_path() -> Path:
    return config.DB_PATH if config.COIN == "btc" else config.ROOT / "data" / "s33k3r.db"


def recorder_look(now: float, db_path: Path | None = None) -> dict | None:
    """The newest quote and BRTI values the running recorder saved, or None if it isn't running."""
    p = Path(db_path or _db_path())
    if not p.exists():
        return None
    try:
        db = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return None
    try:
        t = db.execute(f"SELECT ts, ticker, yes_ask, no_ask, yes_ask_size, no_ask_size, {BOOK_TICK} FROM ticks "
                       "ORDER BY rowid DESC LIMIT 1").fetchone()
        if not t or now - t[0] > MAX_AGE or not t[6]:     # a recorder from before the price fix isn't traded on
            return None
        w = db.execute("SELECT open_ts, close_ts, strike, strike_source FROM windows WHERE ticker=?", [t[1]]).fetchone()
        idx = db.execute("SELECT ts, value FROM index_values WHERE ts >= ? ORDER BY ts", [now - HISTORY_SECS]).fetchall()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    if not w or not idx or now - idx[-1][0] > MAX_AGE:
        return None
    exact = w[3] in ("kalshi", "cf index avg")          # an estimated strike isn't traded on
    return {"ts": t[0], "ticker": t[1], "yes_ask": t[2], "no_ask": t[3], "yes_size": t[4], "no_size": t[5],
            "open_ts": w[0], "close_ts": w[1], "strike": w[2] if exact else None, "index": idx, "source": "recorder"}


async def api_look(http: httpx.AsyncClient | None = None) -> dict | None:
    """The same, straight from Kalshi (needs the read-only key for BRTI)."""
    a = assets.get("btc")
    own = http is None
    http = http or httpx.AsyncClient(timeout=8, headers={"User-Agent": "s33k3r-kalshi15/0.1 (paper)"})
    try:
        idx = await data.brti(http, a)
        if not idx:
            return None
        m = market.current(await market.open_markets(http, a.series), time.time())
        asked = time.time()
        m = m and await market.with_book(http, m)
    except httpx.HTTPError:
        return None
    finally:
        if own:
            await http.aclose()
    now = time.time()
    if not m or now - idx[-1][0] > MAX_AGE or now - asked > MAX_AGE:
        return None
    return {"ts": now, "ticker": m["ticker"], "yes_ask": m["yes_ask"], "no_ask": m["no_ask"],
            "yes_size": m["yes_ask_size"], "no_size": m["no_ask_size"], "open_ts": m["open_ts"],
            "close_ts": m["close_ts"], "strike": m["floor_strike"], "index": idx, "source": "Kalshi API"}


async def fetch_look(now: float) -> dict | None:
    return recorder_look(now) or await api_look()


def _bars(index: list) -> list[dict]:
    """1-minute bars from BRTI, for the volatility-jump filter."""
    out: list[dict] = []
    for ts, v in index:
        t = ts // 60 * 60
        if out and out[-1]["t"] == t:
            b = out[-1]
            b["h"], b["l"], b["c"] = max(b["h"], v), min(b["l"], v), v
        else:
            out.append({"t": t, "o": v, "h": v, "l": v, "c": v})
    return out


# --------------------------------------------------------------------------------------- rule
def signal(look: dict, now: float) -> dict | None:
    """{"side", "ask", "limit", "prob_win", "edge"} when the fixed BRTI rule fires, else None."""
    left = look["close_ts"] - now
    idx = look["index"]
    if not look["strike"] or left < MIN_SECS_LEFT or now < look["open_ts"] or len(idx) < MIN_INDEX_VALUES:
        return None
    its, vals = [r[0] for r in idx], [r[1] for r in idx]
    p = research.brti_fair(its, vals, len(vals), look["strike"], left, look["close_ts"])
    got = research.brti_pick(p, look["yes_ask"], look["no_ask"], MIN_EDGE)
    if not got:
        return None
    side, ask, prob = got
    return {"side": side, "ask": ask, "limit": min(round(ask + SLIP, 2), 0.99), "prob_win": prob,
            "edge": prob - ask - FEE_RATE * ask * (1 - ask), "ticker": look["ticker"], "ts": look["ts"], "at": now}


def fill(order: dict, look: dict, budget: float) -> dict | None:
    """What the pretend limit order got at the next look: size and cost at the limit price, or None (missed)."""
    ask, offered = look[f"{order['side']}_ask"], look[f"{order['side']}_size"]
    if look["ticker"] != order["ticker"] or not ask or ask > order["limit"] + 1e-9:
        return None
    size = contracts_for(budget, order["limit"], FEE_RATE)
    n = size["contracts"] if offered is None else min(size["contracts"], int(offered))
    if n < 1:
        return None
    fee = fee_total(n, order["limit"], FEE_RATE)
    return {"contracts": n, "fee": fee, "cost": round(n * order["limit"] + fee, 2), "payout": float(n)}


def budget(path: Path | None = None) -> float:
    """Most one ticket may cost: the account's risk % of the bot's own paper balance."""
    return max(0.0, results(path)["balance"]) * journal.load_account(path)["risk_pct"] / 100


class AutoTrader:
    """One `step()` every couple of seconds. Holds only the pending pretend order; the rest is on disk."""

    def __init__(self, look=fetch_look):
        self.look = look
        self.order: dict | None = None
        self.message = "Starting."
        self.source = ""
        self.last_ok: float | None = None

    async def step(self, now: float | None = None) -> dict | None:
        """Returns the ticket if one was opened on this step."""
        fixed = now
        now = now or time.time()
        order, self.order = self.order, None        # an order lives for exactly one more look
        if not load()["on"]:
            self.message = "Off."
            return None
        t = paper.ticket()
        if t:
            self.message = "Holding a ticket until Kalshi posts the result." if t.get("strategy") else \
                "Waiting: your own paper ticket is open (one at a time)."
            return None
        look = await self.look(now)
        now = fixed or time.time()
        if not look:
            self.message = ("No fresh BRTI data. Keep the recorder running (python -m s33k3r), "
                            "or check the Kalshi key in .env.")
            return None
        self.source, self.last_ok = look["source"], now
        if now >= look["close_ts"]:
            self.message = "Between windows."
            return None
        if any(r["ticker"] == look["ticker"] for r in journal.rows()):
            self.message = "Already traded this window. Waiting for the next one."
            return None
        if order:
            if look["ts"] <= order["ts"] and now - order["at"] <= MAX_AGE:
                self.order = order                  # same quote as before: wait for a newer one
                return None
            return self._settle_order(order, look, now)
        block = news.blocked(look["open_ts"], look["close_ts"], _bars(look["index"]), news.extra_events())
        if block:
            self.message = f"Skipping this window: {block}."
            return None
        self.order = signal(look, now)
        self.message = (f"Signal: {self.order['side'].upper()} at {self.order['ask'] * 100:.0f}¢, checking it can be filled."
                        if self.order else f"Watching {look['ticker']}: no {MIN_EDGE * 100:.0f}¢ edge right now.")
        return None

    def _settle_order(self, order: dict, look: dict, now: float) -> dict | None:
        got = fill(order, look, budget()) if now - order["at"] <= MAX_AGE else None
        if not got:
            save({"missed": load()["missed"] + 1})
            self.message = "Missed: the price was gone before the order could fill."
            return None
        try:
            t = paper.open_ticket({"ticker": look["ticker"], "side": order["side"], "price": order["limit"], **got,
                                   "prob_win": order["prob_win"], "edge": order["edge"], "strike": look["strike"],
                                   "score": 0, "close_ts": look["close_ts"], "opened_ts": now, "sim": False,
                                   "strategy": STRATEGY, "quotes": "book"})
        except RiskRuleError as e:
            self.message = f"Not opened: {e}."
            return None
        self.message = "Holding a ticket until Kalshi posts the result."
        return t


# ------------------------------------------------------------------------------------- results
def results(path: Path | None = None) -> dict:
    """The auto trader's own tickets since the price fix. `late` counts the older ones, which aren't judged."""
    late = sum(r["source"] == journal.LATE_SOURCE for r in journal.rows(path))
    rs = [r for r in journal.rows(path) if r["source"] == journal.AUTO_SOURCE]
    pnl = [float(r["pnl_usd"]) for r in rs]
    n = len(pnl)
    out = {"balance": round(journal.load_account(path)["start_equity"] + sum(pnl), 2), "trades": n, "wins": sum(x > 0 for x in pnl), "pnl": round(sum(pnl), 2),
           "win_rate": None, "pnl_per_trade": None, "ci_low": None, "ci_high": None, "late": late}
    if n:
        mean = sum(pnl) / n
        out.update(win_rate=out["wins"] / n, pnl_per_trade=mean)
        if n >= MIN_FOR_RANGE:
            half = 1.96 * statistics.stdev(pnl) / math.sqrt(n)
            out.update(ci_low=mean - half, ci_high=mean + half)
    return out
