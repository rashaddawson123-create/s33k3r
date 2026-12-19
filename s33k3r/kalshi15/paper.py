"""One open paper ticket at a time, then its result into the shared journal.

    take    record the BUY YES / BUY NO the engine just gave (refused on NO TRADE, when locked, or when a
            ticket is already open: one setup at a time, no stacking, no revenge trades)
    settle  after the window closes: Kalshi's result (or the one you type) → P&L, R = P&L ÷ stake → journal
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
    d = path or journal.folder()
    d.mkdir(parents=True, exist_ok=True)
    _path(path).write_text(json.dumps(t, indent=2))
    return t


def cancel(now: float | None = None, path: Path | None = None) -> dict:
    t = ticket(path)
    if not t:
        raise RiskRuleError("no open paper ticket")
    if (now or time.time()) >= t["close_ts"]:
        raise RiskRuleError("the window has closed: settle the ticket instead (a result can't be cancelled)")
    _path(path).unlink()
    return t


def settle(result: str, rule_followed: bool, emotion: int, lesson: str, now: float | None = None,
           path: Path | None = None) -> dict:
    """Log the open ticket's outcome. `result` is how the window settled: 'yes' or 'no'."""
    t = ticket(path)
    if not t:
        raise RiskRuleError("no open paper ticket")
    now = now or time.time()
    if now < t["close_ts"]:
        raise RiskRuleError(f"the window is still open ({(t['close_ts'] - now) / 60:.1f} min left)")
    result = result.lower()
    if result not in ("yes", "no"):
        raise ValueError("result must be yes or no")
    if not str(lesson).strip():
        raise ValueError("write a one-sentence lesson")
    won = result == t["side"]
    pnl, r = settle_pnl(won, t["contracts"], t["cost"])
    row = journal.log(t["side"], t["score"], rule_followed, r, emotion, lesson,
                      now=datetime.fromtimestamp(now), path=path, pnl_usd=pnl)
    _path(path).unlink()
    return {"row": row, "won": won, "pnl": pnl, "r": r, "ticket": t}
