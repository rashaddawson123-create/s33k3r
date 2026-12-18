"""Run the four pillars in order and produce one verdict."""
from __future__ import annotations

import statistics
import time
from dataclasses import dataclass, field

from . import pillars as P
from .risk import RiskConfig, position_size


@dataclass
class Verdict:
    call: str                                   # ENTER LONG | ENTER SHORT | NO TRADE | SESSION LOCKED
    pillars: list[P.Pillar] = field(default_factory=list)
    plan: dict | None = None
    size: dict | None = None
    missing: str = ""                           # first failing factor
    wait_for: str = ""                          # what would make the setup valid
    lock_reason: str = ""
    price: float | None = None

    @property
    def score(self) -> int:
        return sum(p.passed for p in self.pillars)


def _skipped(name: str) -> P.Pillar:
    return P.Pillar(name, False, "not checked: no trade direction from the higher timeframe")


def evaluate(data: dict, cfg: RiskConfig, news_clear: bool = False, now: float | None = None,
             locked: bool = False, lock_reason: str = "") -> Verdict:
    now = now or time.time()
    if locked:
        return Verdict("SESSION LOCKED", lock_reason=lock_reason)
    m5, m15 = P.closed(data["m5"], 300, now), P.closed(data["m15"], 900, now)
    h1, h4 = P.closed(data["h1"], 3600, now), P.closed(data["h4"], 14400, now)
    quotes = data.get("quotes") or {}
    price = statistics.median(quotes.values()) if quotes else data["m5"][-1]["c"]
    atr15 = P.atr(m15) or 0.0

    p1 = P.htf_trend(h1, h4, price)
    direction = p1.data.get("direction")
    if not direction or not atr15:
        ps = [p1, _skipped("Key Location"), _skipped("Momentum & Volatility"), _skipped("R:R & Execution Sanity")]
        return _no_trade(ps, price)

    lvls = P.levels(m15, h1, h4, now)
    p2 = P.key_location(direction, price, lvls, atr15)
    p3 = P.momentum(direction, m5)
    pl = P.plan(direction, price, p2.data.get("level"), m5, lvls, atr15)
    data_age = now - (m5[-1]["t"] + 300) if m5 else 1e9
    p4 = P.execution(direction, pl, quotes, data_age, news_clear, cfg.min_rr)
    ps = [p1, p2, p3, p4]
    if not all(p.passed for p in ps):
        return _no_trade(ps, price, pl)
    return Verdict("ENTER LONG" if direction == "long" else "ENTER SHORT", ps, pl,
                   position_size(cfg, pl["entry"], pl["stop"]), price=price)


def _no_trade(ps: list[P.Pillar], price: float, pl: dict | None = None) -> Verdict:
    first = next(p for p in ps if not p.passed)
    return Verdict("NO TRADE", ps, pl, missing=f"{first.name}: {first.reason}", wait_for=first.wait_for, price=price)
