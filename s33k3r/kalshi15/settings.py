"""Kalshi-mode settings you can change (data/spot/kalshi_settings.json).

engine_weight  how much the engine's own chance counts against Kalshi's price when judging the edge.
               1.0 = engine only (the original rule); 0.5 = halfway (in log-odds) between the engine and
               the market; 0 = market only (never an edge). The backtest suggests a value from past data
               and `backtest --apply` saves it only when the unseen test stretch agrees.
min_edge       smallest edge (after fees, per $1 contract) pillar 4 accepts. Default 3¢; 1–10¢ allowed.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from ..spot import journal

DEFAULTS = {"engine_weight": 1.0, "min_edge": 0.03}


def _path(path: Path | None = None) -> Path:
    return (path or journal.folder()) / "kalshi_settings.json"


def load(path: Path | None = None) -> dict:
    p = _path(path)
    return {**DEFAULTS, **(json.loads(p.read_text()) if p.exists() else {})}


def save(changes: dict, path: Path | None = None) -> dict:
    s = {**load(path), **changes}
    w = float(s["engine_weight"])
    if not 0 < w <= 1:
        raise ValueError("engine weight must be above 0 and at most 1")
    if not 0.01 <= float(s["min_edge"]) <= 0.10:
        raise ValueError("minimum edge must be between 1¢ and 10¢")
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(s, indent=2))
    return s


def _logit(p: float) -> float:
    p = min(max(p, 0.001), 0.999)
    return math.log(p / (1 - p))


def blend(engine_yes: float, market_yes: float | None, weight: float) -> float:
    """Chance of YES mixing the engine and Kalshi's price in log-odds. No market price → engine alone."""
    if market_yes is None or weight >= 1:
        return engine_yes
    z = weight * _logit(engine_yes) + (1 - weight) * _logit(market_yes)
    return 1 / (1 + math.exp(-z))


def evaluate_kwargs(path: Path | None = None) -> dict:
    """What live checks pass to verdict.evaluate from these settings."""
    s = load(path)
    return {"engine_weight": float(s["engine_weight"]), "min_edge": float(s["min_edge"])}
