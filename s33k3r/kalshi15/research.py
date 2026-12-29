"""Edge research: which ways of trading Kalshi's 15-minute BTC windows actually hold up?

    python -m s33k3r.kalshi15 research              # uses the history the backtest downloaded

Every idea is tested the same honest way: its settings are picked on the first two-thirds of the days,
then judged on the last third, which the choice never saw. Every ticket pays Kalshi's fee and fills 1¢
worse than quoted (limit orders fill at their own price, with the maker fee). One ticket per window, $10.

Ideas tested on the 1-minute history (months of windows):
  live rules     the four pillars + the 3¢ edge rule (what the dashboard does now)
  option only    the digital-option price (distance to strike, time left, live volatility) vs Kalshi's
                 ask, no chart pillars
  price lag      BTC just moved hard in the last minute but Kalshi's price hasn't followed: buy the side
                 the move favours
  last minutes   with ≤ a few minutes left, buy the side the engine is sure of at 90–98¢
  limit order    post a bid instead of paying the ask; filled only if the ask later drops to it (the fill
                 model is strict: you're filled exactly when the price moves against you, as in real life)
  combo          option-price edge and a price lag in the same direction

Second-by-second lab (only if the v1 recorder has been running, `python -m s33k3r` with a Kalshi key):
  BRTI fair value  the real settlement index (CF Benchmarks BRTI, 1 value a second, read 5 seconds late
                 to be safe), with the final-minute averaging Kalshi settles on, vs the recorded ask.
                 This is where fast traders find their edge; it needs hundreds of recorded windows to judge.

Plus a breakdown of where the live rules win and lose (price, minutes left, hour, edge size).
Paper only: this reads history and writes a report, nothing else.
"""
from __future__ import annotations

import bisect
import json
import math
import sqlite3
import statistics
import time
from datetime import datetime
from pathlib import Path

from .. import config
from ..model import fair_prob_yes, sigma_from_closes
from ..store import BOOK_TICK
from . import backtest as B
from . import news
from .risk import contracts_for, settle_pnl
from .settings import blend

TAKER, MAKER = 0.07, 0.0175          # Kalshi fee rates (maker rate where the series charges one)
SLIP = 0.01
STALE = 5.0                          # BRTI values are used only once they're this many seconds old
BRTI_RULE_EDGE = 0.04                # the one BRTI rule the auto paper trader uses, fixed before its results came in
MIN_TEST = 30                        # tickets on the unseen third before anything can "hold up"


def _ticket(e: dict, side: str, price: float, rate: float = TAKER, slip: float = SLIP, budget: float = B.BUDGET):
    fill = min(round(price + slip, 2), 0.99)
    size = contracts_for(budget, fill, rate)
    if size["contracts"] < 1:
        return None
    won = e["result"] == side
    pnl, r = settle_pnl(won, size["contracts"], size["cost"])
    return {"ticker": e["ticker"], "close_ts": e["close_ts"], "i": e["i"], "left": e["left"], "side": side,
            "price": fill, "prob_win": e["engine_yes"] if side == "yes" else 1 - e["engine_yes"], "won": won, "pnl": pnl, "r": r, "cost": size["cost"], "hour": e.get("hour")}


def _first(evals, pick, lo=0, hi=None):
    """First check in each window that `pick` accepts → (eval, side, price, fee rate)."""
    seen, out = set(), []
    for e in evals:
        if e["ticker"] in seen or e["i"] < lo or (hi is not None and e["i"] >= hi) or e.get("news"):
            continue
        got = pick(e)
        if got:
            seen.add(e["ticker"])
            out.append((e, *got))
    return out


def _asks(e):
    ya = e["ya"] if e["ya"] and 0 < e["ya"] < 1 else None
    na = 1 - e["yb"] if e["yb"] and 0 < e["yb"] < 1 else None
    return ya, na


def _engine_side(e, w=1.0):
    py = blend(e["engine_yes"], e["market_yes"], w)
    return ("yes", py) if py >= 0.5 else ("no", 1 - py)


# ------------------------------------------------------------------------------------- ideas
def option_only(th):
    def pick(e):
        ya, na = _asks(e)
        best = None
        for side, ask, pw in (("yes", ya, e["engine_yes"]), ("no", na, 1 - e["engine_yes"])):
            if ask and 0.10 <= ask <= 0.90:
                ed = pw - ask - TAKER * ask * (1 - ask)
                if ed >= th and (best is None or ed > best[2]):
                    best = (side, ask, ed)
        return (best[0], best[1], TAKER) if best else None
    return pick


def lag(k, c=0.02):
    def pick(e):
        if abs(e["mv1"]) < k or e["mid_prev"] is None or e["market_yes"] is None:
            return None
        side = "yes" if e["mv1"] > 0 else "no"
        followed = (e["market_yes"] - e["mid_prev"]) * (1 if side == "yes" else -1)
        ya, na = _asks(e)
        ask = ya if side == "yes" else na
        return (side, ask, TAKER) if followed < c and ask and 0.10 <= ask <= 0.90 else None
    return pick


def last_minutes(max_left, p_min):
    def pick(e):
        if e["left"] > max_left:
            return None
        side, pw = _engine_side(e)
        ya, na = _asks(e)
        ask = ya if side == "yes" else na
        return (side, ask, TAKER) if pw >= p_min and ask and 0.90 <= ask <= 0.98 else None
    return pick


def combo(th, k):
    o, g = option_only(th), lag(k)

    def pick(e):
        a, b = o(e), g(e)
        return a if a and b and a[0] == b[0] else None
    return pick


def limit_orders(th, quotes):
    """Bid at the current best bid on the side the engine likes; filled if the ask falls to it within 3 min."""
    def pick(e):
        side, pw = _engine_side(e)
        bid = e["yb"] if side == "yes" else (1 - e["ya"] if e["ya"] else None)
        if not bid or not 0.05 <= bid <= 0.90 or pw - bid - MAKER * bid * (1 - bid) < th:
            return None
        q = quotes.get(e["ticker"], {})
        for later in (e["left"] - 60, e["left"] - 120, e["left"] - 180):
            lq = q.get(later)
            if not lq or lq[0] is None or lq[1] is None:
                continue
            ask = lq[1] if side == "yes" else 1 - lq[0]
            if ask <= bid + 1e-9:
                return (side, bid, MAKER)
        return None
    return pick


def _live(e, min_edge=0.03):
    ed = B._edge(e, 1.0)
    return (e["side"], e["price"], TAKER) if e["p123"] and e["other4"] and ed is not None and ed >= min_edge else None


SLICE_HOURS = (12, 18)                # noon to 6 pm New York time


def sliced(yes_only: bool, afternoon: bool, max_price: float | None):
    """The live rules, only inside the slices that looked best over the whole history (YES side, noon–6 pm ET,
    cheaper contracts). Picked on the first 2/3 and judged on the last 1/3 like everything else, but the slices
    themselves were spotted on the full history, so a pass here still needs live paper results to confirm."""
    def pick(e):
        got = _live(e)
        if not got:
            return None
        if yes_only and got[0] != "yes":
            return None
        if afternoon and not (SLICE_HOURS[0] <= e.get("hour", -1) < SLICE_HOURS[1]):
            return None
        if max_price is not None and got[1] > max_price:
            return None
        return got
    return pick


def slice_label(yes_only, afternoon, max_price):
    parts = (["YES only"] if yes_only else []) + (["noon–6pm ET"] if afternoon else []) + \
        ([f"ask ≤{max_price * 100:.0f}¢"] if max_price is not None else [])
    return ", ".join(parts) or "no filter"


SLICE_GRID = [(y, a, m) for y in (False, True) for a in (False, True) for m in (None, 0.75, 0.60)
              if (y, a, m) != (False, False, None)]


def fade(k: float, c: float):
    """Fade an overreaction: BTC jumped at least k × 1m ATR in the last minute AND Kalshi's mid jumped at least
    c the same way. Bet on the snap-back: buy the other side (10–90¢)."""
    def pick(e):
        if abs(e["mv1"]) < k or e["mid_prev"] is None or e["market_yes"] is None:
            return None
        up = e["mv1"] > 0
        moved = (e["market_yes"] - e["mid_prev"]) * (1 if up else -1)
        if moved < c:
            return None
        side = "no" if up else "yes"
        ya, na = _asks(e)
        ask = ya if side == "yes" else na
        return (side, ask, TAKER) if ask and 0.10 <= ask <= 0.90 else None
    return pick


# --------------------------------------------------------------------------------- evaluation
def _trades(picks, slip):
    out = []
    for e, side, price, rate in picks:
        t = _ticket(e, side, price, rate, 0.0 if rate == MAKER else slip)
        if t:
            out.append(t)
    return out


def _judge(test: dict) -> str:
    n = test.get("trades", 0)
    if n >= MIN_TEST and test["ci_low"] is not None and test["ci_low"] > 0:
        return "holds up"
    if n >= MIN_TEST and test["ci_high"] is not None and test["ci_high"] < 0:
        return "loses money"
    if n < MIN_TEST:
        return "too few tickets to judge"
    return "can't tell from luck"


def walk_forward(name, evals, n, grid, slip, days_of):
    """Pick the grid point with the best P&L per ticket on the first 2/3; report it on the last 1/3."""
    cut = int(n * B.TRAIN_SHARE)
    rows = []
    for label, pick in grid:
        tr = B._stats(_trades(_first(evals, pick, 0, cut), slip), days_of(0, cut))
        rows.append((label, pick, tr))
    ok = [r for r in rows if r[2].get("trades", 0) >= 20] or [r for r in rows if r[2].get("trades")]
    if not ok:
        return {"name": name, "params": None, "train": {"trades": 0}, "test": {"trades": 0}, "verdict": "never fired"}
    label, pick, train = max(ok, key=lambda r: r[2]["pnl_per_trade"])
    test = B._stats(_trades(_first(evals, pick, cut), slip), days_of(cut, n))
    return {"name": name, "params": label, "train": train, "test": test, "verdict": _judge(test)}


def _split(evals, pick, n, slip, days_of) -> dict:
    """Every slice on both stretches, not just the one the walk-forward picked, so you can see if any is steady."""
    cut = int(n * B.TRAIN_SHARE)
    train = B._stats(_trades(_first(evals, pick, 0, cut), slip), days_of(0, cut))
    test = B._stats(_trades(_first(evals, pick, cut), slip), days_of(cut, n))
    return {"train": train, "test": test, "verdict": _judge(test)}


def breakdown(trades: list[dict]) -> dict:
    """Where the live rules win and lose."""
    def group(key, buckets):
        out = []
        for lo, hi, label in buckets:
            xs = [t for t in trades if t.get(key) is not None and lo <= t[key] < hi]
            if xs:
                out.append({"label": label, "trades": len(xs), "win_rate": sum(t["won"] for t in xs) / len(xs),
                            "pnl": sum(t["pnl"] for t in xs), "pnl_per_trade": sum(t["pnl"] for t in xs) / len(xs)})
        return out
    return {
        "price": group("price", [(0, 0.6, "under 60¢"), (0.6, 0.7, "60–69¢"), (0.7, 0.8, "70–79¢"), (0.8, 1, "80–90¢")]),
        "minutes_left": group("left", [(0, 181, "1–3 min"), (181, 361, "4–6 min"), (361, 601, "7–10 min"), (601, 900, "11–14 min")]),
        "hour_et": group("hour", [(0, 6, "midnight–6am ET"), (6, 12, "6am–noon"), (12, 18, "noon–6pm"), (18, 24, "6pm–midnight")]),
        "edge": group("edge", [(0, 0.05, "3–5¢"), (0.05, 0.08, "5–8¢"), (0.08, 0.12, "8–12¢"), (0.12, 1, "12¢+")]),
        "side": [{"label": s.upper(), "trades": len(xs), "win_rate": sum(t["won"] for t in xs) / len(xs),
                  "pnl": sum(t["pnl"] for t in xs), "pnl_per_trade": sum(t["pnl"] for t in xs) / len(xs)}
                 for s in ("yes", "no") if (xs := [t for t in trades if t["side"] == s])],
    }


# ----------------------------------------------------------------------- second-by-second lab
def _brti_label(th: float, when: str) -> str:
    return f"BRTI fair − ask ≥ {th * 100:.0f}¢, {when}"


BRTI_RULE = _brti_label(BRTI_RULE_EDGE, "any time")


def brti_fair(its: list[float], vals: list[float], i: int, strike: float, left: float, close_ts: float) -> float:
    """Chance of YES from the first `i` BRTI values. Shared by the lab and the auto paper trader, so what gets
    traded is what was tested."""
    sig = max(sigma_from_closes(vals[max(0, i - 600):i][::10], 10) or 0, config.SIGMA_FLOOR)
    avg = None
    if left < 60:
        seen = vals[bisect.bisect_left(its, close_ts - 60):i]
        avg = sum(seen) / len(seen) if seen else None
    return fair_prob_yes(vals[i - 1], strike, sig, left, avg)


def brti_pick(p: float, ya: float | None, na: float | None, th: float) -> tuple[str, float, float] | None:
    """(side, ask, chance of winning) if a side is at least `th` cheaper than its fair chance after the fee."""
    for side, ask, pw in (("yes", ya, p), ("no", na, 1 - p)):
        if ask and 0 < ask <= 0.98 and pw - ask - TAKER * ask * (1 - ask) >= th:
            return side, ask, pw
    return None


def tick_lab(db: sqlite3.Connection, stale: float = STALE, slip: float = SLIP) -> dict:
    """BRTI-based fair value vs the recorded Kalshi ask, from the v1 recorder's tables (if any).
    Only ticks with order book prices count: earlier ones came from Kalshi's market list, which ran about 25 seconds late."""
    try:
        idx = db.execute("SELECT ts, value FROM index_values ORDER BY ts").fetchall()
        wins = {r[0]: r[1:] for r in db.execute(
            "SELECT ticker, open_ts, close_ts, strike, result FROM windows WHERE result IN ('yes','no')")}
        ticks = db.execute(f"SELECT ts, ticker, secs_left, yes_bid, yes_ask FROM ticks WHERE {BOOK_TICK} ORDER BY ts").fetchall()
    except sqlite3.Error:
        return {"windows": 0, "rows": [], "note": "No second-by-second recordings yet."}
    its = [r[0] for r in idx]
    vals = [r[1] for r in idx]
    cands = []
    for ts, tk, left, yb, ya in ticks:
        w = wins.get(tk)
        if not w or ya is None or yb is None or not left or left < 5:
            continue
        open_ts, close_ts, strike, res = w
        i = bisect.bisect_right(its, ts - stale)
        if i < 120 or ts - stale - its[i - 1] > 5 or not strike:
            continue
        p = brti_fair(its, vals, i, strike, left, close_ts)
        cands.append((tk, left, p, ya, 1 - yb, res))
    rows = []
    for th in (0.02, BRTI_RULE_EDGE, 0.06):
        for max_left, label in ((900, "any time"), (180, "last 3 min")):
            seen, ev = set(), []
            for tk, left, p, ya, na, res in cands:
                if tk in seen or left > max_left:
                    continue
                got = brti_pick(p, ya, na, th)
                if got:
                    side, ask, _ = got
                    fill = min(ask + slip, 0.99)
                    ev.append(int(res == side) - fill - TAKER * fill * (1 - fill))
                    seen.add(tk)
            if ev:
                se = statistics.stdev(ev) / math.sqrt(len(ev)) if len(ev) > 1 else None
                rows.append({"rule": _brti_label(th, label), "windows": len(ev),
                             "ev_cents": statistics.mean(ev) * 100, "se_cents": None if se is None else se * 100})
    n = len({c[0] for c in cands})
    return {"windows": n, "rows": rows, "stale_secs": stale, "quotes": "book",
            "note": ("Second-by-second data from the v1 recorder. Per $1 contract, after the taker fee and 1¢ slippage. "
                     f"{n} recorded windows with real order book prices: judge nothing under ~300.")}


# -------------------------------------------------------------------------------------- run
def run(db_path: Path | None = None, days: float | None = None, min_h1: int = B.MIN_H1, slip: float = SLIP,
        now: float | None = None, progress=None) -> dict:
    db = sqlite3.connect(db_path or config.DB_PATH)
    db.row_factory = sqlite3.Row
    try:
        since = (now or time.time()) - days * 86400 if days else None
        ws, quotes, bars = B.load(db, since)
        lab = tick_lab(db, slip=slip)
    finally:
        db.close()
    evals, used, skipped = B._replay(ws, quotes, bars, B.BUDGET, min_h1, news.extra_events(), progress)
    for e in evals:
        e["hour"] = datetime.fromtimestamp(e["open_ts"], news.ET).hour
    n = len(used)

    def days_of(a, b):
        return (used[b - 1]["close_ts"] - used[a]["open_ts"]) / 86400 if b > a else 0.0

    live = _live

    ideas = []
    if n >= 30:
        ideas = [
            walk_forward("Live rules (4 pillars + 3¢ edge)", evals, n, [("as live", live)], slip, days_of),
            walk_forward("Option pricing only", evals, n, [(f"edge ≥{t * 100:.0f}¢", option_only(t))
                                                           for t in (0.01, 0.03, 0.05, 0.08)], slip, days_of),
            walk_forward("Price lag after a fast move", evals, n, [(f"move ≥{k}× ATR", lag(k)) for k in (1.0, 1.5, 2.0)],
                         slip, days_of),
            walk_forward("Last minutes, 90–98¢ favourite", evals, n,
                         [(f"≤{m // 60} min, engine ≥{p:.0%}", last_minutes(m, p)) for m in (60, 120, 180)
                          for p in (0.97, 0.99)], slip, days_of),
            walk_forward("Limit order at the bid", evals, n, [(f"edge vs bid ≥{t * 100:.0f}¢", limit_orders(t, quotes))
                                                              for t in (0.02, 0.05, 0.08)], slip, days_of),
            walk_forward("Combo: option edge + price lag", evals, n,
                         [(f"edge ≥{t * 100:.0f}¢, move ≥{k}× ATR", combo(t, k)) for t in (0.01, 0.03) for k in (1.0, 1.5)],
                         slip, days_of),
            walk_forward("Live rules in the best slices", evals, n,
                         [(slice_label(*g), sliced(*g)) for g in SLICE_GRID], slip, days_of),
            walk_forward("Fade an overreaction (bet on the snap-back)", evals, n,
                         [(f"BTC ≥{k}× ATR, Kalshi ≥{c * 100:.0f}¢ same way", fade(k, c))
                          for k in (1.0, 1.5, 2.0, 3.0) for c in (0.05, 0.10, 0.15)], slip, days_of),
        ]
        rep_slices = [{"params": slice_label(*g), **_split(evals, sliced(*g), n, slip, days_of)} for g in SLICE_GRID]
    else:
        rep_slices = []
    live_trades = []
    for e, side, price, rate in _first(evals, live):
        t = _ticket(e, side, price, rate, slip)
        if t:
            t["edge"] = B._edge(e, 1.0)
            live_trades.append(t)
    rep = {"ran_at": time.time(), "windows": n, "days": days_of(0, n) if n else 0, "slippage": slip,
           "first": used[0]["open_ts"] if used else None, "last": used[-1]["close_ts"] if used else None,
           "ideas": ideas, "slices": rep_slices, "breakdown": breakdown(live_trades), "tick_lab": lab}
    rep["verdict"] = verdict(rep)
    rep["edge_proven"] = any(i["verdict"] == "holds up" for i in ideas)
    return rep


def verdict(rep: dict) -> list[str]:
    if not rep["ideas"]:
        return ["Not enough history. Run the backtest download first (python -m s33k3r.kalshi15 backtest --days 90)."]
    held = [i for i in rep["ideas"] if i["verdict"] == "holds up"]
    out = []
    if held:
        out.append("Held up on the unseen third: " + "; ".join(f"{i['name']} ({i['params']})" for i in held) +
                   ". Keep paper trading it: one good stretch isn't proof, but this is the one to watch.")
    else:
        out.append("No idea tested on the 1-minute history held up on the unseen third after fees and slippage. "
                   "At the one-minute level Kalshi's prices are already about as good as any model here.")
    lab = rep["tick_lab"]
    good = [r for r in lab.get("rows", []) if r["se_cents"] and r["ev_cents"] > 2 * r["se_cents"]]
    if lab.get("windows"):
        out.append(f"Second-by-second lab (real BRTI index, {lab['windows']} recorded windows): "
                   + ("some rules look positive, " if good else "no clear edge yet, ")
                   + ("but that's far too few windows. Keep the v1 recorder running to build this up."
                      if lab["windows"] < 300 else "judge it on the fixed 4¢ any-time rule's whole 95% range."))
    else:
        out.append("No second-by-second recordings yet. Running the v1 recorder (python -m s33k3r, with your Kalshi "
                   "key) records the real settlement index every second, which is what a real edge would need.")
    out.append("Paper only. Until something holds up out of sample, every BUY is practice, not an edge.")
    return out


def save(rep: dict, path: Path | None = None) -> Path:
    d = path or B.out_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "research.json").write_text(json.dumps(rep, indent=1, default=str))
    return d / "research.json"


def saved(path: Path | None = None) -> dict | None:
    p = (path or B.out_dir()) / "research.json"
    return json.loads(p.read_text()) if p.exists() else None


def render(rep: dict) -> str:
    def m(x):
        return "—" if x is None else f"{x:+.2f}$"

    lines = [f"S33K3R v2 · Kalshi 15m edge research · {rep['windows']} windows over {rep['days']:.0f} days · $10 tickets, "
             f"fees + {rep['slippage'] * 100:.0f}¢ slippage (limit orders: maker fee, no slippage)", "",
             "Settings picked on the first 2/3, judged on the unseen last 1/3:",
             f"{'Idea':<34}{'Settings':<26}{'Train $/ticket':>15}{'Test tickets':>13}{'Test win%':>10}{'Test $/ticket':>14}{'95% range':>20}  Verdict"]
    for i in rep["ideas"]:
        tr, te = i["train"], i["test"]
        rng = f"{m(te.get('ci_low'))} … {m(te.get('ci_high'))}" if te.get("trades") else ""
        wr = f"{te['win_rate']:.0%}" if te.get("trades") else "—"
        lines.append(f"{i['name']:<34}{str(i['params'] or '—'):<26}{m(tr.get('pnl_per_trade')):>15}{te.get('trades', 0):>13}"
                     f"{wr:>10}{m(te.get('pnl_per_trade')):>14}{rng:>20}  {i['verdict']}")
    if rep.get("slices"):
        lines += ["", "Every slice of the live rules, first 2/3 vs unseen last 1/3:"]
        for x in rep["slices"]:
            tr, te = x["train"], x["test"]
            rng = f"{m(te.get('ci_low'))} … {m(te.get('ci_high'))}" if te.get("trades") else ""
            lines.append(f"  {x['params']:<36} train {tr.get('trades', 0):>4} tix {m(tr.get('pnl_per_trade')):>7} | "
                         f"unseen {te.get('trades', 0):>4} tix {m(te.get('pnl_per_trade')):>7} {rng:>18}  {x['verdict']}")
    lines += ["", "Where the live rules win and lose (whole period):"]
    for key, title in (("price", "Price paid"), ("minutes_left", "Minutes left"), ("hour_et", "Hour (New York)"),
                       ("edge", "Engine edge"), ("side", "Side")):
        lines.append(f"  {title}: " + " · ".join(f"{g['label']}: {g['trades']} tix, {g['win_rate']:.0%} won, "
                                                 f"{m(g['pnl_per_trade'])}" for g in rep["breakdown"][key]))
    lab = rep["tick_lab"]
    lines += ["", f"Second-by-second lab: {lab.get('note', '')}"]
    for r in lab.get("rows", []):
        se = f"± {r['se_cents']:.1f}¢" if r["se_cents"] is not None else ""
        lines.append(f"  {r['rule']:<38}{r['windows']:>5} windows  {r['ev_cents']:+.1f}¢ per contract {se}")
    lines += ["", "Reading:"] + [f"  - {x}" for x in rep["verdict"]]
    return "\n".join(lines)


def edge_status(path: Path | None = None) -> dict:
    """Has the LIVE rule set held up out of sample? Read from the last research run, else the last backtest.
    Every BUY is labelled with this so practice isn't mistaken for a proven edge."""
    rep = saved(path)
    if rep and rep.get("ideas"):
        live = rep["ideas"][0]
        proven = live["verdict"] == "holds up"
        te = live["test"]
        how = (f"unseen-third test: {te.get('trades', 0)} tickets, {te['pnl_per_trade']:+.2f}$ each "
               f"(95% {te['ci_low']:+.2f} … {te['ci_high']:+.2f})") if te.get("trades") else "unseen-third test: no tickets"
        return {"proven": proven, "source": "research", "summary": how}
    bt = B.saved(path)
    wf = (bt or {}).get("walk_forward") or {}
    te = wf.get("live_test") or {}
    if te.get("trades"):
        proven = te["trades"] >= MIN_TEST and te["ci_low"] is not None and te["ci_low"] > 0
        return {"proven": proven, "source": "backtest",
                "summary": f"unseen-third test: {te['trades']} tickets, {te['pnl_per_trade']:+.2f}$ each"}
    return {"proven": False, "source": None, "summary": "not tested yet: run the backtest"}
