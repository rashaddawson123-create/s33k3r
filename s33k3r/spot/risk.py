"""Hard risk rules. Pure functions, no I/O, so every rule is tested on its own."""
from __future__ import annotations

from dataclasses import dataclass


class RiskRuleError(ValueError):
    """A request that would break a hard risk rule."""


@dataclass(frozen=True)
class RiskConfig:
    equity: float = 1000.0          # paper account balance, USD
    risk_pct: float = 1.0           # % of equity risked per trade (rule: 0.5–1.0)
    daily_loss_pct: float = 2.0     # lock the session at this % down on the day (rule: 2.0–3.0)
    max_consec_losses: int = 2      # lock the session after this many losses in a row
    min_rr: float = 2.0             # minimum reward:risk to the first opposing level
    max_leverage: float = 1.0       # spot: position value can't exceed the account

    def __post_init__(self) -> None:
        if not 0.5 <= self.risk_pct <= 1.0:
            raise RiskRuleError(f"risk per trade must be 0.5%–1.0%, got {self.risk_pct}%")
        if not 2.0 <= self.daily_loss_pct <= 3.0:
            raise RiskRuleError(f"daily loss limit must be 2.0%–3.0%, got {self.daily_loss_pct}%")
        if self.equity <= 0:
            raise RiskRuleError("equity must be positive")

    @property
    def risk_usd(self) -> float:
        return self.equity * self.risk_pct / 100

    @property
    def daily_loss_usd(self) -> float:
        return self.equity * self.daily_loss_pct / 100


def reward_risk(entry: float, stop: float, target: float) -> float | None:
    """Reward:risk from entry to target, against entry to stop. None if the stop is on the wrong side."""
    risk = abs(entry - stop)
    if risk == 0 or (target - entry) * (entry - stop) <= 0:
        return None
    return abs(target - entry) / risk


def position_size(cfg: RiskConfig, entry: float, stop: float) -> dict:
    """BTC size that loses exactly `cfg.risk_pct` of equity at the stop, capped so the position's
    value never exceeds equity × max_leverage (on spot with no leverage you can't buy more than you have).
    If the cap bites, the real risk is smaller than the target and `capped` says so."""
    dist = abs(entry - stop)
    if dist <= 0 or entry <= 0:
        raise RiskRuleError("stop must differ from entry")
    btc = cfg.risk_usd / dist
    cap = cfg.equity * cfg.max_leverage
    capped = btc * entry > cap
    if capped:
        btc = cap / entry
    return {"btc": btc, "usd": btc * entry, "risk_usd": btc * dist, "target_risk_usd": cfg.risk_usd,
            "capped": capped, "stop_distance": dist}


def check_stop_move(direction: str, entry: float, old_stop: float, new_stop: float) -> float:
    """Return the new stop, or refuse it if it moves further from entry (stops are never widened)."""
    if direction == "long":
        if new_stop < old_stop:
            raise RiskRuleError(f"refused: moving a long's stop from {old_stop:,.2f} down to {new_stop:,.2f} widens it")
    elif direction == "short":
        if new_stop > old_stop:
            raise RiskRuleError(f"refused: moving a short's stop from {old_stop:,.2f} up to {new_stop:,.2f} widens it")
    else:
        raise RiskRuleError("direction must be long or short")
    return new_stop


def lock_status(cfg: RiskConfig, day_pnl_usd: float, consec_losses: int) -> tuple[bool, str]:
    """(locked, reason). Locked once today's loss reaches the daily limit or after N losses in a row."""
    if day_pnl_usd <= -cfg.daily_loss_usd + 1e-9:
        return True, f"daily loss ${-day_pnl_usd:,.2f} hit the ${cfg.daily_loss_usd:,.2f} limit ({cfg.daily_loss_pct:g}%)"
    if consec_losses >= cfg.max_consec_losses:
        return True, f"{consec_losses} losses in a row (limit {cfg.max_consec_losses})"
    return False, ""
