"""Calibration: when the engine says 70%, does that side win about 70% of the time?

Three sources, all checked the same way (bins of the predicted chance vs how often that side won):

- tickets   your Kalshi paper tickets in the journal (engine chance at entry vs the real result)
- watched   every live check the dashboard or `watch` ran: one engine chance per window per minute left,
            saved to kalshi_predictions.csv and matched with Kalshi's result once the window settles
            (kalshi_results.json). Kalshi's own price at that moment is saved too, so the engine can be
            compared with the market: if the engine isn't better calibrated than Kalshi, its "edge" isn't real.
- backtest  the same numbers from past windows (see backtest.py)

Brier score = average of (chance − outcome)², lower is better. 0.25 is a coin flip.
Only live checks are recorded (simulated ones would teach nothing).
"""
from __future__ import annotations

import csv
import json
import time
from pathlib import Path

from ..spot import journal

EDGES = (0.5, 0.6, 0.7, 0.8, 0.9, 1.0001)       # bins of the favoured side's chance
PRED_FIELDS = ["ticker", "close_ts", "secs_left", "prob_yes", "market_yes", "call", "score", "checked_at"]
RESOLVE_PER_PASS = 6                            # Kalshi lookups per pass, to stay polite
MAX_RESOLVE_AGE = 3 * 86400                     # stop asking about a window after this long


def _dir(path: Path | None) -> Path:
    return path or journal.folder()


def market_yes(yes_ask: float | None, no_ask: float | None) -> float | None:
    """Kalshi's own chance of YES: the middle of the YES ask and the YES bid (= 1 − NO ask)."""
    if yes_ask is None and no_ask is None:
        return None
    if yes_ask is None:
        return 1 - no_ask
    if no_ask is None:
        return yes_ask
    return (yes_ask + (1 - no_ask)) / 2


def predictions(path: Path | None = None) -> list[dict]:
    p = _dir(path) / "kalshi_predictions.csv"
    if not p.exists():
        return []
    with p.open(newline="") as f:
        return list(csv.DictReader(f))


def results(path: Path | None = None) -> dict[str, str]:
    p = _dir(path) / "kalshi_results.json"
    return json.loads(p.read_text()) if p.exists() else {}


def record(plan: dict | None, call: str, score: int, now: float | None = None, path: Path | None = None) -> bool:
    """Save the engine's chance for this window at this minute (once per window per minute left)."""
    if not plan or plan.get("prob_yes") is None or not plan.get("strike"):
        return False
    now = now or time.time()
    left = int(max(plan["close_ts"] - now, 0) // 60 * 60)
    d = _dir(path)
    p = d / "kalshi_predictions.csv"
    have = {(r["ticker"], r["secs_left"]) for r in predictions(path)[-40:]}
    if (plan["ticker"], str(left)) in have:
        return False
    m = market_yes(plan.get("yes_ask"), plan.get("no_ask"))
    d.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with p.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=PRED_FIELDS)
        if new:
            w.writeheader()
        w.writerow({"ticker": plan["ticker"], "close_ts": int(plan["close_ts"]), "secs_left": left,
                    "prob_yes": f"{plan.get('engine_yes', plan['prob_yes']):.4f}", "market_yes": "" if m is None else f"{m:.4f}",
                    "call": call, "score": score, "checked_at": int(now)})
    return True


async def resolve(fetch_result, now: float | None = None, path: Path | None = None) -> int:
    """Look up results for watched windows that have closed. Returns how many were filled in."""
    now = now or time.time()
    res = results(path)
    todo = sorted({(r["ticker"], int(r["close_ts"])) for r in predictions(path)
                   if r["ticker"] not in res and now - MAX_RESOLVE_AGE < int(r["close_ts"]) < now - 60},
                  key=lambda x: x[1])[:RESOLVE_PER_PASS]
    got = 0
    for ticker, _ in todo:
        try:
            r = await fetch_result(ticker)
        except Exception:  # noqa: BLE001  try again next pass
            continue
        if r in ("yes", "no"):
            res[ticker] = r
            got += 1
    if got:
        d = _dir(path)
        d.mkdir(parents=True, exist_ok=True)
        (d / "kalshi_results.json").write_text(json.dumps(res, indent=0))
    return got


def score(pairs: list[tuple[float, int]]) -> dict:
    """`pairs` = (chance of YES, 1 if YES won else 0). Bins use the favoured side's chance (50–100%)."""
    if not pairs:
        return {"n": 0, "brier": None, "bins": []}
    brier = sum((p - o) ** 2 for p, o in pairs) / len(pairs)
    fav = [(max(p, 1 - p), int((p >= 0.5) == bool(o))) for p, o in pairs]
    bins = []
    for lo, hi in zip(EDGES, EDGES[1:]):
        xs = [(p, w) for p, w in fav if lo <= p < hi]
        if xs:
            bins.append({"lo": lo, "hi": min(hi, 1.0), "n": len(xs), "predicted": sum(p for p, _ in xs) / len(xs),
                         "actual": sum(w for _, w in xs) / len(xs)})
    return {"n": len(pairs), "brier": brier, "bins": bins}


def summary(path: Path | None = None) -> dict:
    """Calibration of the engine (and of Kalshi's price) on watched windows, and of your tickets."""
    res = results(path)
    eng, mkt, windows = [], [], set()
    for r in predictions(path):
        out = res.get(r["ticker"])
        if out not in ("yes", "no"):
            continue
        o = int(out == "yes")
        windows.add(r["ticker"])
        eng.append((float(r["prob_yes"]), o))
        if r["market_yes"]:
            mkt.append((float(r["market_yes"]), o))
    tix = []
    for r in journal.rows(path):
        if r["source"] not in journal.BOT_SOURCES and r["direction"] in ("yes", "no") and r["prob_win"] and r["result"] in ("yes", "no"):
            pw = float(r["prob_win"])
            tix.append((pw if r["direction"] == "yes" else 1 - pw, int(r["result"] == "yes")))
    return {"watched": {"engine": score(eng), "market": score(mkt), "windows": len(windows),
                        "pending": len({r["ticker"] for r in predictions(path)} - set(res))},
            "tickets": score(tix)}
