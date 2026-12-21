"""Backtest the Kalshi 15-minute mode on past windows: would its BUY YES / BUY NO calls have made money?

    python -m s33k3r.kalshi15 backtest --days 90          # download what's missing, then replay
    python -m s33k3r.kalshi15 backtest --no-download      # replay what's already downloaded
    python -m s33k3r.kalshi15 backtest --apply            # also save the settings the test stretch backs

For every settled KXBTC15M window, at each minute from 14 to 1 minutes left, it runs the exact live
verdict (`verdict.evaluate`: same four pillars, same sizing, same news/volatility skips) on the 1-minute
candles and the Kalshi YES bid/ask from that minute. The first BUY in a window becomes a $10 paper ticket,
filled 1¢ WORSE than the quoted ask (slippage) plus Kalshi's taker fee, and held to Kalshi's real result.

Then it asks:
  1. Does it survive costs? The live rules at 0, 1 and 2¢ slippage (fees are always charged).
  2. Out of sample? Walk-forward: the engine weight and edge rule are picked on the first two-thirds of the
     windows, then judged on the last third, which the choice never saw. The verdict leads with that third.
  3. Is the engine honest? Brier score of the engine, Kalshi's price, and blends of the two.
  4. Do pillars 1–3 help? "Edge only" and "pillars only" rows.
  5. Luck? A 95% range on the average P&L per ticket. If it includes zero, the edge isn't proven.

Still not modelled, so real results will likely be a bit worse:
  - the order book: a 1-minute closing quote may not have had size behind it; slippage is a flat guess
  - the settlement index: exchange candles stand in for Kalshi's CF Benchmarks index
  - unscheduled news (a hack, an ETF headline): only the volatility-jump filter can catch it
  - session rules: the daily -2% lock and the 2-loss lock aren't applied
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
from . import calibration, news
from . import pillars as K
from .settings import blend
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


WEIGHTS = (1.0, 0.75, 0.5, 0.25)  # engine vs Kalshi price blends tried (settings.engine_weight)
SLIPPAGES = (0.0, 0.01, 0.02)     # $ worse than the quoted ask on every fill
SLIPPAGE = 0.01                   # default: 1¢ worse than quoted, on top of Kalshi's taker fee
TRAIN_SHARE = 2 / 3               # walk-forward: pick rules on the first 2/3 of the windows, test on the rest
MIN_TRAIN_TRADES = 20


def _replay(ws, quotes, bars, budget, min_h1, events, progress):
    """Run the live verdict at every minute of every window. One record per check."""
    ts = [b["t"] for b in bars]
    h1_all = prices.aggregate([dict(b) for b in bars], 3600)
    h1_ts = [b["t"] for b in h1_all]
    cfg = RiskConfig()
    ctx_cache: dict[int, dict] = {}
    skipped = {"no_quotes": 0, "no_candles": 0, "short_history": 0, "news": 0}
    evals, used = [], []
    for wi, w in enumerate(ws):
        if progress and wi % 200 == 0:
            progress(wi, len(ws))
        wq = quotes.get(w["ticker"])
        if not wq:
            skipped["no_quotes"] += 1
            continue
        if bisect.bisect_right(h1_ts, w["open_ts"] - 3600) < min_h1:
            skipped["short_history"] += 1
            continue
        had = news_hit = False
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
            v = evaluate(d, cfg, news_clear=True, now=t_now, budget=budget, htf_ctx=ctx_cache[jj], events=events)
            p = v.plan
            had = True
            blocked = news.blocked(w["open_ts"], w["close_ts"], SP.closed(m1, 60, t_now), events)
            news_hit = news_hit or bool(blocked)
            # pillar 4 without its edge test: everything else it checks (ask ≤90¢, time left, size, news)
            other4 = p["price"] is not None and K.edge(p["side"], p["prob_win"], p["price"], p, 1.0,
                                                       p["secs_left"], d["quotes"], 0, True, blocked).passed
            atr1 = SP.atr(m1) or 0.0
            pq = wq.get(left + 60)
            evals.append({"i": len(used), "ticker": w["ticker"], "close_ts": w["close_ts"], "left": left,
                          "yb": yb, "ya": ya, "mid_prev": (pq[0] + pq[1]) / 2 if pq and pq[0] and pq[1] else None,
                          "mv1": (m1[-1]["c"] - m1[-2]["c"]) / atr1 if atr1 else 0.0, "open_ts": w["open_ts"],
                          "dist_atr": (c - w["strike"]) / atr1 if atr1 else 0.0, "news": bool(blocked),
                          "engine_yes": p["engine_yes"], "market_yes": p["market_yes"], "side": p["side"],
                          "price": p["price"], "contracts": p["contracts"], "fee": p["fee"],
                          "result": w["result"], "p123": all(x.passed for x in v.pillars[:3]), "other4": other4})
        if had:
            used.append(w)
            skipped["news"] += news_hit
        else:
            skipped["no_candles"] += 1
    return evals, used, skipped


def _edge(e: dict, weight: float) -> float | None:
    if e["price"] is None or e["contracts"] < 1:
        return None
    py = blend(e["engine_yes"], e["market_yes"], weight)
    pw = py if e["side"] == "yes" else 1 - py
    return pw - e["price"] - e["fee"] / e["contracts"]


def simulate(evals: list[dict], weight: float = 1.0, threshold: float | None = 0.03, slip: float = SLIPPAGE,
             pillars: bool = True, budget: float = BUDGET, lo: int = 0, hi: int | None = None) -> list[dict]:
    """First qualifying check in each window becomes a ticket bought at ask + `slip`, held to the result.
    `threshold` None = no edge rule; `pillars` False = skip pillars 1–3. `lo`/`hi` = window index range."""
    picked: dict[str, dict] = {}
    for e in evals:
        if e["ticker"] in picked or e["i"] < lo or (hi is not None and e["i"] >= hi) or not e["other4"]:
            continue
        if pillars and not e["p123"]:
            continue
        ed = _edge(e, weight)
        if threshold is not None and (ed is None or ed < threshold):
            continue
        picked[e["ticker"]] = {**e, "edge": ed}
    out = []
    for e in sorted(picked.values(), key=lambda x: x["close_ts"]):
        fill = min(round(e["price"] + slip, 2), 0.99)
        size = contracts_for(budget, fill)
        if size["contracts"] < 1:
            continue
        won = e["result"] == e["side"]
        pnl, r = settle_pnl(won, size["contracts"], size["cost"])
        py = blend(e["engine_yes"], e["market_yes"], weight)
        out.append({**e, "fill": fill, "won": won, "pnl": pnl, "r": r, "cost": size["cost"],
                    "prob_win": py if e["side"] == "yes" else 1 - py})
    return out


def run(db_path: Path | None = None, days: float | None = None, budget: float = BUDGET,
        now: float | None = None, min_h1: int = MIN_H1, progress=None, slippage: float = SLIPPAGE,
        weight: float = 1.0, min_edge: float = 0.03, events: list | None = None) -> dict:
    """Replay the rules over the downloaded history. Returns the report (also saved by `save`).
    `weight` / `min_edge` = the live settings being judged (settings.py)."""
    db = sqlite3.connect(db_path or config.DB_PATH)
    db.row_factory = sqlite3.Row
    try:
        since = (now or time.time()) - days * 86400 if days else None
        ws, quotes, bars = load(db, since)
    finally:
        db.close()
    evals, used, skipped = _replay(ws, quotes, bars, budget, min_h1, events, progress)
    n = len(used)
    span = (used[-1]["close_ts"] - used[0]["open_ts"]) / 86400 if used else 0.0

    def days_of(a, b):
        return (used[b - 1]["close_ts"] - used[a]["open_ts"]) / 86400 if b > a else 0.0

    def st(tr, a=0, b=None):
        return _stats(tr, days_of(a, b if b is not None else n))

    live_name = f"edge ≥{min_edge * 100:.0f}¢"
    rows = [(f"edge ≥{th * 100:.0f}¢", th, True) for th in sorted(set(THRESHOLDS) | {min_edge})]
    rows += [(f"edge ≥{min_edge * 100:.0f}¢ only (no pillars 1–3)", min_edge, False),
             ("pillars 1–3 only (no edge rule)", None, True)]
    results = [{"name": name, "live": name == live_name,
                **st(simulate(evals, weight, th, slippage, pil, budget))} for name, th, pil in rows]
    slip_rows = [{"slippage": sl, **st(simulate(evals, weight, min_edge, sl, True, budget))} for sl in SLIPPAGES]
    weight_rows = []
    for w in WEIGHTS:
        sc = calibration.score([(blend(e["engine_yes"], e["market_yes"], w), int(e["result"] == "yes")) for e in evals])
        weight_rows.append({"weight": w, "brier": sc["brier"], **st(simulate(evals, w, min_edge, slippage, True, budget))})

    # walk-forward: choose weight × edge rule on the first part, judge it on the part it never saw
    cut = int(n * TRAIN_SHARE)
    wf = None
    if n >= 30 and cut < n:
        grid = []
        for w in WEIGHTS:
            for th in THRESHOLDS:
                tr = _stats(simulate(evals, w, th, slippage, True, budget, 0, cut), days_of(0, cut))
                grid.append({"weight": w, "threshold": th, **tr})
        ok = [g for g in grid if g.get("trades", 0) >= MIN_TRAIN_TRADES]
        best = max(ok, key=lambda g: (g["pnl_per_trade"], g["trades"])) if ok else None
        wf = {"train": [used[0]["open_ts"], used[cut - 1]["close_ts"]], "test": [used[cut]["open_ts"], used[-1]["close_ts"]],
              "train_windows": cut, "test_windows": n - cut, "grid": grid,
              "live_train": _stats(simulate(evals, weight, min_edge, slippage, True, budget, 0, cut), days_of(0, cut)),
              "live_test": st(simulate(evals, weight, min_edge, slippage, True, budget, cut), cut)}
        if best:
            wf["chosen"] = {"weight": best["weight"], "threshold": best["threshold"]}
            wf["chosen_train"] = best
            wf["chosen_test"] = st(simulate(evals, best["weight"], best["threshold"], slippage, True, budget, cut), cut)
            t = wf["chosen_test"]
            wf["recommend"] = bool(t.get("trades", 0) >= 30 and t["pnl_per_trade"] > 0 and
                                   (not wf["live_test"].get("trades") or t["pnl_per_trade"] >= wf["live_test"]["pnl_per_trade"]))
    eng = calibration.score([(e["engine_yes"], int(e["result"] == "yes")) for e in evals])
    mkt = calibration.score([(e["market_yes"], int(e["result"] == "yes")) for e in evals if e["market_yes"] is not None])
    rep = {"ran_at": time.time(), "windows": n, "evals": len(evals), "days": span, "budget": budget,
           "slippage": slippage, "weight": weight, "min_edge": min_edge,
           "first": used[0]["open_ts"] if used else None, "last": used[-1]["close_ts"] if used else None,
           "skipped": skipped, "strategies": results, "slippage_table": slip_rows, "weights": weight_rows,
           "walk_forward": wf, "calibration": {"engine": eng, "market": mkt},
           "yes_rate": (sum(w["result"] == "yes" for w in used) / n) if used else None}
    rep["verdict"] = verdict(rep)
    return rep


def _money(x):
    return "—" if x is None else f"{x:+.2f}$"


def verdict(rep: dict) -> list[str]:
    """Plain-English reading, deliberately cautious. Leads with the unseen test stretch."""
    out = []
    if rep["windows"] == 0:
        return ["No usable windows. Download history first (run without --no-download)."]
    slip = rep["slippage"] * 100
    wf = rep.get("walk_forward")
    if wf and wf["live_test"].get("trades"):
        t = wf["live_test"]
        if t["trades"] < 30:
            out.append(f"On the unseen last third ({wf['test_windows']} windows) the live rules fired only {t['trades']} "
                       "times: too few to judge. Download more days (90 is better than 30).")
        elif t["ci_low"] is not None and t["ci_low"] > 0:
            out.append(f"On the unseen last third, the live rules made {_money(t['pnl'])} over {t['trades']} tickets "
                       f"({_money(t['pnl_per_trade'])} each, after fees and {slip:.0f}¢ slippage) and the 95% range stays "
                       "above zero. That's the strongest evidence a backtest can give, and it's still not proof.")
        elif t["ci_high"] is not None and t["ci_high"] < 0:
            out.append(f"On the unseen last third, the live rules lost {_money(t['pnl'])} over {t['trades']} tickets after "
                       f"fees and {slip:.0f}¢ slippage: the edge did not hold up out of sample.")
        else:
            out.append(f"On the unseen last third, the live rules made {_money(t['pnl'])} over {t['trades']} tickets "
                       f"after fees and {slip:.0f}¢ slippage, but the 95% range ({_money(t['ci_low'])} to "
                       f"{_money(t['ci_high'])} per ticket) includes zero: can't be told apart from luck.")
    elif wf is None:
        out.append("Too few windows for a train/test split. Download more days (90 recommended).")
    live = next((s for s in rep["strategies"] if s["live"]), {"trades": 0})
    if live.get("trades"):
        st0 = next((r for r in rep["slippage_table"] if r["slippage"] == 0), {})
        out.append(f"Whole period: {_money(live['pnl_per_trade'])} per ticket with {slip:.0f}¢ slippage vs "
                   f"{_money(st0.get('pnl_per_trade'))} filled exactly at the quote. Every cent of slippage comes straight off the edge.")
    if wf and wf.get("chosen"):
        c, ct = wf["chosen"], wf["chosen_test"]
        out.append(f"Best on the first two-thirds: engine weight {c['weight']:g}, edge ≥{c['threshold'] * 100:.0f}¢. "
                   f"On the unseen third it made {_money(ct.get('pnl_per_trade'))} per ticket over {ct.get('trades', 0)} tickets"
                   + (": worth trying (backtest --apply saves it)." if wf.get("recommend") else
                      ": too few tickets to switch on (needs 30+), so keep the current settings." if ct.get("trades", 0) < 30 else
                      ": not better out of sample, so keep the current settings."))
    e, m = rep["calibration"]["engine"], rep["calibration"]["market"]
    if e["brier"] is not None and m["brier"] is not None:
        best_w = min(rep["weights"], key=lambda r: r["brier"] if r["brier"] is not None else 9)
        word = "better" if e["brier"] < m["brier"] - 0.003 else ("about as good" if abs(e["brier"] - m["brier"]) < 0.003 else "worse")
        out.append(f"Calibration: engine alone Brier {e['brier']:.3f}, Kalshi's price {m['brier']:.3f} (lower is better; the engine is {word}). "
                   f"Blending them, weight {best_w['weight']:g} scored {best_w['brier']:.3f}.")
    pil = next((s for s in rep["strategies"] if s["name"].startswith("pillars 1–3 only")), {})
    if pil.get("trades"):
        out.append(f"Pillars 1–3 without the edge rule: {_money(pil['pnl_per_trade'])} per ticket. The edge rule is what does the work.")
    out.append(f"{rep['skipped'].get('news', 0)} windows touched a scheduled release or a volatility jump and were skipped, as live.")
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
    def pc(x):
        return "—" if x is None else f"{x:.0%}"

    def row(name, s):
        if not s.get("trades"):
            return f"{name:<38}{0:>7}"
        rng = f"{_money(s['ci_low'])} … {_money(s['ci_high'])}"
        return (f"{name:<38}{s['trades']:>7}{pc(s['win_rate']):>7}{s['avg_price'] * 100:>8.0f}¢{_money(s['pnl']):>11}"
                f"{_money(s['pnl_per_trade']):>12}{rng:>20}{s['max_drawdown']:>9.2f}$")

    head = f"{'':<38}{'Trades':>7}{'Win%':>7}{'Avg ask':>9}{'P&L':>11}{'Per ticket':>12}{'95% range':>20}{'Max DD':>10}"
    sk = rep["skipped"]
    lines = [f"S33K3R v2 · Kalshi 15m backtest · {rep['windows']} windows over {rep['days']:.1f} days · ${rep['budget']:.0f} per "
             f"ticket · fees + {rep['slippage'] * 100:.0f}¢ slippage · engine weight {rep['weight']:g} (paper)",
             f"Skipped: {sk['no_quotes']} without Kalshi prices, {sk['short_history']} with too little trend history, "
             f"{sk['no_candles']} with candle gaps; {sk.get('news', 0)} windows hit a news/volatility skip", ""]
    wf = rep.get("walk_forward")
    if wf:
        day = lambda t: time.strftime("%b %d", time.localtime(t))  # noqa: E731
        lines += [f"OUT OF SAMPLE: rules picked on {day(wf['train'][0])}–{day(wf['train'][1])} ({wf['train_windows']} windows), "
                  f"tested on {day(wf['test'][0])}–{day(wf['test'][1])} ({wf['test_windows']} windows)", head,
                  row("live rules, unseen third", wf["live_test"])]
        if wf.get("chosen"):
            c = wf["chosen"]
            lines.append(row(f"best on 2/3 (w {c['weight']:g}, ≥{c['threshold'] * 100:.0f}¢), unseen", wf["chosen_test"]))
        lines.append("")
    lines += ["WHOLE PERIOD", head] + [row(s["name"] + ("  ← live" if s["live"] else ""), s) for s in rep["strategies"]]
    lines += ["", "SLIPPAGE (live rules)", head] + [row(f"{r['slippage'] * 100:.0f}¢ worse than quoted", r) for r in rep["slippage_table"]]
    lines += ["", "ENGINE vs KALSHI BLEND (live edge rule)", head + "   Brier"]
    lines += [row(f"engine weight {r['weight']:g}", r) + (f"   {r['brier']:.3f}" if r["brier"] is not None else "") for r in rep["weights"]]
    lines += ["", "Calibration (every minute checked): when the favoured side was given X%, it won Y%"]
    for label, sc in (("Engine", rep["calibration"]["engine"]), ("Kalshi price", rep["calibration"]["market"])):
        if not sc["n"]:
            continue
        lines.append(f"  {label}: Brier {sc['brier']:.3f} over {sc['n']} checks (0.25 = coin flip)")
        lines += [f"     said {b['lo']:.0%}–{b['hi']:.0%}: avg {b['predicted']:.0%} → won {b['actual']:.0%} ({b['n']})"
                  for b in sc["bins"]]
    lines += ["", "Reading:"] + [f"  - {x}" for x in rep["verdict"]]
    lines += ["", "Not modelled: order-book depth (slippage is a flat guess), Kalshi's settlement index, unscheduled news "
              "beyond the volatility filter, the daily and 2-loss locks."]
    return "\n".join(lines)
