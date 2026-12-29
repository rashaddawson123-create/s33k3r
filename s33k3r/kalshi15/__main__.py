"""S33K3R v2 · Kalshi 15-minute mode command line (paper trading only, never places orders).

    python -m s33k3r.kalshi15 check [--sim] [--json]                   # verdict card for the window open now
    python -m s33k3r.kalshi15 take  [--sim]                            # re-check; on BUY, record a paper ticket
    python -m s33k3r.kalshi15 settle --emotion 2 --lesson "..." [--result yes|no] [--rule-followed y]
    python -m s33k3r.kalshi15 cancel                                   # drop a ticket you didn't take (window still open)
    python -m s33k3r.kalshi15 status                                   # account, lock and the open ticket
    python -m s33k3r.kalshi15 calibration                              # engine chance vs how often it won
    python -m s33k3r.kalshi15 backtest [--days 90] [--no-download] [--apply]   # would the rules have made money?
    python -m s33k3r.kalshi15 backtest --all                           # everything since the series launched
    python -m s33k3r.kalshi15 research                                 # which edge ideas hold up out of sample
    python -m s33k3r.kalshi15 accuracy [--since 2018]                  # multi-year accuracy, by bull/bear/crash
    python -m s33k3r.kalshi15 track                                    # paper tickets vs the backtest
    python -m s33k3r.kalshi15 settings [--engine-weight 0.5] [--min-edge 3]     # engine vs Kalshi blend, edge rule
    python -m s33k3r.kalshi15 alerts --setup | --test | --off          # phone alerts: recording stopped, and 4/4 (ntfy)
    python -m s33k3r.kalshi15 watch                                    # check every 20s without the browser
    python -m s33k3r.kalshi15 serve [--port 8000] [--sim] [--auto]     # dashboard; --auto = v2 paper trades by itself
    python -m s33k3r.kalshi15 auto [--off]                             # the auto paper trader's results
    python -m s33k3r.kalshi15 golive                                   # what still keeps real money locked
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

from ..spot import __main__ as spot_cli
from ..spot import data as spot_data
from ..spot import journal
from ..spot.risk import RiskRuleError
from . import alerts, assets, auto, calibration, card, data, golive, market, news, paper, recording, research, settings
from .verdict import KVerdict, evaluate


def _auto_settle() -> None:
    """Log a finished live ticket once Kalshi has posted its result, so the P&L and the lock count now."""
    try:
        out = asyncio.run(paper.settle_due(market.fetch_result))
    except Exception:  # noqa: BLE001
        return
    if out:
        print(f"Auto-logged your paper ticket on {out['ticket']['ticker']}: window settled "
              f"{out['row']['result'].upper()}, you {'WON' if out['won'] else 'LOST'} {out['pnl']:+.2f} ({out['r']:+.2f}R).\n"
              "Add your emotion and lesson: python -m s33k3r.spot journal (then --notes N --emotion .. --lesson ..)\n")


def _verdict(a) -> tuple[KVerdict | None, dict]:
    if not getattr(a, "sim", False):
        _auto_settle()
    st = journal.state()
    if st["locked"]:
        return evaluate({}, st["risk_cfg"], locked=True, lock_reason=st["lock_reason"]), st
    try:
        d = data.simulated(asset=a.asset) if a.sim else asyncio.run(data.fetch_all(asset=a.asset))
    except (spot_data.CandleError, data.KalshiError) as e:
        print(f"No data ({e}). Check the connection and try again, or add --sim for a demo.", file=sys.stderr)
        return None, st
    v = evaluate(d, st["risk_cfg"], **settings.evaluate_kwargs(),
                 events=news.extra_events())
    if not a.sim:
        calibration.record(v.plan, v.call, v.score)
        try:
            if asyncio.run(alerts.notify_buy(v)):
                print("(4/4: phone alert sent)\n")
        except Exception:  # noqa: BLE001  an alert problem never blocks the verdict
            pass
    return v, st


def _check(a) -> int:
    v, st = _verdict(a)
    if v is None:
        return 1
    if a.json:
        print(json.dumps({"call": v.call, "score": v.score, "price": v.price, "missing": v.missing,
                          "wait_for": v.wait_for, "plan": v.plan, "lock_reason": v.lock_reason,
                          "pillars": [{"name": p.name, "passed": p.passed, "reason": p.reason} for p in v.pillars]},
                         indent=2, default=str))
        return 0
    if a.sim:
        print("(SIMULATED market: for trying the command, not a real read)\n")
    print(card.render(v, st, assets.get(a.asset).name))
    if v.call.startswith("BUY"):
        es = research.edge_status()
        if not es["proven"]:
            print(f"\nUNPROVEN EDGE: these rules haven't beaten Kalshi on unseen days ({es['summary']}). "
                  "Practice ticket only.")
    t = paper.ticket()
    if t:
        print(f"\nOpen paper ticket: {t['contracts']} × {t['side'].upper()} on {t['ticker']} (settle it after the close)")
    return 0


def _take(a) -> int:
    v, st = _verdict(a)
    if v is None:
        return 1
    print(card.render(v, st, assets.get(a.asset).name))
    t = paper.take(v, sim=a.sim)
    print(f"\nPaper ticket recorded: {t['contracts']} × {t['side'].upper()} on {t['ticker']} at "
          f"{t['price'] * 100:.0f}¢, cost ${t['cost']:.2f}. Settle after "
          f"{time.strftime('%H:%M', time.localtime(t['close_ts']))}: python -m s33k3r.kalshi15 settle ...")
    return 0


def _settle(a) -> int:
    t = paper.ticket()
    if not t:
        raise RiskRuleError("no open paper ticket")
    res = a.result
    if not res:
        if t.get("sim"):
            raise RiskRuleError("simulated ticket: pass --result yes or --result no")
        res = asyncio.run(market.fetch_result(t["ticker"]))
        if not res:
            print("Kalshi hasn't posted the result yet (it can take a minute or two after the close). "
                  "Try again, or pass --result yes|no.", file=sys.stderr)
            return 1
    out = paper.settle(res, a.rule_followed.lower().startswith("y"), a.emotion, a.lesson)
    r = out["row"]
    print(f"Window settled {res.upper()}: you {'WON' if out['won'] else 'LOST'} {out['pnl']:+.2f} ({out['r']:+.2f}R)")
    print("Logged: " + " | ".join(str(r[k]) for k in journal.FIELDS))
    st = journal.state()
    if st["locked"]:
        print(f"\nSESSION LOCKED — STEP AWAY ({st['lock_reason']})")
    return 0


def _cancel(_a) -> int:
    t = paper.cancel()
    print(f"Cancelled the paper ticket on {t['ticker']}.")
    return 0


def _status(a) -> int:
    _auto_settle()
    spot_cli._status(a)
    t = paper.ticket()
    if t:
        print(f"\nOpen paper ticket: {t['contracts']} × {t['side'].upper()} on {t['ticker']} at {t['price'] * 100:.0f}¢ "
              f"(cost ${t['cost']:.2f}), window closes {time.strftime('%H:%M', time.localtime(t['close_ts']))}")
    return 0


def _print_calib(label: str, sc: dict) -> None:
    if not sc["n"]:
        print(f"{label}: nothing settled yet")
        return
    print(f"{label}: {sc['n']} checks, Brier {sc['brier']:.3f} (0.25 = coin flip, lower is better)")
    for b in sc["bins"]:
        print(f"   said {b['lo']:.0%}–{b['hi']:.0%}: avg {b['predicted']:.0%}, won {b['actual']:.0%} ({b['n']})")


def _calibration(_a) -> int:
    try:
        n = asyncio.run(calibration.resolve(market.fetch_result))
    except Exception:  # noqa: BLE001
        n = 0
    s = calibration.summary()
    w = s["watched"]
    print(f"Watched windows settled: {w['windows']} (+{n} just looked up, {w['pending']} waiting)")
    _print_calib("Engine", w["engine"])
    _print_calib("Kalshi price", w["market"])
    _print_calib("Your paper tickets", s["tickets"])
    return 0


def _backtest(a) -> int:
    from .. import config, history
    from . import backtest
    if a.all:
        a.days = ALL_DAYS
    if not a.no_download:
        print("Downloading settled Kalshi windows, their prices and ~6 weeks of BTC candles (first run: several "
              "minutes; later runs only fetch what's new)…")
        try:
            asyncio.run(history.run(a.days, quotes=True, warmup=backtest.H1_BARS * 3600 + 86400))
        except Exception as e:  # noqa: BLE001
            print(f"Download stopped ({e}). Replaying whatever is already saved.", file=sys.stderr)
    if not config.DB_PATH.exists():
        print("No history saved yet: run without --no-download first.", file=sys.stderr)
        return 1

    def progress(i, n):
        print(f"\r  replaying windows: {i}/{n}", end="", file=sys.stderr, flush=True)
    cur = settings.load()
    rep = backtest.run(days=a.days, budget=a.budget, min_h1=backtest.MIN_H1, progress=progress, slippage=a.slippage / 100,
                       weight=float(cur["engine_weight"]), min_edge=float(cur["min_edge"]), events=news.extra_events())
    print("\r", end="", file=sys.stderr)
    path = backtest.save(rep)
    print(backtest.render(rep))
    print(f"\nSaved to {path} (the dashboard's Backtest panel shows it).")
    wf = rep.get("walk_forward") or {}
    if a.apply:
        if wf.get("recommend"):
            c = wf["chosen"]
            settings.save({"engine_weight": c["weight"], "min_edge": max(c["threshold"], 0.01)})
            print(f"Applied: engine weight {c['weight']:g}, minimum edge {max(c['threshold'], 0.01) * 100:.0f}¢ "
                  "(it held up on the unseen third). Still paper only.")
        else:
            print("Not applied: the best settings on the first two-thirds didn't hold up on the unseen third. "
                  "Keeping the current ones.")
    return 0


def _alerts(a) -> int:
    if a.setup or a.topic or a.off:
        if not asyncio.run(recording.cancel()):          # held under the current topic, so before anything changes
            print("Couldn't reach ntfy to take back the pending check-in: ignore one \"may have stopped\" alert in the "
                  "next 20 minutes.")
    if a.setup or a.topic:
        s = alerts.setup(a.topic, a.server, buys=not a.recording_only)
        print(f"Alerts on, {'only when recording stops' if a.recording_only else 'when recording stops and at 4/4'}. Your private topic: {s['topic']}\n\n"
              "On your phone:\n  1. Install the free 'ntfy' app (App Store or Google Play).\n"
              f"  2. Tap + (Subscribe to topic), type  {s['topic']}  and tap Subscribe.\n"
              "  3. Back here, run:  python -m s33k3r.kalshi15 alerts --test\n\n"
              "Keep the topic name to yourself: anyone who knows it can read the alerts.")
    elif a.off:
        alerts.turn_off()
        print("Alerts off. Turn them back on with --setup (a new topic) or --topic NAME (keep yours).")
    elif a.test:
        s = alerts.settings()
        if not s["topic"]:
            raise RiskRuleError("alerts aren't set up yet: run  python -m s33k3r.kalshi15 alerts --setup")
        ok = asyncio.run(alerts.send("S33K3R test", "Test alert: if you can read this, alerts will reach you. "
                                     "Paper only.", priority="default", tags="white_check_mark"))
        print("Test alert sent. Check your phone." if ok else "ntfy refused the message. Check the topic name.")
        return 0 if ok else 1
    else:
        s = alerts.settings()
        print(f"Alerts {'OFF' if not s['on'] else 'ON' if s['buys'] else 'ON (recording only)'}" + (f" · topic {s['topic']} on {s['server']}" if s["topic"] else
                                                       " · not set up (run with --setup)"))
    return 0


def _watch(a) -> int:
    """Check every N seconds without the browser: auto-log finished tickets, alert on 4/4. Ctrl+C stops."""
    s = alerts.settings()
    print(f"Watching {assets.get(a.asset).name} Kalshi 15m windows every {a.every}s (paper only). "
          f"Phone alerts: {'ON' if s['on'] else 'OFF (run alerts --setup)'}. Ctrl+C to stop.")
    try:
        while True:
            v, st = _verdict(a)
            stamp = time.strftime("%H:%M:%S")
            if v is None:
                print(f"{stamp}  no data, retrying")
            elif v.call == "SESSION LOCKED":
                print(f"{stamp}  SESSION LOCKED — STEP AWAY ({v.lock_reason}). Stopping.")
                return 0
            else:
                left = f"{v.plan['secs_left'] / 60:.1f}m left" if v.plan else ""
                print(f"{stamp}  {v.call:<9} {v.score}/4  {left}  {'' if v.call.startswith('BUY') else v.missing[:90]}")
            time.sleep(a.every)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


ALL_DAYS = 3650.0          # "everything": the download starts at the series' first window anyway


def _accuracy(a) -> int:
    from . import accuracy
    y1 = a.to or time.gmtime().tm_year

    def progress(i, n):
        print(f"\r  Binance monthly files: {i}/{n}", end="", file=sys.stderr, flush=True)
    print(f"Multi-year accuracy test {a.since}–{y1}: downloads free Binance 1-minute history (~2.5 MB a month, "
          "first run only), then checks the price math and pillars 1–3 on every quarter hour. Takes a few minutes.")
    rep = accuracy.run(a.since, y1, workers=a.workers, download_progress=progress)
    print("\r", end="", file=sys.stderr)
    if not rep["checks"]:
        print("No candles downloaded: check your internet connection.", file=sys.stderr)
        return 1
    path = accuracy.save(rep)
    print(accuracy.render(rep))
    print(f"\nSaved to {path} (the dashboard's Multi-year accuracy panel shows it).")
    return 0


def _research(a) -> int:
    from .. import config
    if not config.DB_PATH.exists():
        print("No history saved yet: run  python -m s33k3r.kalshi15 backtest --days 90  first.", file=sys.stderr)
        return 1

    def progress(i, n):
        print(f"\r  replaying windows: {i}/{n}", end="", file=sys.stderr, flush=True)
    rep = research.run(days=a.days, progress=progress)
    print("\r", end="", file=sys.stderr)
    path = research.save(rep)
    print(research.render(rep))
    print(f"\nSaved to {path} (the dashboard's Edge research panel shows it).")
    return 0


def _settings(a) -> int:
    ch = {}
    if a.engine_weight is not None:
        ch["engine_weight"] = a.engine_weight
    if a.min_edge is not None:
        ch["min_edge"] = a.min_edge / 100
    s = settings.save(ch) if ch else settings.load()
    print(f"Engine weight {float(s['engine_weight']):g} (1 = engine only, lower = lean on Kalshi's price) · "
          f"minimum edge {float(s['min_edge']) * 100:.0f}¢ after fees. Paper only.")
    return 0


def _track(_a) -> int:
    from . import track
    t = track.compare()
    p, b, g = t["paper"], t["backtest"], t["gate"]
    if p["trades"]:
        print(f"Paper tickets: {p['trades']} · won {p['win_rate']:.0%} · {p['pnl_per_trade']:+.2f}$ per ticket · "
              f"last {p['recent_trades']}: {p['recent_win_rate']:.0%}")
    if b and b.get("trades"):
        print(f"{t['backtest_label'].capitalize()}: {b['trades']} tickets · won {b['win_rate']:.0%} · {b['pnl_per_trade']:+.2f}$ per ticket")
    print(t["status"])
    print(f"Profitable paper trades with the rules followed: {g['profitable_rule_followed']} / {g['goal']}. "
          "Live orders: OFF (paper only).")
    return 0


def _auto(a) -> int:
    if a.off:
        auto.save({"on": False})
    s, r = auto.load(), auto.results()
    print(f"Auto paper trader: {'ON (works while the dashboard is running)' if s['on'] else 'OFF'}")
    if r["trades"]:
        print(f"{r['trades']} tickets · won {r['win_rate']:.0%} · {r['pnl']:+.2f}$ total (paper balance ${r['balance']:,.2f}) · {r['pnl_per_trade']:+.2f}$ each"
              + (f" (95% range {r['ci_low']:+.2f} to {r['ci_high']:+.2f})" if r["ci_low"] is not None else
                 f" (too few to judge under {auto.MIN_FOR_RANGE})"))
    else:
        print("No tickets settled yet.")
    print(f"Missed (price gone before it could fill): {s['missed']}")
    if r["late"]:
        print(f"Not counted: {r['late']} older tickets opened at late prices, before the price fix.")
    return 0


def _golive(_a) -> int:
    g = golive.status()
    print("Real money: " + ("LOCKED" if g["locked"] else "conditions met"))
    for c in g["checks"]:
        print(f"  [{'x' if c['ok'] else ' '}] {c['name']}: {c['detail']}")
    print(f"When it unlocks: {g['limits']}. Order placing isn't built, so nothing can trade real money today.")
    return 0


def _serve(a) -> int:
    from ..spot.web import serve
    if a.auto:
        if a.sim:
            raise RiskRuleError("--auto needs live data: leave out --sim")
        auto.save({"on": True})
        print("Auto paper trader ON: it opens and settles paper tickets by itself. No real orders.")
    serve(a.host, a.port, a.sim)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m s33k3r.kalshi15",
                                 description="S33K3R v2 Kalshi 15-minute check (paper only, never places orders)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, hlp in (("check", "verdict card for the window open now"),
                      ("take", "re-check and, on BUY YES / BUY NO, record a paper ticket")):
        c = sub.add_parser(name, help=hlp)
        c.add_argument("--news-clear", action="store_true", help=argparse.SUPPRESS)   # old habit: accepted, does nothing
        c.add_argument("--sim", action="store_true", help="simulated market (offline demo)")
        c.add_argument("--asset", default=assets.DEFAULT, choices=list(assets.ASSETS))
        if name == "check":
            c.add_argument("--json", action="store_true")
    s = sub.add_parser("settle", help="log the open ticket's result to the journal")
    s.add_argument("--result", choices=["yes", "no"], help="how the window settled (default: ask Kalshi)")
    s.add_argument("--rule-followed", default="y")
    s.add_argument("--emotion", type=int, required=True, help="emotional state 1 (calm) – 5 (tilted)")
    s.add_argument("--lesson", required=True)
    sub.add_parser("cancel", help="drop a ticket you didn't take (only before the window closes)")
    sub.add_parser("status", help="equity, today's P&L, lock state and the open ticket")
    rs = sub.add_parser("research", help="test new ways to find an edge, out of sample (uses the backtest's history)")
    rs.add_argument("--days", type=float, default=None, help="only the last N days (default: everything downloaded)")
    ac = sub.add_parser("accuracy", help="multi-year test of the price math and pillars 1–3 on Binance history (no Kalshi prices)")
    ac.add_argument("--since", type=int, default=2018, help="first year (default 2018)")
    ac.add_argument("--to", type=int, default=None, help="last year (default this year)")
    ac.add_argument("--workers", type=int, default=None, help="parallel processes (default up to 4)")
    sub.add_parser("track", help="paper tickets vs the backtest, and progress to 100 profitable paper trades")
    se = sub.add_parser("settings", help="engine vs Kalshi-price blend and the minimum edge")
    se.add_argument("--engine-weight", type=float, help="0 < w ≤ 1; 1 = engine only (default)")
    se.add_argument("--min-edge", type=float, help="cents after fees, 1–10 (default 3)")
    al = sub.add_parser("alerts", help="phone alerts when recording stops, and at 4/4 (free ntfy app)")
    al.add_argument("--setup", action="store_true", help="make a private topic name and turn alerts on")
    al.add_argument("--topic", help="use this topic name instead of a random one")
    al.add_argument("--server", help=f"ntfy server (default {alerts.DEFAULT_SERVER})")
    al.add_argument("--test", action="store_true", help="send a test notification")
    al.add_argument("--recording-only", action="store_true", help="with --setup: alert when recording stops, not at 4/4")
    al.add_argument("--off", action="store_true", help="stop sending alerts")
    wt = sub.add_parser("watch", help="keep checking without the browser; alert on 4/4; auto-log tickets")
    wt.add_argument("--news-clear", action="store_true", help=argparse.SUPPRESS)
    wt.add_argument("--every", type=int, default=20, help="seconds between checks (default 20)")
    wt.add_argument("--asset", default=assets.DEFAULT, choices=list(assets.ASSETS))
    wt.set_defaults(sim=False)
    b = sub.add_parser("backtest", help="replay the 4 pillars and the 3¢ edge rule on past windows")
    b.add_argument("--days", type=float, default=90, help="how many days of windows (default 90)")
    b.add_argument("--all", action="store_true", help="everything since the series launched (first run: a long download)")
    b.add_argument("--slippage", type=float, default=1.0, help="cents worse than the quoted ask on each fill (default 1)")
    b.add_argument("--apply", action="store_true", help="save the engine weight / edge rule if the unseen test stretch backs it")
    b.add_argument("--no-download", action="store_true", help="use only what's already downloaded")
    b.add_argument("--budget", type=float, default=10.0, help="$ per ticket (default 10 = 1%% of $1,000)")
    sub.add_parser("calibration", help="does the engine's 70% win 70% of the time? (live checks + your tickets)")
    w = sub.add_parser("serve", help="open the dashboard (http://127.0.0.1:8000)")
    w.add_argument("--port", type=int, default=8000)
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--sim", action="store_true")
    w.add_argument("--auto", action="store_true", help="switch the auto paper trader on (paper only)")
    at = sub.add_parser("auto", help="the auto paper trader's switch and results")
    at.add_argument("--off", action="store_true", help="switch it off")
    sub.add_parser("golive", help="what still keeps real money locked")
    a = ap.parse_args(argv)
    cmds = {"check": _check, "take": _take, "settle": _settle, "cancel": _cancel, "status": _status, "calibration": _calibration, "backtest": _backtest, "alerts": _alerts, "settings": _settings, "track": _track, "research": _research, "accuracy": _accuracy, "watch": _watch, "auto": _auto, "golive": _golive, "serve": _serve}
    try:
        return cmds[a.cmd](a)
    except (RiskRuleError, ValueError) as e:
        print(f"Refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
