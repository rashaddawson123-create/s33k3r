"""Strategy lab command line (pretend money only).

    python -m s33k3r.lab status                 # accounts, strategies, exams left
    python -m s33k3r.lab update                 # log every finished trading day not logged yet
    python -m s33k3r.lab page out/index.html    # write the results page
    python -m s33k3r.lab race                   # side-by-side test: log finished days, show the standings
    python -m s33k3r.lab enter idea.py --name "..." --plain "..."   # join it, before it starts
    python -m s33k3r.lab screen idea.py         # try an idea on 2018-2021
    python -m s33k3r.lab exam idea.py --name "..." --plain "..." --source "..." --source-data-to 2022-01   # its one try on 2022 onward
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

from . import data, engine, markets, page, race, store


def _now() -> pd.Timestamp:
    return pd.Timestamp.now("UTC").tz_localize(None)


def _load(*ideas: Path) -> dict:
    """Prices, plus the extra feeds and commodity funds that the running strategies and these files need."""
    reg, fns = store.read(), [engine.load_idea(f) for f in ideas]
    d = data.add_feeds(data.load(), store.feeds(reg).union(*(f.needs for f in fns)), _now())
    funds = store.commodity_funds(reg).union(*(f.markets for f in fns))
    return markets.add(d, funds) if funds else d


def _update() -> dict:
    now = _now()
    try:
        d = _load()
        since = min((i["after"] for i in store.read()["ideas"] if i["after"]), default=str(d["BTC"].index[-1].date()))
        data.check(d, now, since, data.second_source(d["BTC"].index[-1]))
    except data.BadData as err:
        store.fault(str(err))
        raise store.LabError(f"{err}. Nothing was traded or logged; the next good run catches up.") from err
    try:
        return store.update(d)
    except store.LabError as err:
        store.fault(str(err))
        raise


def _race() -> dict:
    """Runs on its own, so a problem with one entrant's prices never stops the bot."""
    r, now = race.read(), _now()
    d = data.load()
    data.check(d, now, str(d["BTC"].index[-5].date()), data.second_source(d["BTC"].index[-1]))
    feeds, funds = race.feeds(r)
    d = data.add_feeds(d, feeds, now)
    return race.update(markets.add(d, funds) if funds else d)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="s33k3r.lab")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("status")
    s.add_parser("update")
    s.add_parser("page").add_argument("file", type=Path)
    s.add_parser("screen").add_argument("file", type=Path, nargs="+")
    s.add_parser("race")
    j = s.add_parser("enter")
    j.add_argument("file", type=Path)
    j.add_argument("--name", required=True)
    j.add_argument("--plain", required=True)
    j.add_argument("--compare", action="store_true", help="a line to compare with, not an entrant")
    e = s.add_parser("exam")
    e.add_argument("file", type=Path)
    for x in ("name", "plain", "source", "source-data-to"):
        e.add_argument("--" + x, required=True)
    a = p.parse_args(argv)
    try:
        if a.cmd == "status":
            reg, rows = store.read(), store.ledger()
            last = {r["account"]: r for r in rows}
            print(json.dumps({
                "exams_left": store.exams_left(reg), "ideas_screened": len({x["hash"] for x in reg["screened"]}),
                "fault": reg.get("fault"), "accounts": last, "recent": reg["events"][-10:],
                "ideas": [{k: i[k] for k in ("id", "name", "status", "proven", "after", "settings", "challenger", "reason")}
                          for i in reg["ideas"]]}, indent=1))
        elif a.cmd == "update":
            print(json.dumps(_update(), indent=1))
        elif a.cmd == "race":
            print(json.dumps(_race(), indent=1))
        elif a.cmd == "enter":
            print(json.dumps(race.enter(a.file, a.name, a.plain, _load(a.file), a.compare), indent=1))
        elif a.cmd == "page":
            a.file.parent.mkdir(parents=True, exist_ok=True)
            a.file.write_text(page.build(_load()))
        elif a.cmd == "screen":
            d = _load(*a.file)
            for f in a.file:
                try:
                    print(f.stem, json.dumps(store.screen(f, d), indent=1))
                except engine.IdeaError as err:
                    print(f"{f.stem} rejected: {err}")
        else:
            print(json.dumps(store.exam(a.file, _load(a.file), a.name, a.plain, a.source,
                                        a.source_data_to), indent=1))
    except (store.LabError, engine.IdeaError, data.BadData) as err:
        print(f"Stopped: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
