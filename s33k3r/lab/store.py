"""The lab's records: which ideas were tried, and an append-only daily ledger of the pretend accounts.

Everything lives in one folder (S33K3R_LAB_DIR, default data/lab):
    registry.json   every idea screened or examined, with its result
    ideas/<id>.py   the frozen code of every examined idea, checked by fingerprint on each use
    ledger.csv      one row per account per trading day; rows are never rewritten
    holdings.csv    one row per account, day and commodity fund, once a strategy that trades them gets in

An examined idea that gets in keeps its own $1,000 account for good, even while benched, so it can show it has
recovered. "bot" is the account that counts: it splits its money equally between the strategies in it that day.
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import engine, gate

FIELDS = ["bar", "account", "btc", "eth", "price_btc", "price_eth", "balance", "logged_at"]
START = 1000.0
STARTER = "trend"  # runs because Rashad chose it, whatever its exam says


class LabError(RuntimeError):
    pass


def folder() -> Path:
    return Path(os.environ.get("S33K3R_LAB_DIR", "data/lab"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def read() -> dict:
    p = folder() / "registry.json"
    return json.loads(p.read_text()) if p.exists() else {"screened": [], "ideas": [], "events": []}


def write(reg: dict) -> None:
    folder().mkdir(parents=True, exist_ok=True)
    tmp = folder() / "registry.json.tmp"
    tmp.write_text(json.dumps(reg, indent=1))
    os.replace(tmp, folder() / "registry.json")


def frozen(idea: dict):
    p = folder() / "ideas" / f"{idea['id']}.py"
    if engine.file_hash(p) != idea["hash"]:
        raise LabError(f"{idea['id']} was edited after its exam. Restore it, or enter the new version as a new idea.")
    return engine.load_idea(p)


def running(reg: dict) -> list[dict]:
    return [i for i in reg["ideas"] if i["status"] == "running"]


def _note(reg: dict, bar: str, text: str) -> str:
    reg["events"].append({"bar": bar, "at": _now().isoformat(timespec="seconds"), "text": text})
    return text


def feeds(reg: dict) -> set[str]:
    """Extra feeds that the strategies which got in depend on."""
    return {f for i in reg["ideas"] if i["after"] for f in i.get("needs", [])}


def commodity_funds(reg: dict) -> set[str]:
    return {m for i in reg["ideas"] if i["after"] for m in i.get("markets", [])}


def exams_left(reg: dict, now: datetime | None = None) -> int:
    since = (now or _now()) - timedelta(days=365)
    return gate.EXAMS_PER_YEAR - sum(datetime.fromisoformat(i["examined_at"]) > since for i in reg["ideas"])


def screen(path: Path, d: dict) -> dict:
    fn = engine.load_idea(path)
    if len(fn.losing_side) < 40:
        raise LabError(f"{Path(path).stem} doesn't say who is on the losing side and why they'd keep losing. "
                       "Add it to the file as LOSING_SIDE before testing")
    engine.check_no_lookahead(fn, d)
    r = gate.screen(d, engine.weights(fn, d))
    reg = read()
    reg["screened"].append({"id": Path(path).stem, "hash": engine.file_hash(path), "at": _now().isoformat(),
                            "losing_side": fn.losing_side, **r})
    write(reg)
    return r


def exam(path: Path, d: dict, name: str, plain: str, source: str, source_data_to: str) -> dict:
    """source_data_to: the last month (YYYY-MM) of prices the idea's authors had seen."""
    reg, fn, key = read(), engine.load_idea(path), Path(path).stem
    h = engine.file_hash(path)
    if not re.fullmatch(r"[a-z][a-z0-9_]*", key):
        raise LabError("name the file in lower case letters, digits and underscores")
    if any(i["id"] == key or i["hash"] == h for i in reg["ideas"]):
        raise LabError(f"{key} has already had its one exam")
    if not any(s["hash"] == h and s["passed"] for s in reg["screened"]):
        raise LabError(f"{key} hasn't passed the screen with this exact code")
    if exams_left(reg) <= 0:
        raise LabError(f"all {gate.EXAMS_PER_YEAR} exams for the last 365 days are used")
    r = gate.exam(d, engine.weights(fn, d), {i["id"]: _weights(i, d) for i in reg["ideas"] if i["after"]})
    (folder() / "ideas").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, folder() / "ideas" / f"{key}.py")
    on = r["passed"] or key == STARTER
    idea = join({"id": key, "name": name, "plain": plain, "source": source, "hash": h,
                 "source_data_to": source_data_to, "needs": fn.needs, "markets": fn.markets,
                 "examined_at": _now().isoformat(), "exam": r}, str(d["BTC"].index[-1].date()) if on else None)
    _note(reg, r["through"], f"{name} {'joined the bot' if on else 'failed its test, so the bot ignores it'}.")
    reg["ideas"].append(idea)
    write(reg)
    return idea


def join(idea: dict, after: str | None, expect: tuple[str, str] | None = None) -> dict:
    """expect: the dates whose results say what is normal for this strategy (its exam, unless given)."""
    idea.update(status="running" if after else "failed", after=after, proven=False, judged=after,
                spells=[[after, None]] if after else [], settings=[[after, 0]] if after else [],
                challenger=None, reason="", expect=list(expect or (gate.EXAM_FROM, idea["exam"]["through"])))
    return idea


HOLDINGS = ["bar", "account", "fund", "share", "price", "logged_at"]   # price: with payouts reinvested


def ledger() -> list[dict]:
    p = folder() / "ledger.csv"
    if not p.exists():
        return []
    with p.open(newline="") as f:
        return list(csv.DictReader(f))


def _weights(idea: dict, d: dict) -> pd.DataFrame:
    """Frozen weights, using each setting only from the bar after it took over."""
    fn, w = frozen(idea), None
    for after, k in idea["settings"]:
        x = engine.weights(fn, d, k)
        w = x if w is None else w.where(w.index <= pd.Timestamp(after), x)
    return w


def _close(d: dict) -> pd.DataFrame:
    return pd.DataFrame({a: d[a]["close"] for a in d})


def _run(d: dict, w: pd.DataFrame) -> np.ndarray:
    """Balance from 1, for these targets on their own days."""
    return engine.simulate(_close(d).loc[w.index].to_numpy(), w.to_numpy(), engine.costs(d), engine.fees(d))


def _own(idea: dict, d: dict) -> tuple[pd.DataFrame, np.ndarray]:
    w = _weights(idea, d)
    w = w.loc[w.index > pd.Timestamp(idea["after"])]
    if not len(w):
        return w, np.array([])
    return w, START * _run(d, w)


def accounts(reg: dict, d: dict) -> dict[str, tuple[pd.DataFrame, np.ndarray]]:
    """{account: (targets, balance)} for every strategy that got in, plus "bot"."""
    ran = [i for i in reg["ideas"] if i["after"]]
    if not ran:
        return {}
    idx = d["BTC"].index
    out, total, count = {}, 0.0, pd.Series(0.0, idx)
    for i in ran:
        w, bal = _own(i, d)
        if len(w):
            out[i["id"]] = (w, bal)
        on = pd.Series(False, idx)
        for after, stopped in i["spells"]:
            on |= (idx > pd.Timestamp(after)) & (idx <= pd.Timestamp(stopped or idx[-1]))
        total = total + _weights(i, d).where(on, 0.0)
        count += on
    bot = total.div(count.clip(lower=1), axis=0).loc[idx > min(pd.Timestamp(i["after"]) for i in ran)]
    if len(bot):
        out["bot"] = (bot, START * _run(d, bot))
    return out


def _self_correct(reg: dict, d: dict) -> list[str]:
    """Bench, bring back, recalibrate and judge, one day at a time for every day not judged yet, so a missed run
    gives the same result as a daily one. Whatever is decided on a day takes effect from the next one."""
    admitted, notes = sum(1 for i in reg["ideas"] if i["after"]), []
    for i in (x for x in reg["ideas"] if x["after"]):
        fn = frozen(i)
        a, b = i["expect"]
        base = engine.weights(fn, d).loc[a:b]
        normal = np.diff(np.log(_run(d, base)))
        limit = gate.drop_limit(i["exam"]["worst_drop"])
        w, bal = _own(i, d)
        for k in range(len(w)):
            bar = str(w.index[k].date())
            if bar <= i["judged"]:
                continue
            i["judged"], eq = bar, bal[:k + 1] / START
            drop = eq[-1] / max(1.0, eq.max()) - 1
            quarterly = k > 0 and k % gate.QUARTER == 0
            low = gate.expected_low(normal, k) if quarterly else 0.0
            if i["status"] == "running":
                why = ""
                if drop < limit:
                    why = f"it fell {-drop:.0%} from its high, past its {-limit:.0%} limit"
                elif quarterly and eq[-1] < low:
                    why = f"${START * eq[-1]:,.0f} is below the ${START * low:,.0f} its test said to expect at worst"
                if why:
                    i["status"], i["proven"], i["reason"] = "benched", False, why
                    i["spells"][-1][1] = bar
                    notes.append(_note(reg, bar, f"Benched {i['name']}: {why}."))
            elif quarterly and eq[-1] >= low and drop >= i["exam"]["worst_drop"]:
                i["status"], i["reason"] = "running", ""
                i["spells"].append([bar, None])
                notes.append(_note(reg, bar, f"Brought back {i['name']}: its results are back in the normal range."))
            if k > 0 and k % gate.HALF == 0 and len(fn.settings) > 1 and _recalibrate(i, fn, d, bar, reg, notes):
                w, bal = _own(i, d)
            if k > 0 and k % gate.YEAR == 0 and i["status"] == "running" and not i["proven"]:
                own = w.iloc[:k + 1]
                steady = _run(d, own * 0 + own.mean())
                g = gate.proven_growth(eq, steady, admitted, k // gate.YEAR)
                if g > 0:
                    i["proven"] = True
                    notes.append(_note(reg, bar, f"{i['name']} is proven on paper: it grew, and beat holding a "
                                                 "steady amount, by more than luck explains."))
    return notes


def _recalibrate(i: dict, fn, d: dict, bar: str, reg: dict, notes: list) -> bool:
    """Settle the running challenge, then pick the next challenger from history up to today."""
    now, swapped = i["settings"][-1][1], False
    run = lambda k, a, b: _run(d, engine.weights(fn, d, k).loc[a:b])  # noqa: E731
    if i["challenger"]:
        new, since = i["challenger"]
        if gate.clearly_better(run(new, since, bar), run(now, since, bar)):
            i["settings"].append([bar, new])
            notes.append(_note(reg, bar, f"Recalibrated {i['name']} from {_say(fn, now)} to {_say(fn, new)}: it was "
                                         "clearly better on six months of prices neither had seen."))
            now, swapped = new, True
        else:
            notes.append(_note(reg, bar, f"Kept {i['name']} on {_say(fn, now)}: {_say(fn, new)} wasn't clearly better "
                                         "on six months of new prices."))
    score = []
    for k in range(len(fn.settings)):
        r = np.diff(np.log(run(k, gate.SCREEN[0], bar)))
        score.append(r.mean() / r.std() if r.std() > 0 else -9.0)
    best = int(np.argmax(score))
    i["challenger"] = [best, bar] if best != now else None
    return swapped


def _say(fn, k: int) -> str:
    return ", ".join(f"{a} {b}" for a, b in fn.settings[k].items())


def _append(name: str, fields: list[str], rows: list[dict]) -> None:
    if not rows:
        return
    folder().mkdir(parents=True, exist_ok=True)
    fresh = not (folder() / name).exists()
    with (folder() / name).open("a", newline="") as f:
        out = csv.DictWriter(f, fields)
        if fresh:
            out.writeheader()
        out.writerows(rows)


def update(d: dict) -> dict:
    """Judge and log every finished day that isn't in the ledger yet. A missed run loses nothing: the rules are
    frozen, so the missing days are filled in from their real closing prices, marked with when they were logged."""
    reg, have = read(), {(r["bar"], r["account"]): r for r in ledger()}
    notes = _self_correct(reg, d)
    now, new = _now().isoformat(timespec="seconds"), []
    acc = accounts(reg, d)
    for name, (w, bal) in acc.items():
        for k, bar in enumerate(w.index):
            key = (str(bar.date()), name)
            if key in have:
                if abs(float(have[key]["balance"]) - bal[k]) > 0.01:
                    raise LabError(f"{key[0]} {name}: the ledger says ${have[key]['balance']}, a replay says "
                                   f"${bal[k]:.2f}. Nothing was written. Find out what changed first.")
                continue
            new.append({"bar": key[0], "account": name, "btc": round(w["BTC"].iloc[k], 4),
                        "eth": round(w["ETH"].iloc[k], 4), "price_btc": d["BTC"]["close"].loc[bar],
                        "price_eth": d["ETH"]["close"].loc[bar], "balance": f"{bal[k]:.4f}", "logged_at": now})
    new.sort(key=lambda r: (r["bar"], r["account"]))
    funds = [{"bar": r["bar"], "account": r["account"], "fund": f, "share": round(acc[r["account"]][0].at[r["bar"], f], 4),
              "price": round(d[f]["close"].at[r["bar"]], 4), "logged_at": now} for r in new for f in d if f not in engine.CORE]
    _append("holdings.csv", HOLDINGS, funds)
    _append("ledger.csv", FIELDS, new)
    reg["fault"] = None
    write(reg)
    return {"added": new, "changed": notes}


def fault(text: str) -> None:
    """Remember why today's run held off. It clears itself on the next good run, which also fills in the gap."""
    reg = read()
    first = (reg.get("fault") or {}).get("since") or _now().isoformat(timespec="seconds")
    reg["fault"] = {"since": first, "text": text}
    _note(reg, str(_now().date()), f"Held off: {text}.")
    write(reg)
