"""Paper tickets vs the backtest: is real paper trading matching what the backtest promised?

Compares your Kalshi paper tickets in the journal with the live rules in the last saved backtest (its
unseen test stretch when there is one, since that's the honest number). If your win rate falls well below
the backtest's (more than 2 standard errors), the panel says so early.

Also shows the gate in the project rules: real-money trading isn't even discussed until 100+ profitable
paper trades with the rules followed. This module only reads; nothing here can place an order.
"""
from __future__ import annotations

import math
from pathlib import Path

from ..spot import journal
from . import backtest

MIN_TICKETS = 20          # below this, any comparison is noise
RECENT = 20


def _paper(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"trades": 0}
    r = [float(x["r_multiple"]) for x in rows]
    pnl = [float(x["pnl_usd"]) for x in rows]
    wins = sum(v > 0 for v in r)
    pw = [float(x["prob_win"]) for x in rows if x["prob_win"]]
    recent = r[-RECENT:]
    return {"trades": n, "wins": wins, "win_rate": wins / n, "pnl": sum(pnl), "pnl_per_trade": sum(pnl) / n,
            "avg_r": sum(r) / n, "avg_engine": sum(pw) / len(pw) if pw else None,
            "recent_trades": len(recent), "recent_win_rate": sum(v > 0 for v in recent) / len(recent)}


def compare(path: Path | None = None, report: dict | None = None) -> dict:
    rows = [x for x in journal.rows(path) if x["source"] in journal.TICKET_SOURCES]
    paper = _paper(rows)
    rep = report if report is not None else backtest.saved()
    bt, label = None, None
    if rep:
        wf = rep.get("walk_forward") or {}
        if wf.get("live_test", {}).get("trades"):
            bt, label = wf["live_test"], "backtest, unseen last third"
        else:
            bt = next((s for s in rep.get("strategies", []) if s.get("live")), None)
            label = "backtest, whole period"
    st = journal.stats(path=path)
    gate = {"profitable_rule_followed": st["profitable_rule_followed"], "goal": st["goal"],
            "reached": st["profitable_rule_followed"] >= st["goal"], "live_orders": False}
    out = {"paper": paper, "backtest": bt, "backtest_label": label, "gate": gate, "status": "", "z": None}
    if not bt or not bt.get("trades"):
        out["status"] = "No backtest saved yet: run  python -m s33k3r.kalshi15 backtest  to get the numbers to compare with."
        return out
    if paper["trades"] < MIN_TICKETS:
        out["status"] = (f"{paper['trades']} paper ticket(s) so far. The comparison means something from {MIN_TICKETS}; "
                         f"the backtest expects about {bt['win_rate']:.0%} wins and {bt['pnl_per_trade']:+.2f}$ per ticket.")
        return out
    p = bt["win_rate"]
    z = (paper["wins"] - paper["trades"] * p) / math.sqrt(paper["trades"] * p * (1 - p)) if 0 < p < 1 else 0.0
    out["z"] = z
    if z < -2:
        out["status"] = (f"Paper win rate {paper['win_rate']:.0%} is well below the backtest's {p:.0%} (more than luck "
                         "explains). The edge may have faded, or fills are worse than assumed. Re-run the backtest on recent days.")
    elif z < -1:
        out["status"] = f"Paper win rate {paper['win_rate']:.0%} is a bit under the backtest's {p:.0%}. Watch it."
    else:
        out["status"] = f"Paper results are in line with the backtest ({paper['win_rate']:.0%} vs {p:.0%} wins)."
    return out
