"""The S33K3R v2 verdict card, in the project's required format."""
from __future__ import annotations

from .verdict import Verdict


def _usd(x: float | None) -> str:
    return f"${x:,.2f}" if x is not None else "—"


def render(v: Verdict, state: dict | None = None) -> str:
    lines = [f"### S33K3R v2 VERDICT: `{v.call}`  (PAPER TRADE)"]
    if v.call == "SESSION LOCKED":
        lines += ["", "**SESSION LOCKED — STEP AWAY**", f"- Reason: {v.lock_reason}",
                  "- No more setups today. The lock clears tomorrow."]
        return "\n".join(lines + _footer(state))
    if v.price is not None:
        lines.append(f"_BTC/USD {_usd(v.price)}_")
    lines.append(f"- **Confluence Score:** `{v.score} / 4`")
    for i, p in enumerate(v.pillars, 1):
        lines.append(f"  - [{'Pass' if p.passed else 'Fail'}] **{i}. {p.name}:** {p.reason}")
    if v.call.startswith("ENTER") and v.plan and v.size:
        pl, sz = v.plan, v.size
        lines += ["", "- **Trade Plan:**",
                  f"  - **Entry Zone:** {_usd(pl['entry'])}",
                  f"  - **Hard Stop-Loss (Invalidation):** {_usd(pl['stop'])} (risk {_usd(pl['risk'])} per BTC)",
                  f"  - **Take-Profit 1 (1.5R):** {_usd(pl['tp1'])} (take partial, move stop to breakeven)",
                  f"  - **Take-Profit 2 (Runner):** {_usd(pl['target'])} ({pl['target_name']}, {pl['rr']:.2f}R)",
                  f"  - **Max Position Size:** {sz['btc']:.5f} BTC ({_usd(sz['usd'])}), risking {_usd(sz['risk_usd'])}"]
        if sz["capped"]:
            lines.append(f"    - Capped at your account value: the full {_usd(sz['target_risk_usd'])} risk "
                         "would need leverage, so this trade risks less.")
    else:
        lines += ["", f"- **Missing:** {v.missing}"]
        if v.wait_for:
            lines.append(f"- **Valid later if:** {v.wait_for}")
    return "\n".join(lines + _footer(state))


def _footer(state: dict | None) -> list[str]:
    if not state:
        return []
    return ["", f"_Paper equity {_usd(state['equity'])} · today {state['day_pnl']:+,.2f} · "
                f"{state['trades_today']} trade(s) today · losing streak {state['streak']}_"]
