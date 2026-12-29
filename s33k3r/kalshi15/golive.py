"""The go-live lock: real money stays off until the evidence is there, and starts small.

There is no order code in this project. This module is the gate any future order code must pass through:
call `authorize(cost)` before every real order. It raises unless every condition below is met, and there is no
setting, flag or password that skips it.

Unlocks only when all three are true:
1. Proven edge     the second-by-second lab's fixed BRTI rule on 300+ recorded windows, after fees and slippage, with
                   its whole 95% range above zero
2. Practice        100 profitable paper trades with the rules followed (the project rule)
3. Paper profit    the auto trader's own paper tickets are in profit overall. 100 winners can still lose money if
                   the losers cost more, so the count alone isn't enough

Then the limits: 0.5% of equity and never more than $5 a ticket, one ticket at a time, and the same session lock.
The auto trader's paper tickets run without that lock and are left out of it, so real orders must never be logged under
the "brti-book" source: their losses have to count.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ..spot import journal
from ..spot.risk import RiskRuleError
from . import auto, paper, research

MIN_WINDOWS = 300
LIVE_RISK_PCT = 0.5
LIVE_MAX_TICKET = 5.00


def _edge(rep: dict | None) -> tuple[bool, str]:
    lab = (rep or {}).get("tick_lab") or {}
    if lab.get("quotes") != "book":      # a test run before the price fix used late prices: it proves nothing
        lab = {}
    n = lab.get("windows", 0)
    row = next((r for r in lab.get("rows", []) if r["rule"] == research.BRTI_RULE), None)
    if not row or row["se_cents"] is None:
        return False, f"{n} / {MIN_WINDOWS} recorded windows tested. Run: python -m s33k3r.kalshi15 research"
    lo, hi = (row["ev_cents"] + k * 1.96 * row["se_cents"] for k in (-1, 1))
    text = f"{n} / {MIN_WINDOWS} recorded windows tested, {row['ev_cents']:+.1f}¢ per contract (95% range {lo:+.1f}¢ to {hi:+.1f}¢)"
    return n >= MIN_WINDOWS and lo > 0, text


def status(path: Path | None = None, report: dict | None = None) -> dict:
    ok_edge, edge_text = _edge(report if report is not None else research.saved())
    st, r = journal.stats(path=path), auto.results(path)
    done, goal = st["profitable_rule_followed"], st["goal"]
    checks = [
        {"name": "Proven edge", "ok": ok_edge, "detail": edge_text},
        {"name": f"{goal} profitable paper trades", "ok": done >= goal, "detail": f"{done} / {goal}, rules followed"},
        {"name": "Auto trader in profit", "ok": r["trades"] > 0 and r["pnl"] > 0,
         "detail": f"{'−' if r['pnl'] < 0 else '+'}${abs(r['pnl']):.2f} over {r['trades']} paper ticket(s)"},
    ]
    equity = journal.state(path=path)["equity"]
    return {"locked": not all(c["ok"] for c in checks), "checks": checks,
            "max_ticket": round(max(0.0, min(equity * LIVE_RISK_PCT / 100, LIVE_MAX_TICKET)), 2),
            "limits": f"{LIVE_RISK_PCT:g}% of equity and at most ${LIVE_MAX_TICKET:.0f} a ticket, one at a time, "
                      "locked for the day after 2 losses in a row or the daily limit", "orders_built": False}


def authorize(cost: float, now: float | None = None, path: Path | None = None, report: dict | None = None) -> None:
    """Raise unless a real order costing `cost` dollars is allowed right now."""
    s = status(path, report)
    if s["locked"]:
        missing = ", ".join(c["name"] for c in s["checks"] if not c["ok"])
        raise RiskRuleError(f"real money is LOCKED: still missing {missing}")
    st = journal.state(datetime.fromtimestamp(now) if now else None, path)
    if st["locked"]:
        raise RiskRuleError(f"SESSION LOCKED — STEP AWAY ({st['lock_reason']})")
    if paper.ticket(path):
        raise RiskRuleError("a ticket is already open (one at a time)")
    if not 0 < cost <= s["max_ticket"]:
        raise RiskRuleError(f"${cost:.2f} is outside the live limit of ${s['max_ticket']:.2f} a ticket")
