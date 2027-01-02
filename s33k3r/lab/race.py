"""Side-by-side test: several strategies on the same live prices from the same day, each with its own pretend $1,000.

Separate from the bot. Nothing here joins the bot, changes its account or counts as passing the exam. The rules below
were set on 2027-01-02, before any entrant had a live result. Don't change them, or the entrants, once it has started.

- Entrants are named before the start, whatever their past-price results, and run on frozen code with fixed settings.
- Costs are the lab's own. Holding Bitcoin runs beside them, for comparison only.
- Checks come every 126 trading days (about six months). In between, the scoreboard is only a scoreboard.
- Pass: it grew, it beat always holding its own average amount, both by more than luck explains, and it never fell more
  than 35% from its high. The 2.5% error allowance is shared between all entrants and all checks.
- Out: it fell more than 35% from its high. It keeps running, so the record is complete.
"""
from __future__ import annotations

import csv
import json
import os
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

from . import engine, gate, store

START_DAY = "2027-01-11"
MAX_ENTRANTS = 5
CHECK_EVERY = 126
HOLD = "hold_btc"
FIELDS = ["bar", "entrant", "balance", "shares", "logged_at"]


def _dir() -> Path:
    return store.folder() / "race"


def read() -> dict:
    p = _dir() / "race.json"
    return json.loads(p.read_text()) if p.exists() else {"start": START_DAY, "entrants": [], "events": []}


def write(r: dict) -> None:
    _dir().mkdir(parents=True, exist_ok=True)
    tmp = _dir() / "race.json.tmp"
    tmp.write_text(json.dumps(r, indent=1))
    os.replace(tmp, _dir() / "race.json")


def rows() -> list[dict]:
    p = _dir() / "ledger.csv"
    if not p.exists():
        return []
    with p.open(newline="") as f:
        return list(csv.DictReader(f))


def _past(h: str) -> dict | None:
    """What the lab found on past prices: the exam if it had one, otherwise the first look."""
    reg = store.read()
    for i in reg["ideas"]:
        if i["hash"] == h:
            return {"test": "exam", **{k: i["exam"][k] for k in ("yearly", "worst_drop", "luck", "passed")}}
    for s in reversed(reg["screened"]):
        if s["hash"] == h:
            return {"test": "first look", **{k: s[k] for k in ("yearly", "worst_drop", "luck", "passed")}}
    return None


def judged(r: dict) -> list[dict]:
    return [e for e in r["entrants"] if e["status"] != "comparison"]


def enter(path: Path, name: str, plain: str, d: dict, compare: bool = False) -> dict:
    """compare: a line to compare with, like holding Bitcoin. It's never judged, so it takes no share of the allowance."""
    r, fn, key = read(), engine.load_idea(path), Path(path).stem
    if str(d["BTC"].index[-1].date()) >= r["start"]:
        raise store.LabError("the side-by-side test has started, so nobody can join")
    if any(e["id"] == key for e in r["entrants"]):
        raise store.LabError(f"{key} is already in")
    if not compare and len(judged(r)) >= MAX_ENTRANTS:
        raise store.LabError(f"all {MAX_ENTRANTS} places are taken")
    engine.check_no_lookahead(fn, d)
    _dir().mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, _dir() / f"{key}.py")
    e = {"id": key, "name": name, "plain": plain, "hash": engine.file_hash(path), "needs": fn.needs,
         "markets": fn.markets, "status": "comparison" if compare else "running", "checked": 0}
    r["entrants"].append(e)
    write(r)
    return e


def feeds(r: dict) -> tuple[set, set]:
    return ({x for e in r["entrants"] for x in e["needs"]}, {x for e in r["entrants"] for x in e["markets"]})


def accounts(r: dict, d: dict) -> dict[str, tuple[pd.DataFrame, np.ndarray]]:
    idx = d["BTC"].index
    on = idx >= pd.Timestamp(r["start"])
    if not on.any():
        return {}
    out = {}
    for e in r["entrants"]:
        p = _dir() / f"{e['id']}.py"
        if engine.file_hash(p) != e["hash"]:
            raise store.LabError(f"{e['id']} was edited after it entered")
        w = engine.weights(engine.load_idea(p), d).loc[on]
        out[e["id"]] = (w, store._run(d, w))
    hold = pd.DataFrame({a: float(a == "BTC") for a in d}, idx[on])
    out[HOLD] = (hold, store._run(d, hold))
    return out


def _judge(r: dict, d: dict, acc: dict) -> list[str]:
    notes, n = [], len(judged(r))
    for e in judged(r):
        w, eq = acc[e["id"]]
        for k in range(e["checked"], len(eq)):
            bar = str(w.index[k].date())
            drop = eq[k] / max(1.0, eq[:k + 1].max()) - 1
            text = ""
            if e["status"] != "out" and drop < gate.MAX_DROP:
                e["status"], text = "out", f"{e['name']} is out: it fell {-drop:.0%} from its high."
            elif e["status"] == "running" and k > 0 and k % CHECK_EVERY == 0:
                own = w.iloc[:k + 1]
                lead = gate.proven_growth(eq[:k + 1], store._run(d, own * 0 + own.mean()), n, k // CHECK_EVERY)
                if lead > 0:
                    e["status"], text = "passed", f"{e['name']} passed its check after {k} trading days."
                else:
                    text = f"{e['name']} hasn't passed yet, after {k} trading days."
            if text:
                r["events"].append({"bar": bar, "text": text})
                notes.append(text)
        e["checked"] = len(eq)
    return notes


def _as_first_seen(r: dict, d: dict) -> tuple[dict, list[dict]]:
    """Use each signal as it stood when its day was logged. A source that corrects itself later (a bond payout listed
    late, say) then can't rewrite a decision already made. Returns the prices, and the signal rows to add to the log."""
    p, seen = _dir() / "signals.csv", {}
    if p.exists():
        with p.open(newline="") as f:
            seen = {(x["bar"], x["signal"]): float(x["value"]) for x in csv.DictReader(f)}
    b, new = d["BTC"].copy(), []
    for name in sorted(feeds(r)[0]):
        for bar in b.index[b.index >= pd.Timestamp(r["start"])]:
            key = (str(bar.date()), name)
            if key in seen:
                b.loc[bar, name] = seen[key]
            else:
                new.append({"bar": key[0], "signal": name, "value": repr(float(b.loc[bar, name]))})
    return {**d, "BTC": b}, new


def update(d: dict) -> dict:
    """Log every finished day since the start that isn't logged yet, and run any check that has come due."""
    r, acc, signals = read(), {}, []
    if r["entrants"]:
        d, signals = _as_first_seen(r, d)
        acc = accounts(r, d)
    have = {(x["bar"], x["entrant"]): float(x["balance"]) for x in rows()}
    now, new = store._now().isoformat(timespec="seconds"), []
    for name, (w, eq) in acc.items():
        for k, bar in enumerate(w.index):
            key, bal = (str(bar.date()), name), store.START * eq[k]
            if key in have:
                if abs(have[key] - bal) > 0.01:
                    raise store.LabError(f"side-by-side test, {key[0]} {name}: logged ${have[key]:.2f}, a replay says "
                                         f"${bal:.2f}. Nothing was written")
                continue
            held = {a: round(float(x), 4) for a, x in w.iloc[k].items() if x}
            new.append({"bar": key[0], "entrant": name, "balance": f"{bal:.4f}", "shares": json.dumps(held),
                        "logged_at": now})
    notes = _judge(r, d, acc) if acc else []
    new.sort(key=lambda x: (x["bar"], x["entrant"]))
    store._append("race/signals.csv", ["bar", "signal", "value"], signals)
    store._append("race/ledger.csv", FIELDS, new)
    if acc:
        write(r)
    return {"added": len(new), "notes": notes, "standings": standings()}


def standings() -> list[dict]:
    """Each entrant's live result beside its past one, best live balance first."""
    r, log = read(), rows()
    out = []
    for e in r["entrants"] + ([{"id": HOLD, "name": "Holding Bitcoin", "status": "comparison", "hash": ""}]
                              if r["entrants"] else []):
        bal = np.array([float(x["balance"]) for x in log if x["entrant"] == e["id"]]) / store.START
        out.append({"id": e["id"], "name": e["name"], "status": e["status"], "past": _past(e["hash"]),
                    "days": max(len(bal) - 1, 0), "balance": round(store.START * bal[-1], 2) if len(bal) else store.START,
                    "worst_drop": round(engine.worst_drop(bal), 4) if len(bal) else 0.0})
    return sorted(out, key=lambda x: -x["balance"])
