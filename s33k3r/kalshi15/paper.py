"""One open paper ticket at a time, then its result into the shared journal.

    take    record the BUY YES / BUY NO the engine just gave (refused on NO TRADE, when locked, or when a
            ticket is already open: one setup at a time, no stacking, no revenge trades)
    settle  after the window closes: Kalshi's result (or the one you type) → P&L, R = P&L ÷ stake → journal
    auto    `settle_due`: once Kalshi posts a live ticket's result, log it straight away (the dashboard and
            `watch` call this every few seconds), so the P&L and the lock count at once; emotion and lesson
            are added afterwards as "notes to add"
    cancel  drop a ticket you didn't actually take, only while its window is still open

The ticket sits next to the journal (data/spot/kalshi_ticket.json). Nothing is ever sent to Kalshi.
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from ..spot import journal
from ..spot.risk import RiskRuleError
from .risk import settle_pnl
from .verdict import KVerdict


def _path(path: Path | None = None) -> Path:
    return (path or journal.folder()) / "kalshi_ticket.json"


def ticket(path: Path | None = None) -> dict | None:
    p = _path(path)
    return json.loads(p.read_text()) if p.exists() else None


def open_ticket(t: dict, path: Path | None = None) -> dict:
    """Write the one open ticket. Refused if there already is one, even if two programs try at once."""
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        with p.open("x") as f:
            f.write(json.dumps(t, indent=2))
    except FileExistsError:
        raise RiskRuleError("a paper ticket is already open: settle it first (one setup at a time)") from None
    return t


def take(v: KVerdict, sim: bool = False, now: float | None = None, path: Path | None = None) -> dict:
    if ticket(path):
        raise RiskRuleError("a paper ticket is already open: settle it first (one setup at a time)")
    st = journal.state(datetime.fromtimestamp(now) if now else None, path=path)
    if st["locked"]:
        raise RiskRuleError(f"SESSION LOCKED — STEP AWAY ({st['lock_reason']})")
    if not v.call.startswith("BUY") or not v.plan:
        raise RiskRuleError(f"the verdict is {v.call}: only a 4/4 BUY YES or BUY NO can be paper-traded")
    p = v.plan
    t = {"ticker": p["ticker"], "side": p["side"], "price": p["price"], "contracts": p["contracts"], "fee": p["fee"],
         "cost": p["cost"], "payout": p["payout"], "prob_win": p["prob_win"], "edge": p["edge"],
         "strike": p["strike"], "score": v.score, "close_ts": p["close_ts"], "opened_ts": now or time.time(),
         "sim": sim}
    return open_ticket(t, path)


def cancel(now: float | None = None, path: Path | None = None) -> dict:
    t = ticket(path)
    if not t:
        raise RiskRuleError("no open paper ticket")
    if t.get("strategy"):
        raise RiskRuleError("the auto trader opened this ticket: it stays until Kalshi's result, or its record means nothing")
    if (now or time.time()) >= t["close_ts"]:
        raise RiskRuleError("the window has closed: settle the ticket instead (a result can't be cancelled)")
    _path(path).unlink()
    return t


def settle(result: str, rule_followed: bool, emotion: int | None, lesson: str, now: float | None = None,
           path: Path | None = None, auto: bool = False) -> dict:
    """Log the open ticket's outcome. `result` is how the window settled: 'yes' or 'no'.
    `auto` = the app is logging Kalshi's posted result itself (emotion and lesson come later)."""
    t = ticket(path)
    if not t:
        raise RiskRuleError("no open paper ticket")
    bot = bool(t.get("strategy"))
    if bot and not auto:
        raise RiskRuleError("the auto trader opened this ticket: it settles itself from Kalshi's posted result")
    now = now or time.time()
    if now < t["close_ts"]:
        raise RiskRuleError(f"the window is still open ({(t['close_ts'] - now) / 60:.1f} min left)")
    result = result.lower()
    if result not in ("yes", "no"):
        raise ValueError("result must be yes or no")
    if not auto and not str(lesson).strip():
        raise ValueError("write a one-sentence lesson")
    won = result == t["side"]
    pnl, r = settle_pnl(won, t["contracts"], t["cost"])
    if bot:
        lesson = f"Auto BRTI rule: fair {t['prob_win']:.0%} vs {t['price'] * 100:.0f}¢ paid. Pillars not used."
    # a ticket opened just before the price fix can settle after it: it stays with the old, late-priced ones
    source = journal.AUTO_SOURCE if t.get("quotes") == "book" else journal.LATE_SOURCE
    row = journal.log(t["side"], t["score"], rule_followed, r, None if auto else emotion, "" if auto and not bot else lesson,
                      now=datetime.fromtimestamp(now), path=path, pnl_usd=pnl,
                      source=source if bot else "kalshi-auto" if auto else "kalshi", ticker=t["ticker"], prob_win=t.get("prob_win"),
                      result=result)
    _path(path).unlink()
    return {"row": row, "won": won, "pnl": pnl, "r": r, "ticket": t}


async def settle_due(fetch_result, now: float | None = None, path: Path | None = None) -> dict | None:
    """If the open ticket is a live one whose window has closed and Kalshi has posted the result, log it.
    `fetch_result(ticker)` is an async function returning 'yes', 'no' or None (not posted yet).
    Simulated tickets are left for you to settle by hand. Returns what `settle` returns, or None."""
    t = ticket(path)
    now = now or time.time()
    if not t or t.get("sim") or now < t["close_ts"]:
        return None
    try:
        res = await fetch_result(t["ticker"])
    except Exception:  # noqa: BLE001  Kalshi didn't answer: try again on the next check
        return None
    if res not in ("yes", "no") or ticket(path) != t:       # not posted yet, or settled by hand meanwhile
        return None
    return settle(res, True, None, "", now=now, path=path, auto=True)
