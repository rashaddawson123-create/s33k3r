"""S33K3R v2 web dashboard: the verdict card, pillars, risk state, chart and journal in one page.

    python -m s33k3r.spot serve --port 8000 [--sim]

Then open http://127.0.0.1:8000. Same rules and files as the CLI: the page only calls `verdict.evaluate`,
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
            "levels": [{"price": p, "name": n, "major": n in P.MAJOR_LEVELS} for p, n in near],
            "checked_at": now}


def create_app(sim: bool = False) -> FastAPI:
    app = FastAPI(title="S33K3R v2")
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "spot.html")

    @app.get("/api/config")
    def config():
        return {"sim": sim}

    @app.get("/api/check")
    async def check(sim: bool = sim, news_clear: bool = False):
        st = journal.state()
        if st["locked"]:
            out = run_check(None, news_clear)
        else:
            try:
                d = data.simulated() if sim else await data.fetch_all()
            except Exception as e:  # network, 4xx/5xx from Coinbase
                raise HTTPException(503, f"Couldn't load live candles ({type(e).__name__}: {e}). "
                                         "Try again, or switch to Sim.")
            if not d["m5"]:
                raise HTTPException(503, "No candles came back from Coinbase. Try again, or switch to Sim.")
            out = run_check(d, news_clear)
        return {**out, "sim": sim, "account": account_json()}

    @app.get("/api/account")
    def account():
        return {"account": account_json(), "journal": journal.rows()[::-1]}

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
        return {"row": row, "account": account_json(), "journal": journal.rows()[::-1]}

    return app


def serve(host: str = "127.0.0.1", port: int = 8000, sim: bool = False) -> None:
    import uvicorn
    print(f"S33K3R v2 dashboard on http://{host}:{port}  ({'SIM' if sim else 'LIVE'} data, paper trading)")
    uvicorn.run(create_app(sim), host=host, port=port, log_level="warning")
