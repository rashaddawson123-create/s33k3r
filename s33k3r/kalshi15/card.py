"""The Kalshi verdict card, in the project's required format."""
from __future__ import annotations

import time

from .verdict import KVerdict


def _usd(x: float | None) -> str:
    return f"${x:,.2f}" if x is not None else "—"


def _c(x: float | None) -> str:
    return f"{x * 100:.0f}¢" if x is not None else "—"


def render(v: KVerdict, state: dict | None = None, asset: str = "BTC") -> str:
    lines = [f"### S33K3R v2 VERDICT: `{v.call}`  (KALSHI 15m · PAPER TRADE)"]
    if v.call == "SESSION LOCKED":
        lines += ["", "**SESSION LOCKED — STEP AWAY**", f"- Reason: {v.lock_reason}",
                  "- No more setups today. The lock clears tomorrow."]
        return "\n".join(lines + _footer(state))
    p = v.plan
    head = f"_{asset} {_usd(v.price)}"
    if p:
        est = " (estimated)" if p.get("strike_estimated") else ""
        head += (f" · strike {_usd(p['strike'])}{est} · {p['ticker']} · closes "
                 f"{time.strftime('%H:%M', time.localtime(p['close_ts']))} ({p['secs_left'] / 60:.1f} min left)")
    lines.append(head + "_")
    lines.append(f"- **Confluence Score:** `{v.score} / 4`")
    for i, pl in enumerate(v.pillars, 1):
        lines.append(f"  - [{'Pass' if pl.passed else 'Fail'}] **{i}. {pl.name}:** {pl.reason}")
    if v.call.startswith("BUY") and p:
        S = p["side"].upper()
        lines += ["", "- **Trade Plan (paper):**",
                  f"  - **Buy:** {p['contracts']} × {S} on {p['ticker']} at {_c(p['price'])} or better (limit order)",
                  f"  - **Total cost = max loss:** {_usd(p['cost'])} (incl. {_usd(p['fee'])} fee). No stop: you lose this if {S} is wrong.",
                  f"  - **If {S} wins:** paid {_usd(p['payout'])}, profit {_usd(p['profit_if_win'])} "
                  f"(+{p['profit_if_win'] / p['cost']:.2f}R)",
                  f"  - **Engine chance vs Kalshi:** {p['prob_win']:.0%} vs {_c(p['price'])} → edge "
                  f"+{p['edge'] * 100:.1f}¢ per contract after fees",
                  "  - **Hold to settlement.** Don't add to it, and no second ticket until this one settles."]
    else:
        lines += ["", f"- **Missing:** {v.missing}"]
        if v.wait_for:
            lines.append(f"- **Valid later if:** {v.wait_for}")
        if p and p.get("price") is not None:
            lines.append(f"- _Odds: engine YES {p['prob_yes']:.0%} · Kalshi YES {_c(p['yes_ask'])} / NO {_c(p['no_ask'])}_")
    return "\n".join(lines + _footer(state))


def _footer(state: dict | None) -> list[str]:
    if not state:
        return []
    return ["", f"_Paper equity {_usd(state['equity'])} · today {state['day_pnl']:+,.2f} · "
                f"{state['trades_today']} trade(s) today · losing streak {state['streak']}_"]
