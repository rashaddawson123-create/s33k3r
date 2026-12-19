"""Paper-trade journal (CSV) and the session state worked out from it.

Each reported outcome is one row:
Date/Time | Direction (long/short, or Kalshi yes/no) | Confluence Score | Rule Followed | R-Multiple | P&L $ | Emotional State (1–5) | Lesson

The day is the computer's local calendar day. Today's P&L and today's losing streak decide the lock,
so a new day starts unlocked. Equity = starting balance + every P&L logged so far.
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime
from pathlib import Path

from .. import config
from .risk import RiskConfig, lock_status

FIELDS = ["date_time", "direction", "score", "rule_followed", "r_multiple", "pnl_usd", "emotion", "lesson"]
DEFAULT_ACCOUNT = {"start_equity": 1000.0, "risk_pct": 1.0, "daily_loss_pct": 2.0, "max_consec_losses": 2}


def folder() -> Path:
    return Path(os.environ.get("S33K3R_SPOT_DIR") or config.ROOT / "data" / "spot")


def load_account(path: Path | None = None) -> dict:
    p = (path or folder()) / "account.json"
    return {**DEFAULT_ACCOUNT, **(json.loads(p.read_text()) if p.exists() else {})}


def save_account(acct: dict, path: Path | None = None) -> None:
    d = path or folder()
    d.mkdir(parents=True, exist_ok=True)
    (d / "account.json").write_text(json.dumps({**DEFAULT_ACCOUNT, **acct}, indent=2))


def rows(path: Path | None = None) -> list[dict]:
    p = (path or folder()) / "journal.csv"
    if not p.exists():
        return []
    with p.open(newline="") as f:
        return list(csv.DictReader(f))


def state(now: datetime | None = None, path: Path | None = None) -> dict:
    """Equity, today's P&L and losing streak, trade count and whether the session is locked."""
    now = now or datetime.now()
    acct, rs = load_account(path), rows(path)
    equity = acct["start_equity"] + sum(float(r["pnl_usd"]) for r in rs)
    today = [r for r in rs if r["date_time"][:10] == now.strftime("%Y-%m-%d")]
    streak = 0
    for r in reversed(today):
        if float(r["r_multiple"]) < 0:
            streak += 1
        else:
            break
    day_pnl = sum(float(r["pnl_usd"]) for r in today)
    # limits are measured on the day's starting equity so a loss doesn't shrink its own limit
    cfg = RiskConfig(equity=max(equity - day_pnl, 1e-6), risk_pct=acct["risk_pct"],
                     daily_loss_pct=acct["daily_loss_pct"], max_consec_losses=int(acct["max_consec_losses"]))
    locked, why = lock_status(cfg, day_pnl, streak)
    return {"equity": equity, "day_pnl": day_pnl, "trades_today": len(today), "streak": streak,
            "locked": locked, "lock_reason": why, "cfg": cfg,
            "risk_cfg": RiskConfig(equity=equity, risk_pct=acct["risk_pct"], daily_loss_pct=acct["daily_loss_pct"],
                                   max_consec_losses=int(acct["max_consec_losses"]))}


DIRECTIONS = ("long", "short", "yes", "no")   # spot long/short, Kalshi YES/NO


def log(direction: str, score: int, rule_followed: bool, r_multiple: float, emotion: int, lesson: str,
        now: datetime | None = None, path: Path | None = None, pnl_usd: float | None = None) -> dict:
    """Append one outcome. Spot: P&L = R × the 1R dollar amount at today's starting equity.
    Kalshi passes its real P&L (`pnl_usd`) with R = P&L ÷ stake, since the stake can be a little under 1R."""
    if direction not in DIRECTIONS:
        raise ValueError("direction must be long, short, yes or no")
    if not 0 <= score <= 4:
        raise ValueError("confluence score is 0–4")
    if not 1 <= emotion <= 5:
        raise ValueError("emotional state is 1–5")
    now = now or datetime.now()
    st = state(now, path)
    row = {"date_time": now.strftime("%Y-%m-%d %H:%M"), "direction": direction, "score": score,
           "rule_followed": "Y" if rule_followed else "N", "r_multiple": f"{r_multiple:.2f}",
           "pnl_usd": f"{r_multiple * st['cfg'].risk_usd if pnl_usd is None else pnl_usd:.2f}", "emotion": emotion, "lesson": lesson.strip()}
    d = path or folder()
    d.mkdir(parents=True, exist_ok=True)
    p = d / "journal.csv"
    new = not p.exists()
    with p.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)
    return row
