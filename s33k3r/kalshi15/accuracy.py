"""Multi-year accuracy test: how good are the price math and pillars 1–3 at calling the side of the strike?

Kalshi's 15-minute BTC markets only go back a few months, so profit can't be tested over years: nobody knows
what Kalshi would have charged. What *can* be tested over years is the part that doesn't need Kalshi prices:

* the engine's chance of YES (`model.fair_prob_yes`): Brier score and calibration;
* the side rule (price at/above the strike → YES): how often that side won;
* the same, only when pillars 1–3 (HTF trend, strike buffer, momentum) all pass.

It rebuilds a "Kalshi-style" window every quarter hour from Binance BTCUSDT 1-minute candles (free public
archive at data.binance.vision, back to 2017):

    strike  = average (OHLC/4) of the minute before the window opens   (Kalshi: BRTI 60-second average)
    result  = YES if the average (OHLC/4) of the window's last minute is at or above the strike

Checks run at 10, 5 and 2 minutes left, on closed candles only, exactly like the live check. Results are split
by year and by market regime:

    crash    BTC down 10%+ in the last 24 hours or 20%+ in the last 7 days
    bull     up more than 10% over the last 30 days
    bear     down more than 10% over the last 30 days
    sideways anything else

Limits: Binance's price is not CF Benchmarks' BRTI, and a one-minute OHLC average is only a stand-in for the
60-second average. Small differences shift a few close calls, not the overall picture.
"""
from __future__ import annotations

import bisect
import csv
import io
import json
import math
import os
import time
import urllib.request
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .. import config, prices
from ..model import fair_prob_yes, sigma_from_closes
from ..spot import pillars as SP
from . import pillars as K

WINDOW = 900
CHECKPOINTS = (600, 300, 120)          # seconds left at each check
M1_BARS = 120
H1_BARS = 1000                        # same as the live check and the backtest
WARMUP_DAYS = 45                      # the 4H 200 EMA needs ~34 days of hourly candles
SOURCES = ("https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1m/",
           "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/spot/monthly/klines/BTCUSDT/1m/")
FIRST_MONTH = (2017, 9)
BINS = 10


def data_dir() -> Path:
    return Path(os.environ.get("S33K3R_BINANCE_DIR", Path(config.DB_PATH).parent / "binance"))


def out_path() -> Path:
    return Path(config.DB_PATH).parent / "backtest" / "accuracy.json"


# ----------------------------------------------------------------------------- data
def months(y0: int, y1: int, now: float | None = None) -> list[tuple[int, int]]:
    """Every finished month from Jan y0 (or the archive start) to Dec y1 (or last month)."""
    t = time.gmtime(now if now is not None else time.time())
    last = (t.tm_year, t.tm_mon - 1) if t.tm_mon > 1 else (t.tm_year - 1, 12)
    out = []
    for y in range(y0, y1 + 1):
        for m in range(1, 13):
            if (y, m) >= FIRST_MONTH and (y, m) <= last:
                out.append((y, m))
    return out


def fname(y: int, m: int) -> str:
    return f"BTCUSDT-1m-{y}-{m:02d}.zip"


def download(ms: list[tuple[int, int]], dest: Path | None = None, progress=None) -> list[Path]:
    """Fetch the monthly zips that aren't on disk yet (≈2–3 MB each). Returns the paths that exist."""
    dest = dest or data_dir()
    dest.mkdir(parents=True, exist_ok=True)
    have = []
    for i, (y, m) in enumerate(ms):
        p = dest / fname(y, m)
        if not (p.exists() and p.stat().st_size > 0):
            for base in SOURCES:
                try:
                    with urllib.request.urlopen(base + p.name, timeout=120) as r:
                        blob = r.read()
                    tmp = p.with_suffix(".part")
                    tmp.write_bytes(blob)
                    tmp.replace(p)
                    break
                except Exception:
                    continue
        if p.exists():
            have.append(p)
        if progress:
            progress(i + 1, len(ms))
    return have


def read_zip(path: Path) -> list[tuple[int, float, float, float, float]]:
    """(t seconds, o, h, l, c) rows. Binance switched to microsecond timestamps in 2025."""
    out = []
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            with z.open(name) as f:
                for row in csv.reader(io.TextIOWrapper(f)):
                    if not row or not row[0].isdigit():
                        continue
                    t = int(row[0])
                    t = t // 1_000_000 if t > 10**14 else t // 1000
                    out.append((t, float(row[1]), float(row[2]), float(row[3]), float(row[4])))
    return out


def load(paths: list[Path]) -> list[dict]:
    rows = []
    for p in sorted(paths):
        rows.extend(read_zip(p))
    rows.sort()
    bars, last = [], None
    for t, o, h, l, c in rows:
        if t != last:
            bars.append({"t": t, "o": o, "h": h, "l": l, "c": c, "v": 0.0})
            last = t
    return bars


# ----------------------------------------------------------------------------- the test
def regime(closes_ts: list[int], closes: list[float], t: float) -> str:
    def ret(back: float) -> float | None:
        i = bisect.bisect_right(closes_ts, t - 60) - 1
        j = bisect.bisect_right(closes_ts, t - back) - 1
        if i < 0 or j < 0 or closes_ts[i] - closes_ts[j] < back * 0.9:
            return None
        return closes[i] / closes[j] - 1
    d1, d7, d30 = ret(86400), ret(7 * 86400), ret(30 * 86400)
    if (d1 is not None and d1 <= -0.10) or (d7 is not None and d7 <= -0.20):
        return "crash"
    if d30 is None:
        return "unknown"
    return "bull" if d30 > 0.10 else "bear" if d30 < -0.10 else "sideways"


def _avg(b: dict) -> float:
    return (b["o"] + b["h"] + b["l"] + b["c"]) / 4


def evaluate(bars: list[dict], start: float, end: float, checkpoints=CHECKPOINTS) -> list[tuple]:
    """One record per (window, checkpoint) for windows opening in [start, end):
    (open_ts, secs_left, regime, engine_yes, side_yes, p123, result_yes, price, strike, sigma)."""
    ts = [b["t"] for b in bars]
    closes = [b["c"] for b in bars]
    pos = {t: i for i, t in enumerate(ts)}
    h1_all = prices.aggregate([dict(b) for b in bars], 3600)
    h1_ts = [b["t"] for b in h1_all]
    ctx_cache: dict[int, dict] = {}
    out = []
    t0 = int(math.ceil(start / WINDOW) * WINDOW)
    for op in range(t0, int(end), WINDOW):
        cl = op + WINDOW
        ks, kf = pos.get(op - 60), pos.get(cl - 60)
        if ks is None or kf is None:
            continue
        strike, final = _avg(bars[ks]), _avg(bars[kf])
        result = 1 if final >= strike else 0
        reg = regime(ts, closes, op)
        for left in checkpoints:
            now = cl - left
            i = pos.get(now - 60)
            if i is None or i < 60:
                continue
            m1 = bars[max(0, i + 1 - M1_BARS):i + 1]
            price = m1[-1]["c"]
            sigma = max(sigma_from_closes([b["c"] for b in m1[-61:]]) or 0, config.SIGMA_FLOOR)
            p = fair_prob_yes(price, strike, sigma, left)
            side = "yes" if price >= strike else "no"
            jj = bisect.bisect_right(h1_ts, now - 3600)
            if jj < 300:
                continue
            if jj not in ctx_cache:
                h1 = h1_all[max(0, jj - H1_BARS):jj]
                h4 = SP.closed(prices.aggregate([dict(b) for b in h1], 14400), 14400, now)
                ctx_cache[jj] = SP.htf_context(h1, h4)
            atr1 = SP.atr(m1)
            p123 = (K.htf(side, [], [], price, ctx_cache[jj]).passed
                    and K.strike_buffer(side, price, strike, atr1).passed
                    and K.momentum(side, m1, atr1).passed)
            out.append((op, left, reg, round(p, 5), side == "yes", p123, result, price, strike, sigma))
    return out


def _year_job(args) -> list[tuple]:
    year, paths = args
    bars = load([Path(p) for p in paths])
    start = time.mktime((year, 1, 1, 0, 0, 0, 0, 0, 0)) - time.timezone
    end = time.mktime((year + 1, 1, 1, 0, 0, 0, 0, 0, 0)) - time.timezone
    return evaluate(bars, start, end)


def _paths_for(year: int, have: dict[tuple[int, int], Path]) -> list[str]:
    """This year's months plus the two before it (warm-up for the HTF EMAs and the 30-day regime)."""
    want = [(year - 1, 11), (year - 1, 12)] + [(year, m) for m in range(1, 13)]
    return [str(have[k]) for k in want if k in have]


def run(y0: int, y1: int, workers: int | None = None, download_progress=None, now: float | None = None,
        dest: Path | None = None) -> dict:
    ms = months(y0 - 1, y1, now)
    paths = download(ms, dest, download_progress)
    have = {}
    for p in paths:
        parts = p.stem.split("-")
        have[(int(parts[2]), int(parts[3]))] = p
    years = [y for y in range(y0, y1 + 1) if any(k[0] == y for k in have)]
    jobs = [(y, _paths_for(y, have)) for y in years]
    recs: list[tuple] = []
    if workers == 1 or len(jobs) <= 1:
        for j in jobs:
            recs.extend(_year_job(j))
    else:
        with ProcessPoolExecutor(max_workers=workers or min(4, os.cpu_count() or 1)) as ex:
            for r in ex.map(_year_job, jobs):
                recs.extend(r)
    return summarize(recs)


# ----------------------------------------------------------------------------- scoring
def _block(rs: list[tuple]) -> dict:
    n = len(rs)
    if not n:
        return {"n": 0}
    brier = sum((r[3] - r[6]) ** 2 for r in rs) / n
    base = sum(r[6] for r in rs) / n
    side_right = sum(r[4] == bool(r[6]) for r in rs) / n
    pil = [r for r in rs if r[5]]
    pw = [max(r[3], 1 - r[3]) for r in rs]           # engine's chance for the strike side
    out = {"n": n, "brier": round(brier, 4), "brier_coinflip": round(base * (1 - base), 4),
           "side_right": round(side_right, 4), "engine_said": round(sum(pw) / n, 4),
           "pillars_n": len(pil)}
    if pil:
        out["pillars_side_right"] = round(sum(r[4] == bool(r[6]) for r in pil) / len(pil), 4)
        out["pillars_engine_said"] = round(sum(max(r[3], 1 - r[3]) for r in pil) / len(pil), 4)
        out["pillars_brier"] = round(sum((r[3] - r[6]) ** 2 for r in pil) / len(pil), 4)
        out["pillars_share"] = round(len(pil) / n, 4)
    return out


def calibration(rs: list[tuple], bins: int = BINS) -> list[dict]:
    buckets = [[] for _ in range(bins)]
    for r in rs:
        buckets[min(int(r[3] * bins), bins - 1)].append(r)
    out = []
    for k, b in enumerate(buckets):
        if b:
            out.append({"lo": k / bins, "hi": (k + 1) / bins, "n": len(b),
                        "predicted": round(sum(r[3] for r in b) / len(b), 4),
                        "actual": round(sum(r[6] for r in b) / len(b), 4)})
    return out


def summarize(recs: list[tuple]) -> dict:
    by = lambda key: {k: _block([r for r in recs if key(r) == k])
                      for k in sorted({key(r) for r in recs})}
    year = lambda r: time.gmtime(r[0]).tm_year
    rep = {"generated": time.time(), "windows": len({r[0] for r in recs}), "checks": len(recs),
           "from": min((r[0] for r in recs), default=None), "to": max((r[0] for r in recs), default=None),
           "overall": _block(recs),
           "by_minutes_left": {str(k // 60): v for k, v in by(lambda r: r[1]).items()},
           "by_regime": {k: v for k, v in by(lambda r: r[2]).items() if k != "unknown"},
           "by_year": {str(k): v for k, v in by(year).items()},
           "calibration": calibration(recs),
           "calibration_pillars": calibration([r for r in recs if r[5]])}
    rep["sigma_scale"] = sigma_scale(recs)
    rep["verdict"] = verdict(rep)
    return rep


SCALES = (0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 1.0, 1.1, 1.2)


def _brier_at(rs: list[tuple], scale: float) -> float:
    tot = 0.0
    for r in rs:
        p = fair_prob_yes(r[7], r[8], r[9] * scale, r[1])
        tot += (p - r[6]) ** 2
    return tot / len(rs)


def sigma_scale(recs: list[tuple], test_years: int = 3) -> dict | None:
    """Walk-forward: is the engine's volatility systematically too high or low? Pick a multiplier on the earlier
    years, judge it on the last `test_years` years it never saw."""
    if not recs or len(recs[0]) < 10:
        return None
    yrs = sorted({time.gmtime(r[0]).tm_year for r in recs})
    if len(yrs) <= test_years:
        return None
    cut = yrs[-test_years]
    train = [r for r in recs if time.gmtime(r[0]).tm_year < cut][::5]       # every 5th check: plenty, 5× faster
    test = [r for r in recs if time.gmtime(r[0]).tm_year >= cut]
    scores = {s: _brier_at(train, s) for s in SCALES}
    best = min(scores, key=scores.get)
    return {"train": f"{yrs[0]}–{cut - 1}", "test": f"{cut}–{yrs[-1]}", "best": best,
            "train_scores": {str(k): round(v, 5) for k, v in scores.items()},
            "test_now": round(_brier_at(test, 1.0), 5), "test_best": round(_brier_at(test, best), 5)}


def verdict(rep: dict) -> list[str]:
    o = rep["overall"]
    if not o.get("n"):
        return ["No data."]
    lines = []
    gap = o["side_right"] - o["engine_said"]
    lines.append(f"The price math is {'well calibrated' if abs(gap) < 0.01 else 'overconfident' if gap < 0 else 'underconfident'}: "
                 f"it gave the strike side {o['engine_said']:.1%} on average and that side won {o['side_right']:.1%}.")
    if o.get("pillars_n"):
        lift = o["pillars_side_right"] - o["pillars_engine_said"]
        lines.append(f"When pillars 1–3 pass ({o['pillars_share']:.0%} of checks) the side wins {o['pillars_side_right']:.1%} "
                     f"vs the engine's {o['pillars_engine_said']:.1%}: the pillars "
                     + (f"add {lift * 100:.1f} points of accuracy beyond the price math." if lift >= 0.01 else
                        "pick spots the price math already rates highly; they add no accuracy of their own." if lift > -0.01 else
                        "do worse than the price math says (momentum tends to reverse)."))
    regs = rep.get("by_regime", {})
    regs = {k: v for k, v in regs.items() if v.get("n", 0) >= 500}
    worst = max(regs.items(), key=lambda kv: kv[1]["brier"], default=None)
    if worst:
        b = worst[1]
        lines.append(f"Hardest regime: {worst[0]} (Brier {b['brier']:.3f}; side won {b['side_right']:.1%} vs engine "
                     f"{b['engine_said']:.1%}).")
    sc = rep.get("sigma_scale")
    if sc and sc.get("best") is not None:
        if sc["test_best"] < sc["test_now"] - 0.001:
            lines.append(f"Volatility fix: scaling the engine's volatility by {sc['best']:.2f} (picked on {sc['train']}) "
                         f"improves Brier on {sc['test']} from {sc['test_now']:.4f} to {sc['test_best']:.4f}. "
                         "Not applied: it still has to beat Kalshi's own price on Kalshi data first.")
        else:
            lines.append(f"Scaling the engine's volatility barely helps on unseen years ({sc['test']}: Brier "
                         f"{sc['test_now']:.4f} → {sc['test_best']:.4f}).")
    lines.append("This tests accuracy only. Profit depends on Kalshi's price, which this can't see: "
                 "Kalshi's own price was slightly more accurate than the engine over the last 90 days.")
    return lines


def save(rep: dict, path: Path | None = None) -> Path:
    path = path or out_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rep, indent=1))
    return path


def saved(path: Path | None = None) -> dict | None:
    path = path or out_path()
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def render(rep: dict) -> str:
    def row(name, b):
        if not b.get("n"):
            return f"  {name:<10} no data"
        s = (f"  {name:<10} {b['n']:>8,} checks  Brier {b['brier']:.3f} (coin flip {b['brier_coinflip']:.3f})  "
             f"side won {b['side_right']:.1%} vs engine {b['engine_said']:.1%}")
        if b.get("pillars_n"):
            s += f" | pillars 1–3 pass {b['pillars_share']:.0%}: won {b['pillars_side_right']:.1%} vs {b['pillars_engine_said']:.1%}"
        return s
    fr = time.strftime("%Y-%m-%d", time.gmtime(rep["from"])) if rep.get("from") else "?"
    to = time.strftime("%Y-%m-%d", time.gmtime(rep["to"])) if rep.get("to") else "?"
    out = [f"MULTI-YEAR ACCURACY  {fr} → {to}  ({rep['windows']:,} windows, {rep['checks']:,} checks, Binance 1m)", "",
           row("ALL", rep["overall"]), "", "By regime:"]
    out += [row(k, v) for k, v in rep["by_regime"].items()]
    out += ["", "By minutes left:"] + [row(k + " min", v) for k, v in rep["by_minutes_left"].items()]
    out += ["", "By year:"] + [row(k, v) for k, v in rep["by_year"].items()]
    out += ["", "Calibration (engine chance of YES → how often YES won):"]
    out += [f"  {c['lo']:.0%}–{c['hi']:.0%}: said {c['predicted']:.1%}, won {c['actual']:.1%}  ({c['n']:,})"
            for c in rep["calibration"]]
    out += ["", "Verdict:"] + ["  " + v for v in rep["verdict"]]
    return "\n".join(out)
