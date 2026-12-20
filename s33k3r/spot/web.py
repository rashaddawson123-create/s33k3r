"""S33K3R v2 web dashboard: the verdict card, pillars, risk state, chart and journal.

    python -m s33k3r.spot serve --port 8000 [--sim]      (or python -m s33k3r.kalshi15 serve)

Then open http://127.0.0.1:8000: the Kalshi 15-minute page is the default, spot BTC/USD is at /spot.
Both share one paper account, journal and session lock. Kalshi routes live in `s33k3r.kalshi15.web`.
Same rules and files as the CLI: the page only calls `verdict.evaluate`,
`journal.state` and `journal.log`, so the dashboard and `check` / `result` / `status` always agree.
`--sim` starts the page on simulated candles (offline demo); the page can switch Live/Sim per check.
"""
from __future__ import annotations

import time
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import data, journal
from . import pillars as P
from .risk import RiskRuleError
from .verdict import Verdict, evaluate

STATIC = Path(__file__).resolve().parent.parent / "static"
CHART_BARS = 192          # 15m candles shown on the chart (2 days)


def _bars(bars: list[dict]) -> list[dict]:
    return [{"time": int(b["t"]), "open": b["o"], "high": b["h"], "low": b["l"], "close": b["c"]} for b in bars]


def account_json() -> dict:
    """Paper account, today's risk use and the lock, as plain JSON."""
    st = journal.state()
    cfg, day_cfg = st["risk_cfg"], st["cfg"]
    return {"equity": st["equity"], "risk_pct": cfg.risk_pct, "risk_usd": cfg.risk_usd,
            "day_pnl": st["day_pnl"], "daily_loss_pct": day_cfg.daily_loss_pct,
            "daily_loss_usd": day_cfg.daily_loss_usd, "trades_today": st["trades_today"],
            "streak": st["streak"], "max_streak": day_cfg.max_consec_losses,
            "locked": st["locked"], "lock_reason": st["lock_reason"]}


def journal_json() -> list[dict]:
    """Journal rows newest first, each with its position in the file (for delete / add notes)."""
    return [{**r, "index": i} for i, r in enumerate(journal.rows())][::-1]


def verdict_json(v: Verdict) -> dict:
    return {"call": v.call, "score": v.score, "price": v.price, "missing": v.missing, "wait_for": v.wait_for,
            "lock_reason": v.lock_reason, "plan": v.plan, "size": v.size,
            "pillars": [{"name": p.name, "passed": p.passed, "reason": p.reason, "wait_for": p.wait_for,
                         "skipped": p.reason.startswith("not checked")} for p in v.pillars]}


def run_check(d: dict | None, news_clear: bool, now: float | None = None) -> dict:
    """One verdict plus what the chart needs. `d` is the candle set (None when the session is locked)."""
    now = now or time.time()
    st = journal.state()
    if st["locked"] or d is None:
        v = evaluate({}, st["risk_cfg"], locked=True, lock_reason=st["lock_reason"])
        return {"verdict": verdict_json(v), "candles": [], "levels": [], "checked_at": now}
    v = evaluate(d, st["risk_cfg"], news_clear=news_clear, now=now)
    m15 = P.closed(d["m15"], 900, now)
    lvls = P.levels(m15, P.closed(d["h1"], 3600, now), P.closed(d["h4"], 14400, now), now)
    # nearest levels only, so the chart stays readable
    near = sorted(lvls, key=lambda x: abs(x[0] - (v.price or 0)))[:8] if v.price else []
    return {"verdict": verdict_json(v), "candles": _bars(d["m15"][-CHART_BARS:]),
            "levels": [{"price": p, "name": n, "major": n in P.MAJOR_LEVELS, "side": "above" if p > v.price else "below",
                        "role": _role(n, p, v.price)} for p, n in near],
            "checked_at": now}


CACHE_SECONDS = 60        # reuse a live candle set this long, so repeated Run checks don't hammer the exchanges
_cache: dict = {"t": 0.0, "d": None}


async def _live() -> dict:
    now = time.time()
    if _cache["d"] is not None and now - _cache["t"] < CACHE_SECONDS:
        return {**_cache["d"], "cached": True}
    d = await data.fetch_all()
    _cache.update(t=now, d=d)
    return d


def _role(name: str, price: float, spot: float) -> str:
    """A swing low above price has been broken and now acts as resistance (and a high below price as support)."""
    if "low" in name and price > spot:
        return "broken, now resistance"
    if "high" in name and price < spot:
        return "broken, now support"
    return ""


def create_app(sim: bool = False) -> FastAPI:
    app = FastAPI(title="S33K3R v2")
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "kalshi.html")

    @app.get("/spot")
    def spot_page():
        return FileResponse(STATIC / "spot.html")

    @app.get("/api/config")
    def config():
        return {"sim": sim}

    from ..kalshi15.web import register
    register(app, sim, account_json, journal_json)

    @app.get("/api/check")
    async def check(sim: bool = sim, news_clear: bool = False):
        st = journal.state()
        if st["locked"]:
            out = run_check(None, news_clear)
        else:
            try:
                d = data.simulated() if sim else await _live()
            except Exception as e:  # every exchange failed after retries
                raise HTTPException(503, f"Couldn't load live candles from any exchange ({e}). "
                                         "Try again in a minute, or switch to Sim.")
            out = run_check(d, news_clear)
        return {**out, "sim": sim, "source": "Simulated" if sim else d.get("source", "Coinbase"),
                "cached": bool(not sim and d.get("cached")), "account": account_json()}

    @app.get("/api/account")
    def account():
        return {"account": account_json(), "journal": journal_json(), "stats": journal.stats()}

    def _row_call(fn, body: dict):
        try:
            return fn()
        except RiskRuleError as e:
            raise HTTPException(409, str(e))
        except (TypeError, ValueError, KeyError) as e:
            raise HTTPException(400, str(e) or "fill in every field")

    @app.post("/api/journal/delete")
    def delete_row(body: dict = Body(...)):
        row = _row_call(lambda: journal.delete(int(body["index"]), str(body["date_time"]),
                                               str(body.get("reason", ""))), body)
        return {"deleted": row, "account": account_json(), "journal": journal_json(), "stats": journal.stats()}

    @app.post("/api/journal/notes")
    def add_notes(body: dict = Body(...)):
        rf = body.get("rule_followed")
        row = _row_call(lambda: journal.annotate(int(body["index"]), str(body["date_time"]), int(body["emotion"]),
                                                 str(body.get("lesson", "")), None if rf is None else bool(rf)), body)
        return {"row": row, "account": account_json(), "journal": journal_json(), "stats": journal.stats()}

    @app.post("/api/journal")
    def log_result(body: dict = Body(...)):
        if not str(body.get("lesson", "")).strip():
            raise HTTPException(400, "write a one-sentence lesson")
        try:
            row = journal.log(str(body.get("direction", "")), int(body.get("score", -1)),
                              bool(body.get("rule_followed", True)), float(body.get("r_multiple")),
                              int(body.get("emotion", 0)), str(body.get("lesson", "")))
        except (TypeError, ValueError, RiskRuleError) as e:
            raise HTTPException(400, str(e) or "fill in every field")
        return {"row": row, "account": account_json(), "journal": journal_json(), "stats": journal.stats()}

    return app


def serve(host: str = "127.0.0.1", port: int = 8000, sim: bool = False) -> None:
    import uvicorn
    print(f"S33K3R v2 dashboard on http://{host}:{port}  ({'SIM' if sim else 'LIVE'} data, paper trading)")
    uvicorn.run(create_app(sim), host=host, port=port, log_level="warning")
