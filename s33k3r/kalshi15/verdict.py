"""Run the four Kalshi pillars and produce one verdict: BUY YES, BUY NO, NO TRADE or SESSION LOCKED.

Paper only: a verdict is a suggestion to record, never an order.
"""
from __future__ import annotations

import statistics
import time
from dataclasses import dataclass, field

from .. import config
from ..model import fair_prob_yes, sigma_from_closes
from ..spot import pillars as SP
from ..spot.pillars import Pillar
from ..spot.risk import RiskConfig
from . import news
from . import pillars as K
from .calibration import market_yes
from .settings import blend
from .risk import FEE_RATE, contracts_for, edge_per_contract


@dataclass
class KVerdict:
    call: str                                    # BUY YES | BUY NO | NO TRADE | SESSION LOCKED
    pillars: list[Pillar] = field(default_factory=list)
    plan: dict | None = None                     # the odds and sizing the engine measured (also on NO TRADE)
    missing: str = ""
    wait_for: str = ""
    lock_reason: str = ""
    price: float | None = None
    market: dict | None = None

    @property
    def score(self) -> int:
        return sum(p.passed for p in self.pillars)


def evaluate(d: dict, cfg: RiskConfig, news_clear: bool = False, now: float | None = None,
             locked: bool = False, lock_reason: str = "", budget: float | None = None,
             htf_ctx: dict | None = None, engine_weight: float = 1.0, events: list | None = None,
             news_filter: bool = True, min_edge: float = K.MIN_EDGE) -> KVerdict:
    """`budget` = most dollars one paper ticket may cost (default: 1% of equity, i.e. $10 on $1,000).
    `htf_ctx` = precomputed 1H/4H context (backtest speed-up; live checks leave it None).
    `engine_weight` = how much the engine counts against Kalshi's price (settings.py; 1.0 = engine only).
    `events` = extra scheduled events (news.extra_events); `news_filter` False turns the automatic skip off."""
    if locked:
        return KVerdict("SESSION LOCKED", lock_reason=lock_reason)
    now = now or d.get("now") or time.time()
    m = d.get("market")
    m1 = SP.closed(d["m1"], 60, now)
    quotes = d.get("quotes") or {}
    price = statistics.median(quotes.values()) if quotes else d["m1"][-1]["c"]
    if not m:
        nxt = (now // 900 + 1) * 900
        ps = [Pillar(n, False, "not checked: no open Kalshi window") for n in K.NAMES]
        return KVerdict("NO TRADE", ps, missing="no Kalshi 15-minute window is open right now",
                        wait_for=f"the next window (opens on the quarter hour, {time.strftime('%H:%M', time.localtime(nxt))})",
                        price=price)

    strike = m.get("floor_strike")
    side = "yes" if not strike or price >= strike else "no"
    secs_left = m["close_ts"] - now
    sigma = max(sigma_from_closes([b["c"] for b in m1[-61:]]) or 0, config.SIGMA_FLOOR)
    index = d.get("index") or []
    obs_avg = None
    if index:
        # the real settlement index: its latest value, its own 10-second volatility over 10 minutes, and in the
        # final minute the average so far (Kalshi settles on the 60-second average of BRTI)
        price = index[-1][1]
        recent = [v for t, v in index if t >= index[-1][0] - 600][::10]
        sigma = max(sigma_from_closes(recent, 10.0) or 0, config.SIGMA_FLOOR)
        seen = [v for t, v in index if t >= m["close_ts"] - 60]
        obs_avg = sum(seen) / len(seen) if seen and secs_left < 60 else None
        side = "yes" if not strike or price >= strike else "no"
    engine_yes = fair_prob_yes(price, strike, sigma, secs_left, obs_avg) if strike else 0.5
    mkt_yes = market_yes(m.get("yes_ask"), m.get("no_ask"))
    prob_yes = blend(engine_yes, mkt_yes, engine_weight)
    prob_win = prob_yes if side == "yes" else 1 - prob_yes
    ask = m.get(f"{side}_ask")
    budget = cfg.risk_usd if budget is None else min(budget, cfg.risk_usd)
    size = contracts_for(budget, ask, FEE_RATE) if ask else contracts_for(0, 0.5)
    edge = edge_per_contract(prob_win, ask, size["contracts"] or 1) if ask else None
    atr1 = SP.atr(m1)
    data_age = now - (m1[-1]["t"] + 60) if m1 else 1e9

    ps = [K.htf(side, SP.closed(d["h1"], 3600, now), SP.closed(d["h4"], 14400, now), price, htf_ctx),
          K.strike_buffer(side, price, strike, atr1),
          K.momentum(side, m1, atr1),
          K.edge(side, prob_win, ask, size, edge, secs_left, quotes, data_age, news_clear,
                 news.blocked(m["open_ts"], m["close_ts"], m1, events) if news_filter else None, min_edge)]
    plan = {"ticker": m["ticker"], "side": side, "price": ask, **size, "prob_yes": prob_yes, "prob_win": prob_win,
            "engine_yes": engine_yes, "market_yes": mkt_yes, "engine_weight": engine_weight,
            "edge": edge, "strike": strike, "price_source": "BRTI" if index else "exchanges", "strike_estimated": bool(m.get("strike_estimated")),
            "secs_left": secs_left, "open_ts": m["open_ts"], "close_ts": m["close_ts"],
            "yes_ask": m.get("yes_ask"), "no_ask": m.get("no_ask"), "sigma": sigma, "budget": budget}
    if all(p.passed for p in ps):
        return KVerdict(f"BUY {side.upper()}", ps, plan, price=price, market=m)
    first = next(p for p in ps if not p.passed)
    return KVerdict("NO TRADE", ps, plan, missing=f"{first.name}: {first.reason}", wait_for=first.wait_for,
                    price=price, market=m)
