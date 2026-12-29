"""Proof tracker: is the Early-blend grade-A edge real in live trading?

Live, each call wins or loses about 50¢, so luck is far bigger than any edge and it takes hundreds of calls to know.
This module keeps the score honestly:

* Only settled grade-A calls (graded on edge alone, exactly like the backtest) for the headline strategy.
* Only calls made under the CURRENT rules and the CURRENT lines. Change either and the count starts over:
  tweaking after seeing results is how fake edges get made.
* The lines are fixed here, written down BEFORE any results came in. Don't move them.
* Rounds are counted, not calls: BTC, ETH and SOL calls in the same round move together, so they are averaged into one.
* Several coins can feed one combined record, but a coin only counts once its own backtest showed
  grade A above zero (its data/<coin>/blend_report.json). Other coins are shown, not counted.

The lines, second version, agreed Dec 28, 2026 (no grade-A call had counted that month). Whichever comes first decides,
and it stays decided:
  1. SHELVED    the recent pace can't reach 200 rounds in 8 weeks. It keeps recording in case the pace comes back.
  2. STOP       from round 30 on, the whole 95% range of the results is below zero.
  3. GO SMALL   one look, at exactly 200 rounds. Kalshi's price 60 s after each call, minus what was paid and the fee,
                must have its whole 95% range above zero, AND the average result must be zero or better. If not: STOP.
  4. PROVEN     a pretend $1, multiplied after every round by (1 + 0.21 x result in dollars), ever reaches $20.
                With no edge that happens at most 5% of the time, however often you look.
Why the first version went: at 100 calls a strategy with no edge at all had a 34% chance of "go small", and looking
for "proven" after every call let about 16% of them through by call 1,000.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import sqlite3
import time
from pathlib import Path

from . import config
from . import rules as rules_mod

# Agreed Dec 28, 2026, before any result under these lines. Do not change after seeing results: raise "version" instead,
# which restarts the count.
LINES = {
    "version": 2,
    "backtest": 0.05,        # what the full-year backtest showed, per contract after fees
    "early_stop_n": 30,      # from here on: stop if the whole 95% range is below zero
    "look_n": 200,           # the one look for "go small"
    "marks_min": 0.9,        # share of those rounds that must have a 60-second price
    "bet": 0.21,             # share of the pretend bankroll behind each contract
    "goal": 20.0,            # the pretend $1 must reach this
    "pace_days": 56,         # shelved if 200 rounds can't come in this many days
}


# Calls made before Dec 26, 2026 used Kalshi's market list, which ran many seconds late: they were scored on prices
# nobody could buy at. The mark keeps them out of the record. Change it only if the source of prices changes again.
QUOTES = "b1-"


def rules_sig(rules: dict | None) -> str:
    """Short fingerprint of a strategy's rules, the proof lines and the price source. Change one and the count restarts."""
    key = {"rules": rules or {}, "lines": LINES["version"]}
    return QUOTES + hashlib.sha1(json.dumps(key, sort_keys=True).encode()).hexdigest()[:10]


def coin_dir(coin: str) -> Path:
    return config.ROOT / "data" if coin == "btc" else config.ROOT / "data" / coin


def current_sig(coin: str, strategy: str) -> str | None:
    """Fingerprint of the strategy's rules as saved for that coin (None if no saved setup)."""
    try:
        sts = json.loads((coin_dir(coin) / "strategies.json").read_text())
    except (OSError, ValueError):
        return None
    st = next((s for s in sts if s.get("id") == strategy), None)
    return rules_sig(st.get("rules")) if st else None


def backtest_ok(coin: str) -> dict:
    """Did this coin's own backtest show grade A above zero? (blend --strategy early_blend --coin X)"""
    try:
        rep = json.loads((coin_dir(coin) / "blend_report.json").read_text())
    except (OSError, ValueError):
        return {"ok": False, "why": "no backtest yet"}
    a = ((rep.get("strategy_check") or {}).get("by_grade") or {}).get("A") or {}
    if not a.get("n"):
        return {"ok": False, "why": "backtest has no grade-A calls"}
    lo, avg = a.get("ci_low"), a.get("avg_pnl")
    ok = lo is not None and lo > 0
    return {"ok": ok, "n": a["n"], "avg": avg, "lo": lo, "hi": a.get("ci_high"),
            "why": "backtest grade A above zero" if ok else "backtest grade A not clearly above zero"}


def counts_toward(coin: str, bt: dict | None = None) -> bool:
    """BTC is the coin the +5¢ was proven on (full year, all 4 quarters), so it always counts.
    Any other coin counts only once its own backtest shows grade A clearly above zero."""
    return coin == "btc" or bool((bt or backtest_ok(coin))["ok"])


def coin_calls(coin: str, strategy: str, sig: str | None, db: sqlite3.Connection | None = None) -> dict:
    """Settled grade-A (edge-only) calls for one coin under the current rules, plus how many were dropped."""
    path = coin_dir(coin) / "s33k3r.db"
    own = db is None
    if own:
        if not path.exists():
            return {"rows": [], "older_rules": 0, "found": False}
        try:
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        except sqlite3.Error:
            return {"rows": [], "older_rules": 0, "found": False}
    db.row_factory = sqlite3.Row
    try:
        cols = {r[1] for r in db.execute("PRAGMA table_info(calls)")}
        if not cols:
            return {"rows": [], "older_rules": 0, "found": True}
        rows = [dict(r) for r in db.execute(
            "SELECT * FROM calls WHERE result!='' AND strategy=? ORDER BY opened_ts", [strategy])]
    except sqlite3.Error:
        return {"rows": [], "older_rules": 0, "found": False}
    finally:
        if own:
            db.close()
    a = [r for r in rows if r.get("edge") is not None and rules_mod.grade(r["edge"]) == "A"]
    # only calls made on real order book prices, under the current rules
    keep = [r for r in a if (r.get("rules_sig") or "").startswith(QUOTES) and sig in (None, r["rules_sig"])]
    for r in keep:
        r["coin"] = coin
    return {"rows": keep, "older_rules": len(a) - len(keep), "found": True}


def stats(pnl: list[float]) -> dict:
    n = len(pnl)
    if not n:
        return {"n": 0, "avg": None, "lo": None, "hi": None, "sd": None, "wins": 0, "total": 0.0}
    avg = sum(pnl) / n
    sd = math.sqrt(sum((x - avg) ** 2 for x in pnl) / (n - 1)) if n > 1 else None
    half = 1.96 * sd / math.sqrt(n) if sd is not None else None
    return {"n": n, "avg": avg, "sd": sd, "lo": avg - half if half is not None else None,
            "hi": avg + half if half is not None else None,
            "wins": sum(1 for x in pnl if x > 0), "total": round(sum(pnl), 4)}


def markout(r: dict) -> float | None:
    """What a call was worth 60 s later: Kalshi's middle price for our side, minus the price paid and the fee."""
    if r.get("mid60") is None:
        return None
    mid = r["mid60"] if r["side"] == "YES" else 1 - r["mid60"]
    return mid - r["price"] - (r.get("fee") or 0.0)


def rounds(calls: list[dict]) -> list[dict]:
    """One entry per round, oldest first. Coins called in the same round are averaged."""
    by: dict[int, list[dict]] = {}
    for r in calls:
        by.setdefault(round(r["close_ts"] or r["opened_ts"]), []).append(r)
    out = []
    for t in sorted(by):
        rs = by[t]
        ms = [m for m in map(markout, rs) if m is not None]
        out.append({"t": t, "pnl": sum(r["pnl"] for r in rs) / len(rs),
                    "mark": sum(ms) / len(ms) if ms else None, "coins": sorted({r.get("coin") or "" for r in rs})})
    return out


def pace(coins: list[str], rs: list[dict], now: float) -> float | None:
    """Grade-A rounds to expect in `pace_days`: the better of the backtest's last 3 months and the last 28 live days.
    None if neither is known."""
    days, seen = LINES["pace_days"], []
    for c in coins:
        try:
            rep = json.loads((coin_dir(c) / "blend_report.json").read_text())
        except (OSError, ValueError):
            continue
        ms = ((rep.get("strategy_check") or {}).get("by_month") or [])[-3:]
        covered = sum(m.get("rounds") or 0 for m in ms) / 96
        if covered >= 28:
            seen.append(sum((m.get("grade_a") or {}).get("n") or 0 for m in ms) / covered * days)
    live = None
    if rs and now - rs[0]["t"] >= 28 * 86400:
        live = sum(1 for r in rs if r["t"] >= now - 28 * 86400) / 28 * days
    known = ([sum(seen)] if seen else []) + ([live] if live is not None else [])
    return max(known) if known else None


def look(rs: list[dict]) -> dict:
    """The one look at 200 rounds. Always the FIRST 200, so the answer can't drift as more come in."""
    first = rs[:LINES["look_n"]]
    ms = [r["mark"] for r in first if r["mark"] is not None]
    m, p = stats(ms), stats([r["pnl"] for r in first])
    enough = len(ms) >= LINES["marks_min"] * LINES["look_n"]
    return {"marks": m["n"], "mark_avg": m["avg"], "mark_lo": m["lo"], "mark_hi": m["hi"], "avg": p["avg"],
            "enough_marks": enough, "passed": bool(enough and m["lo"] is not None and m["lo"] > 0 and p["avg"] >= 0)}


def verdict(rs: list[dict], pace: float | None = None) -> dict:
    """Walk the rounds in order. The first line that is reached decides, and later rounds can't undo it."""
    L, bank, small = LINES, 1.0, None
    total = sq = 0.0
    out = lambda stage, label, text, at=None: {"stage": stage, "label": label, "text": text, "at": at,  # noqa: E731
                                               "bank": round(bank, 4), "look": small}
    for i, r in enumerate(rs, 1):
        bank *= 1 + L["bet"] * r["pnl"]
        total += r["pnl"]; sq += r["pnl"] ** 2
        if bank >= L["goal"]:
            return out("proven", "Proven", f"The pretend $1 reached ${L['goal']:.0f} at round {i}. Luck alone does that at most 5% "
                       "of the time.", i)
        if i >= L["early_stop_n"]:
            avg = total / i
            sd = math.sqrt(max(0.0, sq - i * avg * avg) / (i - 1))
            if avg + 1.96 * sd / math.sqrt(i) < 0:
                return out("stop", "Stop", f"At round {i} even the best case was below zero. The edge isn't showing up live.", i)
        if i == L["look_n"]:
            small = look(rs)
            if not small["passed"]:
                why = (f"only {small['marks']} of {i} rounds had a price 60 seconds later, so it can't be judged"
                       if not small["enough_marks"] else
                       "the average result was below zero" if small["avg"] < 0 else
                       "Kalshi's price a minute later wasn't clearly better than what was paid")
                return out("stop", "Stop", f"Didn't pass its one look at {i} rounds: {why}.", i)
    n = len(rs)
    if small:
        return out("go_small", "Go small", f"Passed its one look at {L['look_n']} rounds. OK to trade 1 contract per call with a "
                   "hard loss cap. Not proven yet: keep counting.", L["look_n"])
    if pace is not None and pace < L["look_n"]:
        return out("shelved", "Shelved", f"Too few calls to judge: the recent pace is about {pace:.0f} in 8 weeks and the first look "
                   f"needs {L['look_n']}. It keeps recording in case that changes.")
    if not n:
        return out("collecting", "Collecting", "No settled grade-A calls yet.")
    return out("collecting", "Collecting", f"{L['look_n'] - n} more rounds to the one look. Too early to judge, so watch only.")


def build(strategy: str, coins: list[str], own_coin: str, own_db: sqlite3.Connection | None = None,
          own_sig: str | None = None) -> dict:
    """The whole proof record: combined (only coins whose backtest passed), plus each coin."""
    per, counted = [], []
    for c in coins:
        sig = own_sig if c == own_coin and own_sig else current_sig(c, strategy)
        cc = coin_calls(c, strategy, sig, own_db if c == own_coin else None)
        bt = backtest_ok(c)
        counts = counts_toward(c, bt)
        st = stats([r["pnl"] for r in cc["rows"]])
        per.append({"coin": c, "name": config.COINS.get(c, {}).get("name", c.upper()), "counts": counts,
                    "backtest": bt, "running": cc["found"], "older_rules": cc["older_rules"], **st})
        if counts:
            counted += cc["rows"]
    counted.sort(key=lambda r: r["opened_ts"])
    rs = rounds(counted)
    st = stats([r["pnl"] for r in rs])
    mk = stats([r["mark"] for r in rs if r["mark"] is not None])
    cum, run, sq, bank = [], 0.0, 0.0, 1.0
    for i, r in enumerate(rs, 1):
        run += r["pnl"]; sq += r["pnl"] ** 2; bank *= 1 + LINES["bet"] * r["pnl"]
        avg = run / i
        half = 1.96 * math.sqrt(max(0.0, (sq - i * avg * avg) / (i - 1)) / i) if i > 1 else None
        cum.append({"t": r["t"], "n": i, "total": round(run, 4), "avg": round(avg, 5), "coin": ",".join(r["coins"]),
                    "bank": round(bank, 4),
                    "lo": round(avg - half, 5) if half is not None else None,
                    "hi": round(avg + half, 5) if half is not None else None})
    speed = pace([p["coin"] for p in per if p["counts"]], rs, time.time())
    fills = [r for r in counted if r.get("ask_size") is not None]
    thin = [r for r in fills if r["ask_size"] < 10]
    return {"strategy": strategy, "lines": LINES, **st, "calls": len(counted), "verdict": verdict(rs, speed),
            "mark": {k: mk[k] for k in ("n", "avg", "lo", "hi")}, "pace": speed, "bank": round(bank, 4), "coins": per, "series": cum,
            "fills": {"known": len(fills), "thin": len(thin),
                      "avg_size": (sum(r["ask_size"] for r in fills) / len(fills)) if fills else None},
            "recent": [{k: r.get(k) for k in ("coin", "opened_ts", "side", "price", "secs_left", "edge",
                                              "ask_size", "result", "pnl")} | {"mark": markout(r)} for r in counted[-15:][::-1]]}


def to_csv(strategy: str, coins: list[str], own_coin: str, own_db=None, own_sig=None) -> str:
    """Every counted call, one row each — the record you can share."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["coin", "ticker", "called_at_utc", "secs_left", "side", "price", "fee", "edge",
                "contracts_at_ask", "kalshi_mid_60s_later", "result", "pnl_per_contract", "rules_sig"])
    import datetime as dt
    for c in coins:
        if not counts_toward(c):
            continue
        sig = own_sig if c == own_coin and own_sig else current_sig(c, strategy)
        for r in coin_calls(c, strategy, sig, own_db if c == own_coin else None)["rows"]:
            w.writerow([c, r.get("ticker"), dt.datetime.fromtimestamp(r["opened_ts"], dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
                        round(r["secs_left"] or 0), r["side"], round(r["price"], 2), r["fee"], round(r["edge"], 4),
                        r.get("ask_size"), "" if r.get("mid60") is None else round(r["mid60"], 4), r["result"], round(r["pnl"], 4), r.get("rules_sig") or ""])
    return out.getvalue()


def main() -> None:
    """python -m s33k3r.proof  — print where the live grade-A proof stands (reads the saved calls)."""
    try:
        coins = (config.ROOT / "data" / ".watch_coins").read_text().strip().split(",")
    except OSError:
        coins = config.WATCH_COINS
    coins = [c for c in coins if c in config.COINS] or ["btc"]
    d = build("early_blend", coins, own_coin="")
    c = lambda x: "–" if x is None else f"{x * 100:+.1f}¢"
    print(f"\nEarly blend · grade A · live proof  (watching {', '.join(coins)})")
    print(f"  {d['verdict']['label'].upper()}: {d['verdict']['text']}")
    m = d["mark"]
    print(f"  {d['n']} rounds · {d['wins']} won · average {c(d['avg'])} per contract · 95% range {c(d['lo'])} to {c(d['hi'])}")
    print(f"  60 seconds later: {c(m['avg'])} after costs · 95% range {c(m['lo'])} to {c(m['hi'])} ({m['n']} rounds)")
    print(f"  pretend $1 is now ${d['bank']:.2f} (proven at ${LINES['goal']:.0f}) · first look at {LINES['look_n']} rounds\n")
    for x in d["coins"]:
        tag = "counts" if x["counts"] else f"shown only ({x['backtest']['why']})"
        print(f"  {x['name']:<9} {x['n']:>4} calls  {c(x['avg']):>8}   {tag}"
              + (f"  · {x['older_rules']} older-rules calls not counted" if x["older_rules"] else ""))
    print()


if __name__ == "__main__":
    main()
