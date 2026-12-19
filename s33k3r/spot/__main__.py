"""S33K3R v2 command line (paper trading).

    python -m s33k3r.spot check [--news-clear] [--sim] [--json]
    python -m s33k3r.spot result --direction long --score 4 --r -1 --rule-followed y --emotion 2 --lesson "..."
    python -m s33k3r.spot status
    python -m s33k3r.spot account --balance 1000 --risk-pct 1.0 --daily-loss-pct 2.0
    python -m s33k3r.spot serve [--port 8000] [--sim]      # web dashboard on http://127.0.0.1:8000
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from . import card, data, journal
from .risk import RiskConfig, RiskRuleError
from .verdict import evaluate


def _check(a) -> int:
    st = journal.state()
    if st["locked"]:
        v = evaluate({}, st["risk_cfg"], locked=True, lock_reason=st["lock_reason"])
    else:
        try:
            d = data.simulated() if a.sim else asyncio.run(data.fetch_all())
        except data.CandleError as e:
            print(f"No candles from any exchange ({e}). Check the connection and try again.", file=sys.stderr)
            return 1
        v = evaluate(d, st["risk_cfg"], news_clear=a.news_clear)
    if a.json:
        print(json.dumps({"call": v.call, "score": v.score, "price": v.price, "missing": v.missing,
                          "wait_for": v.wait_for, "plan": v.plan, "size": v.size, "lock_reason": v.lock_reason,
                          "pillars": [{"name": p.name, "passed": p.passed, "reason": p.reason} for p in v.pillars]},
                         indent=2, default=str))
    else:
        if a.sim:
            print("(SIMULATED candles: for trying the command, not a real market read)\n")
        elif d.get("source") and d["source"] != "Coinbase":
            print(f"(Coinbase didn't answer; candles from {d['source']})\n")
        print(card.render(v, st))
    return 0


def _result(a) -> int:
    row = journal.log(a.direction, a.score, a.rule_followed.lower().startswith("y"), a.r, a.emotion, a.lesson)
    print("Logged: " + " | ".join(str(row[k]) for k in journal.FIELDS))
    st = journal.state()
    if st["locked"]:
        print(f"\nSESSION LOCKED — STEP AWAY ({st['lock_reason']})")
    return 0


def _status(_a) -> int:
    st = journal.state()
    c = st["risk_cfg"]
    print(f"Paper equity ${st['equity']:,.2f} · 1R = ${c.risk_usd:,.2f} ({c.risk_pct:g}%) · "
          f"daily limit {st['cfg'].daily_loss_pct:g}% (${st['cfg'].daily_loss_usd:,.2f})")
    print(f"Today: {st['trades_today']} trade(s), P&L {st['day_pnl']:+,.2f}, losing streak {st['streak']}")
    print(f"SESSION LOCKED — STEP AWAY ({st['lock_reason']})" if st["locked"] else "Session open.")
    rs = journal.rows()[-10:]
    if rs:
        print("\nLast trades:\n" + "\n".join(" | ".join(r[k] for k in journal.FIELDS) for r in rs))
    return 0


def _account(a) -> int:
    acct = journal.load_account()
    for key, val in (("start_equity", a.balance), ("risk_pct", a.risk_pct), ("daily_loss_pct", a.daily_loss_pct)):
        if val is not None:
            acct[key] = val
    RiskConfig(equity=acct["start_equity"], risk_pct=acct["risk_pct"], daily_loss_pct=acct["daily_loss_pct"])
    journal.save_account(acct)
    print(json.dumps(acct, indent=2))
    return 0


def _serve(a) -> int:
    from .web import serve
    serve(a.host, a.port, a.sim)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m s33k3r.spot", description="S33K3R v2 spot BTC/USD confluence check")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="check the live BTC/USD setup and print the verdict card")
    c.add_argument("--news-clear", action="store_true", help="you checked: no major macro news in the next hour")
    c.add_argument("--sim", action="store_true", help="use simulated candles (offline demo)")
    c.add_argument("--json", action="store_true")
    r = sub.add_parser("result", help="log a paper-trade outcome to the journal")
    r.add_argument("--direction", required=True, choices=["long", "short"])
    r.add_argument("--score", type=int, required=True, help="confluence score 0–4")
    r.add_argument("--r", type=float, required=True, help="R-multiple result, e.g. 2 or -1")
    r.add_argument("--rule-followed", default="y")
    r.add_argument("--emotion", type=int, required=True, help="emotional state 1 (calm) – 5 (tilted)")
    r.add_argument("--lesson", required=True)
    sub.add_parser("status", help="equity, today's P&L and lock state")
    s = sub.add_parser("account", help="set the paper account (balance, risk %, daily loss %)")
    s.add_argument("--balance", type=float)
    s.add_argument("--risk-pct", type=float)
    s.add_argument("--daily-loss-pct", type=float)
    w = sub.add_parser("serve", help="open the web dashboard (http://127.0.0.1:8000)")
    w.add_argument("--port", type=int, default=8000)
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--sim", action="store_true", help="start on simulated candles (offline demo)")
    a = ap.parse_args(argv)
    try:
        return {"check": _check, "result": _result, "status": _status, "account": _account, "serve": _serve}[a.cmd](a)
    except (RiskRuleError, ValueError) as e:
        print(f"Refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
