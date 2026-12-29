"""Paper-trade journal (CSV) and the session state worked out from it.

Each reported outcome is one row:
Date/Time | Direction (long/short, or Kalshi yes/no) | Confluence Score | Rule Followed | R-Multiple | P&L $ | Emotional State (1–5) | Lesson
plus, for Kalshi tickets, where the row came from (source), the ticker, the engine's chance of winning and
how the window settled, so results can be checked for calibration.

source: "manual"      typed in by hand (spot results, or anything logged from the form)
        "kalshi"      a paper ticket settled by hand
        "kalshi-auto" a paper ticket the app settled itself from Kalshi's posted result; emotion and lesson
                      stay blank until you add them ("notes to add")
        "brti-book"   a ticket the auto paper trader opened and settled itself (kalshi15/auto.py), at order book
                      prices: no emotion, no pillar score
        "brti-auto"   the same from before the price fix, when entries used late prices. Kept, but left out of the
                      stats, the bot's results and the count toward 100

Rows are never edited except to add those notes. A typed-in row can be deleted (with a reason, kept in
journal_deleted.csv); a row logged from a Kalshi ticket can't, and nothing can be deleted to get out of
today's lock.

The day is the computer's local calendar day. Today's P&L and today's losing streak decide the lock,
so a new day starts unlocked. Equity = starting balance + every P&L logged so far. The auto paper trader's rows
(both kinds) are left out of all of that: it has its own paper balance, so its losses never lock your session.
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime
from pathlib import Path

from .. import config
from .risk import RiskConfig, lock_status

FIELDS = ["date_time", "direction", "score", "rule_followed", "r_multiple", "pnl_usd", "emotion", "lesson",
          "source", "ticker", "prob_win", "result"]
BASE_FIELDS = FIELDS[:8]           # the columns every journal has had (older files stop here)
TICKET_SOURCES = ("kalshi", "kalshi-auto")
LATE_SOURCE = "brti-auto"          # the auto trader's tickets from before the price fix: their entry prices were late
AUTO_SOURCE = "brti-book"
BOT_SOURCES = (LATE_SOURCE, AUTO_SOURCE)   # kept out of TICKET_SOURCES: a different strategy, never compared with the backtest
GOAL_PROFITABLE = 100              # profitable paper trades (rules followed) before real money is even discussed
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
    """Every row, oldest first, with all FIELDS present (older files get "manual" and blanks)."""
    p = (path or folder()) / "journal.csv"
    if not p.exists():
        return []
    with p.open(newline="") as f:
        out = [{k: (r.get(k) or "") for k in FIELDS} for r in csv.DictReader(f)]
    for r in out:
        r["source"] = r["source"] or "manual"
    return out


def _write_all(rs: list[dict], path: Path | None = None) -> None:
    d = path or folder()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "journal.csv.tmp"
    with tmp.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rs)
    tmp.replace(d / "journal.csv")


def state(now: datetime | None = None, path: Path | None = None) -> dict:
    """Equity, today's P&L and losing streak, trade count and whether the session is locked."""
    now = now or datetime.now()
    acct, rs = load_account(path), [r for r in rows(path) if r["source"] not in BOT_SOURCES]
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


def log(direction: str, score: int, rule_followed: bool, r_multiple: float, emotion: int | None, lesson: str,
        now: datetime | None = None, path: Path | None = None, pnl_usd: float | None = None,
        source: str = "manual", ticker: str = "", prob_win: float | None = None, result: str = "") -> dict:
    """Append one outcome. Spot: P&L = R × the 1R dollar amount at today's starting equity.
    Kalshi passes its real P&L (`pnl_usd`) with R = P&L ÷ stake, since the stake can be a little under 1R.
    Only an auto-settled Kalshi row may leave emotion and lesson blank (you add them afterwards)."""
    if direction not in DIRECTIONS:
        raise ValueError("direction must be long, short, yes or no")
    if not 0 <= score <= 4:
        raise ValueError("confluence score is 0–4")
    pending = source in ("kalshi-auto", *BOT_SOURCES)
    if not (pending and emotion is None) and not (emotion is not None and 1 <= emotion <= 5):
        raise ValueError("emotional state is 1–5")
    now = now or datetime.now()
    st = state(now, path)
    row = {"date_time": now.strftime("%Y-%m-%d %H:%M"), "direction": direction, "score": score,
           "rule_followed": "Y" if rule_followed else "N", "r_multiple": f"{r_multiple:.2f}",
           "pnl_usd": f"{r_multiple * st['cfg'].risk_usd if pnl_usd is None else pnl_usd:.2f}",
           "emotion": "" if emotion is None else emotion, "lesson": (lesson or "").strip(),
           "source": source, "ticker": ticker, "prob_win": "" if prob_win is None else f"{prob_win:.4f}",
           "result": result}
    d = path or folder()
    d.mkdir(parents=True, exist_ok=True)
    p = d / "journal.csv"
    if p.exists():
        with p.open(newline="") as f:
            header = next(csv.reader(f), [])
        if header != FIELDS:                       # older journal: rewrite it once with the new columns
            _write_all(rows(path), path)
    new = not p.exists()
    with p.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)
    return {k: str(v) for k, v in row.items()}


def _find(index: int, date_time: str, path: Path | None) -> tuple[list[dict], dict]:
    """The row at `index` (0 = oldest), checked against its date/time so a stale page can't hit the wrong row."""
    rs = rows(path)
    if not 0 <= index < len(rs) or rs[index]["date_time"] != date_time:
        raise ValueError("that journal row has changed: reload the page and try again")
    return rs, rs[index]


def delete(index: int, date_time: str, reason: str, now: datetime | None = None, path: Path | None = None) -> dict:
    """Remove a typed-in row (a test or a typo). Kept in journal_deleted.csv with the reason.
    Refused for rows logged from a Kalshi ticket, and for today's losses while the session is locked."""
    from .risk import RiskRuleError
    if not str(reason).strip():
        raise ValueError("say why the row is being deleted (e.g. 'test entry')")
    rs, r = _find(index, date_time, path)
    if r["source"] in (*TICKET_SOURCES, *BOT_SOURCES):
        raise RiskRuleError("this row was logged from a Kalshi paper ticket's real result: it stays in the journal")
    now = now or datetime.now()
    st = state(now, path)
    if st["locked"] and r["date_time"][:10] == now.strftime("%Y-%m-%d") and float(r["r_multiple"]) < 0:
        raise RiskRuleError("the session is locked: deleting today's loss would undo the lock. "
                            "SESSION LOCKED — STEP AWAY")
    d = path or folder()
    bin_ = d / "journal_deleted.csv"
    new = not bin_.exists()
    with bin_.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS + ["deleted_at", "reason"])
        if new:
            w.writeheader()
        w.writerow({**r, "deleted_at": now.strftime("%Y-%m-%d %H:%M"), "reason": str(reason).strip()})
    _write_all(rs[:index] + rs[index + 1:], path)
    return r


def annotate(index: int, date_time: str, emotion: int, lesson: str, rule_followed: bool | None = None,
             path: Path | None = None) -> dict:
    """Add the emotion and lesson to a row the app logged by itself. Results are never edited."""
    if not 1 <= int(emotion) <= 5:
        raise ValueError("emotional state is 1–5")
    if not str(lesson).strip():
        raise ValueError("write a one-sentence lesson")
    rs, r = _find(index, date_time, path)
    if r["emotion"]:
        raise ValueError("this row already has its notes")
    r.update(emotion=str(int(emotion)), lesson=str(lesson).strip())
    if rule_followed is not None:
        r["rule_followed"] = "Y" if rule_followed else "N"
    _write_all(rs, path)
    return r


def stats(rs: list[dict] | None = None, path: Path | None = None) -> dict:
    """Win rate, average R and progress toward GOAL_PROFITABLE, overall and per mode (Kalshi / spot).
    The auto trader's tickets from before the price fix are left out of every number: only `late` counts them."""
    rs = rows(path) if rs is None else rs
    late = sum(x["source"] == LATE_SOURCE for x in rs)
    rs = [x for x in rs if x["source"] != LATE_SOURCE]

    def block(xs: list[dict]) -> dict:
        r = [float(x["r_multiple"]) for x in xs]
        wins = [v for v in r if v > 0]
        losses = [v for v in r if v < 0]
        emo = [int(x["emotion"]) for x in xs if str(x["emotion"]).strip()]
        streak = worst = 0
        for v in r:
            streak = streak + 1 if v < 0 else 0
            worst = max(worst, streak)
        return {"trades": len(xs), "wins": len(wins), "losses": len(losses),
                "win_rate": len(wins) / len(xs) if xs else None,
                "avg_r": sum(r) / len(r) if r else None, "total_r": sum(r),
                "avg_win_r": sum(wins) / len(wins) if wins else None,
                "avg_loss_r": sum(losses) / len(losses) if losses else None,
                "pnl": sum(float(x["pnl_usd"]) for x in xs),
                "rule_followed_pct": sum(x["rule_followed"] == "Y" for x in xs) / len(xs) if xs else None,
                "avg_emotion": sum(emo) / len(emo) if emo else None, "worst_streak": worst}

    out = block(rs)
    good = sum(1 for x in rs if float(x["r_multiple"]) > 0 and x["rule_followed"] == "Y")
    out.update(late=late, profitable_rule_followed=good, goal=GOAL_PROFITABLE, goal_pct=min(good / GOAL_PROFITABLE, 1.0),
               notes_to_add=sum(1 for x in rs if not str(x["emotion"]).strip() and x["source"] not in BOT_SOURCES),
               kalshi=block([x for x in rs if x["direction"] in ("yes", "no")]),
               spot=block([x for x in rs if x["direction"] in ("long", "short")]))
    return out
