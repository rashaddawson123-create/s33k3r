"""Turns a strategy's target weights into an account balance. The same code runs the history test and the paper account."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd

from . import markets

COST = 0.0003          # per dollar traded: a Bitcoin fund's spread
FEE = 0.0025 / 252     # fund's yearly fee, per weekday, on what is held
CORE = ("BTC", "ETH")  # always loaded; commodity funds are added for ideas that ask for them


def costs(assets, times: float = 1.0) -> np.ndarray:
    return times * np.array([COST if a in CORE else markets.FUNDS[a] for a in assets])


def fees(assets) -> np.ndarray:
    return np.array([FEE if a in CORE else 0.0 for a in assets])   # a commodity fund's fee is already in its price


class IdeaError(ValueError):
    """The strategy file breaks a rule (looks ahead, borrows, shorts)."""


def file_hash(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def load_idea(path: Path):
    spec = importlib.util.spec_from_file_location("lab_idea_" + Path(path).stem, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.weights.settings = getattr(m, "SETTINGS", [{}])
    m.weights.markets = list(getattr(m, "MARKETS", []))   # commodity funds, by their name in markets.FUNDS
    m.weights.needs = list(getattr(m, "NEEDS", []))   # extra feeds, by their name in data.FEEDS
    m.weights.losing_side = str(getattr(m, "LOSING_SIDE", "")).strip()
    return m.weights


def weights(fn, d: dict[str, pd.DataFrame], setting: int = 0) -> pd.DataFrame:
    """The strategy's target share of the account in each coin after each bar. The rest is cash."""
    w = fn({a: x.copy() for a, x in d.items()}, **getattr(fn, "settings", [{}])[setting])
    w = w.reindex(columns=list(d)).reindex(d["BTC"].index).fillna(0.0).astype(float)
    if (w < -1e-9).any().any():
        raise IdeaError("shorting isn't allowed")
    if (w.sum(axis=1) > 1 + 1e-9).any():
        raise IdeaError("borrowing isn't allowed: weights add up to more than 1")
    for a, x in d.items():
        if "traded" in x and (w[a].diff().abs()[~x["traded"]] > 1e-9).any():
            raise IdeaError(f"trades {a} on a day its market is shut")
    return w


def check_no_lookahead(fn, d: dict[str, pd.DataFrame], cuts: int = 40, seed: int = 0) -> None:
    """Re-run on shortened data: a weight that changes once later prices are hidden was using the future."""
    n, rng = len(d["BTC"]), np.random.default_rng(seed)
    for s in range(len(getattr(fn, "settings", [{}]))):
        full = weights(fn, d, s)
        # every day it trades and the day before, where peeking would show, plus some days at random
        moved = np.flatnonzero(np.abs(np.diff(full.to_numpy(), axis=0)).max(1) > 1e-9) + 1
        for k in sorted({*moved, *(moved - 1), *rng.integers(n // 4, n - 1, cuts)} - {n - 1}):
            part = weights(fn, {a: x.iloc[:k + 1] for a, x in d.items()}, s)
            if not np.allclose(part.to_numpy(), full.iloc[:k + 1].to_numpy(), atol=1e-9):
                raise IdeaError(f"looks ahead: its weights up to {full.index[k].date()} depend on later prices")


def simulate(close: np.ndarray, target: np.ndarray, cost=COST, fee=FEE) -> np.ndarray:
    """Balance after each bar, starting from 1 in cash.

    close is (bars, assets); target is (bars, assets), or (bars, runs, assets) to do many runs at once.
    A bar's target is bought at that bar's close and earns from the next bar on. It trades only when the
    target changes, so holdings drift with the price in between. cost and fee are one number, or one per asset.
    """
    single = target.ndim == 2
    if single:
        target = target[:, None, :]
    bars, runs, assets = target.shape
    cost, fee = np.broadcast_to(cost, assets), np.broadcast_to(fee, assets)
    r = close[1:] / close[:-1] - 1
    w, eq, out = np.zeros((runs, assets)), np.ones(runs), np.empty((bars, runs))
    prev = np.zeros((runs, assets))
    for t in range(bars):
        if t:
            g = 1 + w @ (r[t - 1] - fee)
            eq = eq * g
            w = w * (1 + r[t - 1]) / g[:, None]
        moved = np.abs(target[t] - prev).max(1) > 1e-9
        if moved.any():
            eq = np.where(moved, eq * (1 - np.abs(target[t] - w) @ cost), eq)
            w = np.where(moved[:, None], target[t], w)
        prev = target[t]
        out[t] = eq
    return out[:, 0] if single else out


def worst_drop(eq: np.ndarray) -> float:
    e = np.concatenate([[1.0], eq])
    return float((e / np.maximum.accumulate(e) - 1).min())


def yearly(eq: np.ndarray) -> float:
    return float(eq[-1] ** (252 / max(len(eq) - 1, 1)) - 1)


def timing_p(close: np.ndarray, target: np.ndarray, cost=COST, fee=FEE) -> float:
    """Chance that luck alone does this well.

    Slides the strategy's own buy/sell pattern to every other starting point in the period. That keeps its
    average size and number of trades but breaks any link to what the price did. The answer is the share of
    slid versions that earn at least as much. A strategy that never changes its mind scores 1.
    """
    n = len(target)
    idx = (np.arange(n)[:, None] - np.arange(10, n - 9)[None, :]) % n
    real = simulate(close, target, cost, fee)[-1]
    slid = simulate(close, target[idx], cost, fee)[-1]
    return float((1 + (slid >= real - 1e-12).sum()) / (1 + slid.size))
