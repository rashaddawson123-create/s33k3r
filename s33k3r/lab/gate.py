"""The fixed test. These numbers were set on 2026-12-29, before any new idea was tried. Don't loosen them
to let an idea through: change them only if Rashad asks, and never because of a result.

1. Screen, on June 2018 to December 2021. A new idea can be looked at here freely.
2. Exam, on January 2022 onward. One try per idea, and at most 20 exams in any 365 days. Each must beat a 1%
   chance of luck, so useless ideas slip through about once in five years of using every exam.
3. Paper, on prices that didn't exist when the idea was frozen. From here the bot looks after itself:
   - Bench: every day, if the drop passes 1.5 times the exam's worst drop; every quarter, if the total result is
     below what the exam says should happen 1 time in 100. An ordinary losing streak is inside that range.
   - Return: at a quarterly check, once the result is back inside the range.
   - Recalibrate: twice a year, the setting with the best history so far becomes a challenger. It runs beside the
     current one for the next half year, on prices neither has seen, and takes over only if it is clearly better.
   - Proven: judged once a year.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import engine

SCREEN = ("2018-06-01", "2021-12-31")
EXAM_FROM = "2022-01-01"
SCREEN_P = 0.20
EXAM_P = 0.01
EXAMS_PER_YEAR = 20
MAX_DROP = -0.35
MAX_SIMILAR = 0.80
QUARTER, HALF, YEAR = 63, 126, 252   # weekdays between checks
DROP_LIMIT = 1.5        # bench when the paper drop is this many times the exam's worst drop
BENCH_TAIL = 0.01
SWAP_TAIL = 0.10        # a challenger must be ahead even at the low end of a 90% one-sided range


def _cut(d, w, a, b=None):
    close = pd.DataFrame({k: x["close"] for k, x in d.items()}).loc[a:b].to_numpy()
    return close, w.loc[a:b].to_numpy()


def _run(d, close, tgt, times: float = 1.0) -> np.ndarray:
    return engine.simulate(close, tgt, engine.costs(d, times), engine.fees(d))


def _numbers(d, close, tgt) -> dict:
    eq = _run(d, close, tgt)
    hold = _run(d, close, np.tile([float(a == "BTC") for a in d], (len(close), 1)))
    return {"yearly": round(engine.yearly(eq), 4), "worst_drop": round(engine.worst_drop(eq), 4),
            "luck": round(engine.timing_p(close, tgt, engine.costs(d), engine.fees(d)), 4),
            "avg_invested": round(float(tgt.sum(1).mean()), 3),
            "hold_btc_yearly": round(engine.yearly(hold), 4), "hold_btc_worst_drop": round(engine.worst_drop(hold), 4)}


def screen(d, w) -> dict:
    n = _numbers(d, *_cut(d, w, *SCREEN))
    n["checks"] = {"made money": n["yearly"] > 0, f"luck at most {SCREEN_P:.0%}": n["luck"] <= SCREEN_P}
    n["passed"] = all(n["checks"].values())
    return n


def exam(d, w, active: dict[str, pd.DataFrame]) -> dict:
    """active: {name: weights} of the strategies already in the bot."""
    close, tgt = _cut(d, w, EXAM_FROM)
    n = _numbers(d, close, tgt)
    late = np.vstack([np.zeros((1, tgt.shape[1])), tgt[:-1]])
    n["yearly_one_day_late"] = round(engine.yearly(_run(d, close, late)), 4)
    n["yearly_triple_cost"] = round(engine.yearly(_run(d, close, tgt, 3)), 4)
    r = np.diff(np.log(_run(d, close, tgt)))
    sim = {}
    for name, aw in active.items():
        o = np.diff(np.log(_run(d, close, _cut(d, aw, EXAM_FROM)[1])))
        sim[name] = round(float(np.corrcoef(r, o)[0, 1]), 3) if r.std() > 0 and o.std() > 0 else 0.0
    n["similar_to"] = sim
    n["through"] = str(d["BTC"].index[-1].date())
    n["checks"] = {
        "made money": n["yearly"] > 0,
        f"luck at most {EXAM_P:.0%}": n["luck"] <= EXAM_P,
        f"worst drop within {-MAX_DROP:.0%}": n["worst_drop"] >= MAX_DROP,
        "still made money one day late": n["yearly_one_day_late"] > 0,
        "still made money at triple cost": n["yearly_triple_cost"] > 0,
        "different from what the bot already runs": max(sim.values(), default=0) < MAX_SIMILAR,
    }
    n["passed"] = all(n["checks"].values())
    return n


def _reshuffled(r: np.ndarray, bars: int, runs: int = 4000, block: int = 20) -> np.ndarray:
    """Total log growth over `bars` days in many made-up histories built from 20-day blocks of r."""
    k = bars // block + 1
    starts = np.random.default_rng(7).integers(0, len(r) - block + 1, (runs, k))
    i = (starts[:, :, None] + np.arange(block)).reshape(runs, -1)[:, :bars]
    return r[i].sum(1)


def expected_low(exam_returns: np.ndarray, bars: int) -> float:
    """The balance (from 1) that a healthy strategy would be under only 1 time in 100 after this many days."""
    return float(np.exp(np.quantile(_reshuffled(exam_returns, bars), BENCH_TAIL)))


def drop_limit(exam_worst_drop: float) -> float:
    return max(DROP_LIMIT * exam_worst_drop, -0.5)


def clearly_better(new: np.ndarray, old: np.ndarray) -> bool:
    diff = np.diff(np.log(new)) - np.diff(np.log(old))
    return bool(np.abs(diff).max() > 1e-12 and np.quantile(_reshuffled(diff, len(diff)), SWAP_TAIL) > 0)


def proven_growth(eq: np.ndarray, steady: np.ndarray, admitted: int, nth_check: int) -> float:
    """Low end of the likely yearly growth, or of the lead over `steady`, whichever is lower. Above 0 = proven.

    steady is an account that always held the strategy's own average size, so a rising market alone can't pass.
    The 2.5% error allowance is shared between strategies let in and between yearly checks (1/2, 1/6, 1/12, ...).
    """
    tail = 0.025 / max(admitted, 1) / (nth_check * (nth_check + 1))
    r = np.diff(np.log(eq))
    lead = r - np.diff(np.log(steady))
    low = min(np.quantile(_reshuffled(x, len(x), runs=20000), tail) for x in (r, lead))
    return float(np.exp(low * 252 / len(r)) - 1)
