"""Backtest the Kalshi 15-minute mode on past windows: would its BUY YES / BUY NO calls have made money?

    python -m s33k3r.kalshi15 backtest --days 30          # download what's missing, then replay
    python -m s33k3r.kalshi15 backtest --no-download      # replay what's already downloaded

For every settled KXBTC15M window, at each minute from 14 to 1 minutes left, it runs the exact live
verdict (`verdict.evaluate`, same four pillars, same sizing) on the 1-minute candles and the Kalshi YES
bid/ask from that minute. The first BUY in a window becomes a $10 paper ticket bought at the ask plus the
taker fee and held to Kalshi's real result. One ticket per window.

Then it asks:
  1. Does the 3¢ edge rule make money after fees? Same pillars with edge rules of 0, 1, 2, 3, 5 and 8¢.
  2. Do pillars 1–3 help? "Edge only" (no trend/buffer/momentum) and "pillars only" (no edge rule).
  3. Is the engine's chance honest? Calibration and Brier score of the engine vs Kalshi's own price.
  4. Luck? A 95% range on the average P&L per ticket. If it includes zero, the edge isn't proven.

What it can't know (so the real numbers will likely be a bit worse):
  - fills: it assumes you got the quoted ask at the minute's close, with no queue, no slippage, no partial
    fills, and that the quote was really there (Kalshi's history gives a 1-minute close, not the order book)
  - price: Coinbase 1-minute closes (Kraken/others if Coinbase is missing) stand in for Kalshi's settlement
    index (CF Benchmarks), and the live check's several-exchange median and freshness checks can't be replayed
  - news: pillar 4's macro-news tick can't be replayed, so every window counts as "news clear"; trades
    around CPI / FOMC days are included, which the live rules would have skipped
  - session rules: the daily -2% lock and the 2-loss lock aren't applied, so this shows the raw rule edge
  - one market regime: 30 days is one stretch of Bitcoin; an edge in a trending month can vanish in a quiet one
  - picking the best threshold from the sweep is fitting to the past; the live 3¢ rule was chosen in advance
"""
from __future__ import annotations

import bisect
import json
import math
import sqlite3
import time
from pathlib import Path

from .. import config, prices
from ..history import MINUTES
from ..spot import pillars as SP
from ..spot.risk import RiskConfig
from . import calibration
from . import pillars as K
from .risk import contracts_for, settle_pnl
from .verdict import evaluate

BUDGET = 10.0                     # $ per ticket: 1% of the $1,000 paper account
THRESHOLDS = (0.0, 0.01, 0.02, 0.03, 0.05, 0.08)
H1_BARS = 1000                    # hourly candles the live check loads (≈ 41 days)
MIN_H1 = 300                      # skip windows with less trend history than this (≈ 12.5 days)
M1_BARS = 120


def out_dir() -> Path:
    return config.ROOT / "data" / "backtest"


def load(db: sqlite3.Connection, since: float | None = None) -> tuple[list[dict], dict, list[dict]]:
    """(settled windows, {ticker: {secs_left: (yes_bid, yes_ask)}}, 1-minute bars oldest first)."""
    q = "SELECT ticker, open_ts, close_ts, strike, result FROM hist_windows WHERE result IN ('yes','no') AND strike > 0"
    ws = [dict(r) for r in db.execute(q + (" AND close_ts >= ?" if since else "") + " ORDER BY close_ts",
                                      [since] if since else [])]
    quotes: dict[str, dict[int, tuple]] = {}
    for r in db.execute("SELECT ticker, secs_left, yes_bid, yes_ask FROM hist_quotes"):
        quotes.setdefault(r[0], {})[int(r[1])] = (r[2], r[3])
    bars = [{"t": int(r[0]), "o": r[1], "h": r[2], "l": r[3], "c": r[4], "v": r[5] or 0.0}
            for r in db.execute("SELECT t, o, h, l, c, v FROM btc_1m ORDER BY t")]
    return ws, quotes, bars


def _stats(trades: list[dict], days: float) -> dict:
    n = len(trades)
    if not n:
        return {"trades": 0}
    pnl = [t["pnl"] for t in trades]
    mean = sum(pnl) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in pnl) / (n - 1)) if n > 1 else 0.0
    half = 1.96 * sd / math.sqrt(n) if n > 1 else None
    eq = peak = dd = 0.0
    streak = worst = 0
    for x in pnl:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        streak = streak + 1 if x < 0 else 0
        worst = max(worst, streak)
    wins = sum(t["won"] for t in trades)
    return {"trades": n, "wins": wins, "win_rate": wins / n, "avg_price": sum(t["price"] for t in trades) / n,
            "avg_engine": sum(t["prob_win"] for t in trades) / n, "pnl": sum(pnl), "pnl_per_trade": mean,
            "ci_low": None if half is None else mean - half, "ci_high": None if half is None else mean + half,
            "avg_r": sum(t["r"] for t in trades) / n, "max_drawdown": dd, "worst_streak": worst,
            "per_day": n / days if days else None, "staked": sum(t["cost"] for t in trades)}


def run(db_path: Path | None = None, days: float | None = None, budget: float = BUDGET,
        now: float | None = None, min_h1: int = MIN_H1, progress=None) -> dict:
    """Replay the rules over the downloaded history. Returns the report (also saved by `save`)."""
    db = sqlite3.connect(db_path or config.DB_PATH)
    db.row_factory = sqlite3.Row
    try:
        since = (now or time.time()) - days * 86400 if days else None
        ws, quotes, bars = load(db, since)
    finally:
        db.close()
    ts = [b["t"] for b in bars]
    h1_all = prices.aggregate([dict(b) for b in bars], 3600)
    h1_ts = [b["t"] for b in h1_all]
    cfg = RiskConfig()
    ctx_cache: dict[int, dict] = {}
    skipped = {"no_quotes": 0, "no_candles": 0, "short_history": 0}
    evals: list[dict] = []
    picks: dict[str, dict] = {}            # strategy -> {ticker: first qualifying eval}
    strategies = {f"edge ≥{th * 100:.0f}¢": th for th in THRESHOLDS}
    used = []

    for wi, w in enumerate(ws):
        if progress and wi % 200 == 0:
            progress(wi, len(ws))
        wq = quotes.get(w["ticker"])
        if not wq:
            skipped["no_quotes"] += 1
            continue
        j = bisect.bisect_right(h1_ts, w["open_ts"] - 3600)
        if j < min_h1:
            skipped["short_history"] += 1
            continue
        had = False
        for left in MINUTES:
            t_now = w["close_ts"] - left
            q = wq.get(left)
            if not q or (q[0] is None and q[1] is None):
                continue
            i = bisect.bisect_right(ts, t_now - 60)
            m1 = bars[max(0, i - M1_BARS):i]
            if len(m1) < 30 or m1[-1]["t"] != t_now - 60:      # data gap: the live check would refuse too
                continue
            jj = bisect.bisect_right(h1_ts, t_now - 3600)
            if jj not in ctx_cache:
                h1 = h1_all[max(0, jj - H1_BARS):jj]
                h4 = SP.closed(prices.aggregate([dict(b) for b in h1], 14400), 14400, t_now)
                ctx_cache[jj] = SP.htf_context(h1, h4)
            yb, ya = q
            mkt = {"ticker": w["ticker"], "open_ts": w["open_ts"], "close_ts": w["close_ts"],
                   "floor_strike": w["strike"], "yes_ask": ya if ya and 0 < ya < 1 else None,
                   "no_ask": round(1 - yb, 4) if yb and 0 < yb < 1 else None}
            c = m1[-1]["c"]
            d = {"m1": m1, "h1": [], "h4": [], "quotes": {"a": c, "b": c}, "market": mkt, "now": t_now}
            v = evaluate(d, cfg, news_clear=True, now=t_now, budget=budget, htf_ctx=ctx_cache[jj])
            p = v.plan
            had = True
            # pillar 4 without its edge test: everything else it checks (ask ≤90¢, time left, size)
            other4 = p["price"] is not None and K.edge(p["side"], p["prob_win"], p["price"], p, 1.0,
                                                       p["secs_left"], d["quotes"], 0, True).passed
            e = {"ticker": w["ticker"], "close_ts": w["close_ts"], "left": left, "prob_yes": p["prob_yes"], "prob_win": p["prob_win"],
                 "side": p["side"], "price": p["price"], "edge": p["edge"], "result": w["result"],
                 "market_yes": calibration.market_yes(mkt["yes_ask"], mkt["no_ask"]),
                 "p123": all(x.passed for x in v.pillars[:3]), "other4": other4, "live": v.call.startswith("BUY")}
            evals.append(e)
            for name, th in strategies.items():
                if e["p123"] and other4 and e["edge"] is not None and e["edge"] >= th:
                    picks.setdefault(name, {}).setdefault(w["ticker"], e)
            if other4 and e["edge"] is not None and e["edge"] >= 0.03:
                picks.setdefault("edge ≥3¢ only (no pillars 1–3)", {}).setdefault(w["ticker"], e)
            if e["p123"] and other4:
                picks.setdefault("pillars 1–3 only (no edge rule)", {}).setdefault(w["ticker"], e)
        if had:
            used.append(w)
        else:
            skipped["no_candles"] += 1

    span = (used[-1]["close_ts"] - used[0]["open_ts"]) / 86400 if used else 0.0

    def trade(e: dict) -> dict | None:
        size = contracts_for(budget, e["price"])
        if size["contracts"] < 1:
            return None
        won = e["result"] == e["side"]
        pnl, r = settle_pnl(won, size["contracts"], size["cost"])
        return {**e, "won": won, "pnl": pnl, "r": r, "cost": size["cost"], "contracts": size["contracts"]}

    order = [f"edge ≥{th * 100:.0f}¢" for th in THRESHOLDS] + ["edge ≥3¢ only (no pillars 1–3)",
                                                               "pillars 1–3 only (no edge rule)"]
    results = []
    for name in order:
        tr = [t for t in (trade(e) for e in sorted(picks.get(name, {}).values(), key=lambda x: x["close_ts"])) if t]
        results.append({"name": name, "live": name == "edge ≥3¢", **_stats(tr, span)})
    eng = calibration.score([(e["prob_yes"], int(e["result"] == "yes")) for e in evals])
    mkt = calibration.score([(e["market_yes"], int(e["result"] == "yes")) for e in evals if e["market_yes"] is not None])
    rep = {"ran_at": time.time(), "windows": len(used), "evals": len(evals), "days": span, "budget": budget,
           "first": used[0]["open_ts"] if used else None, "last": used[-1]["close_ts"] if used else None,
           "skipped": skipped, "strategies": results,
           "calibration": {"engine": eng, "market": mkt}, "yes_rate": (sum(w["result"] == "yes" for w in used) / len(used)) if used else None}
    rep["verdict"] = verdict(rep)
    return rep


def verdict(rep: dict) -> list[str]:
    """Plain-English reading, deliberately cautious."""
    out = []
    live = next((s for s in rep["strategies"] if s["live"]), {"trades": 0})
    if rep["windows"] == 0:
        return ["No usable windows. Download history first (run without --no-download)."]
    n = live.get("trades", 0)
    if n < 30:
        out.append(f"The live rules (4/4, edge ≥3¢) fired only {n} time(s) in {rep['windows']} windows: "
                   "far too few to say whether the edge is real. Download more days.")
    elif live["ci_low"] is not None and live["ci_low"] > 0:
        out.append(f"The live rules made {live['pnl']:+.2f}$ over {n} tickets ({live['pnl_per_trade']:+.2f}$ each) and the "
                   "95% range stays above zero. Promising, not proof: fills and news days make real results worse.")
    elif live["ci_high"] is not None and live["ci_high"] < 0:
        out.append(f"The live rules lost {live['pnl']:+.2f}$ over {n} tickets, and the 95% range is below zero: "
                   "on this history the edge is not real.")
    else:
        out.append(f"The live rules made {live['pnl']:+.2f}$ over {n} tickets, but the 95% range "
                   f"({live['ci_low']:+.2f}$ to {live['ci_high']:+.2f}$ per ticket) includes zero: it can't be told apart from luck yet.")
    e, m = rep["calibration"]["engine"], rep["calibration"]["market"]
    if e["brier"] is not None and m["brier"] is not None:
        if abs(e["brier"] - m["brier"]) < 0.003:
            out.append(f"The engine and Kalshi's prices were about equally calibrated (Brier {e['brier']:.3f} vs "
                       f"{m['brier']:.3f}): the engine mostly agrees with the market, so most 'edges' it sees are small "
                       "disagreements that may be noise.")
        elif e["brier"] < m["brier"]:
            out.append(f"The engine's chances were better calibrated than Kalshi's prices (Brier {e['brier']:.3f} vs "
                       f"{m['brier']:.3f}, lower is better): there may be real information in it.")
        else:
            out.append(f"Kalshi's prices were better calibrated than the engine (Brier {m['brier']:.3f} vs "
                       f"{e['brier']:.3f}). When the market already knows more, an 'edge' the engine sees is mostly noise.")
    eo = next((s for s in rep["strategies"] if s["name"].startswith("edge ≥3¢ only")), {})
    if eo.get("trades") and live.get("trades"):
        better = live["pnl_per_trade"] > eo["pnl_per_trade"]
        out.append(f"Pillars 1–3 {'helped' if better else 'did not help'}: {live['pnl_per_trade']:+.2f}$ per ticket with them "
                   f"vs {eo['pnl_per_trade']:+.2f}$ with the edge rule alone.")
    out.append("Paper only. Backtests flatter: treat this as a reason to keep paper trading, not to go live.")
    return out


def save(rep: dict, path: Path | None = None) -> Path:
    d = path or out_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "kalshi15.json").write_text(json.dumps(rep, indent=1))
    return d / "kalshi15.json"


def saved(path: Path | None = None) -> dict | None:
    p = (path or out_dir()) / "kalshi15.json"
    return json.loads(p.read_text()) if p.exists() else None


def render(rep: dict) -> str:
    def money(x):
        return "—" if x is None else f"{x:+.2f}$"

    def pc(x):
        return "—" if x is None else f"{x:.0%}"

    lines = [f"S33K3R v2 · Kalshi 15m backtest · {rep['windows']} windows over {rep['days']:.1f} days, "
             f"${rep['budget']:.0f} per ticket, one ticket per window (paper)",
             f"Skipped: {rep['skipped']['no_quotes']} without Kalshi prices, {rep['skipped']['short_history']} with too "
             f"little trend history, {rep['skipped']['no_candles']} with candle gaps", "",
             f"{'Rule':<34}{'Trades':>7}{'Win%':>7}{'Avg ask':>9}{'Engine':>8}{'P&L':>10}{'Per ticket':>12}{'95% range':>20}{'Avg R':>8}{'Max DD':>9}"]
    for s in rep["strategies"]:
        name = s["name"] + ("  ← live rules" if s["live"] else "")
        if not s.get("trades"):
            lines.append(f"{name:<34}{0:>7}")
            continue
        rng = f"{money(s['ci_low'])} … {money(s['ci_high'])}"
        lines.append(f"{name:<34}{s['trades']:>7}{pc(s['win_rate']):>7}{s['avg_price'] * 100:>8.0f}¢{pc(s['avg_engine']):>8}"
                     f"{money(s['pnl']):>10}{money(s['pnl_per_trade']):>12}{rng:>20}{s['avg_r']:>+8.2f}{s['max_drawdown']:>8.2f}$")
    lines += ["", "Calibration (every minute checked): when the favoured side was given X%, it won Y%"]
    for label, sc in (("Engine", rep["calibration"]["engine"]), ("Kalshi price", rep["calibration"]["market"])):
        if not sc["n"]:
            continue
        lines.append(f"  {label}: Brier {sc['brier']:.3f} over {sc['n']} checks (0.25 = coin flip)")
        lines += [f"     said {b['lo']:.0%}–{b['hi']:.0%}: avg {b['predicted']:.0%} → won {b['actual']:.0%} ({b['n']})"
                  for b in sc["bins"]]
    lines += ["", "Reading:"] + [f"  - {x}" for x in rep["verdict"]]
    lines += ["", "Not modelled: real fills/slippage (quotes are 1-minute closes), Kalshi's settlement index (Coinbase "
              "candles stand in), the macro-news tick (all windows count as clear), the daily and 2-loss locks."]
    return "\n".join(lines)
