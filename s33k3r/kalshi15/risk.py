"""Kalshi sizing and fees. Pure functions.

A contract costs its price (e.g. $0.62) and pays $1.00 if the side wins, $0 if it loses, so the stake is the
whole risk: no stop-loss, no widening, the most you can lose is what you paid. 1R = the stake.
"""
from __future__ import annotations

import math

FEE_RATE = 0.07           # Kalshi taker fee: round_up(0.07 × contracts × price × (1 − price)) to the cent


def fee_total(contracts: int, price: float, rate: float = FEE_RATE) -> float:
    """Kalshi's trading fee for one order, in dollars."""
    if contracts <= 0 or not 0 < price < 1:
        return 0.0
    return math.ceil(rate * contracts * price * (1 - price) * 100 - 1e-9) / 100


def contracts_for(budget: float, price: float, rate: float = FEE_RATE) -> dict:
    """Most contracts whose price plus fee fits in `budget` dollars. Cost (= max loss) never exceeds it."""
    if not 0 < price < 1 or budget <= 0:
        return {"contracts": 0, "fee": 0.0, "cost": 0.0, "payout": 0.0, "profit_if_win": 0.0}
    n = int(budget / price + 1e-9)
    while n > 0 and n * price + fee_total(n, price, rate) > budget + 1e-9:
        n -= 1
    fee = fee_total(n, price, rate)
    cost = round(n * price + fee, 2)
    return {"contracts": n, "fee": fee, "cost": cost, "payout": float(n), "profit_if_win": round(n - cost, 2)}


def edge_per_contract(prob_win: float, price: float, contracts: int, rate: float = FEE_RATE) -> float:
    """Expected profit per $1 contract after fees: chance of winning − price − fee share."""
    n = max(contracts, 1)
    return prob_win - price - fee_total(n, price, rate) / n


def settle_pnl(won: bool, contracts: int, cost: float) -> tuple[float, float]:
    """(P&L in dollars, R-multiple). R = P&L ÷ stake, so a loss is always −1R."""
    pnl = round((contracts if won else 0) - cost, 2)
    return pnl, round(pnl / cost, 2) if cost > 0 else 0.0
