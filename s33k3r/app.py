"""FastAPI app: serves the dashboard and the JSON the dashboard polls."""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import bars, config, practice
from . import rules as rules_mod
from . import strategies as strat_mod
from .engine import Engine

STATIC = Path(__file__).parent / "static"
engine = Engine()


def _stamp(folder: Path, pattern: str) -> str:
    """A short code that changes whenever one of these files does."""
    return hashlib.sha1("".join(f"{p.name}{p.stat().st_mtime_ns}{p.stat().st_size}" for p in sorted(folder.glob(pattern))).encode()).hexdigest()[:10]


RUNNING = _stamp(STATIC.parent, "*.py")          # the code this bot started with


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await engine.start()
    yield
    await engine.stop()


app = FastAPI(title="s33k3r", lifespan=lifespan)


@app.middleware("http")
async def always_fresh(request, call_next):
    """After an update the browser must not mix old and new files: it checks each one, and unchanged ones cost nothing."""
    r = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        r.headers["Cache-Control"] = "no-cache"
    return r


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    """The page, with a version on each script and style so a browser can never pair a new page with an old script."""
    v = _stamp(STATIC, "*.*")
    page = re.sub(r'((?:src|href)="/static/(?:app|desk)\.(?:js|css))"', rf'\1?v={v}"', (STATIC / "app.html").read_text())
    return HTMLResponse(page)


@app.get("/classic")
def classic():
    return FileResponse(STATIC / "index.html")


@app.get("/api/portfolio/settlements")
async def settlements(start: float, end: float):
    return await engine.settlements(start, end)


# Everything that reads the bot's database is "async def" on purpose: those run on the bot's own thread. Plain "def" pages
# run on others, and two threads sharing one SQLite connection gave broken answers (seen Dec 29, 2026).
@app.get("/api/state")
async def state():
    # an update that was downloaded but not restarted leaves new buttons talking to an old bot: the page says so
    return {**engine.state(), "old_code": _stamp(STATIC.parent, "*.py") != RUNNING}


@app.get("/api/chart")
async def chart(tf: int = 60, view: str | None = None):
    return engine.chart_view(view) if view else engine.chart(tf)


@app.get("/api/candles")
async def candles(coin: str = "", tf: int = 60, since: float = 0):
    coin = (coin or config.COIN).lower()
    if coin not in config.COINS or tf not in bars.TFS:
        raise HTTPException(400, "unknown coin or candle size")
    try:
        return await engine.candles_view(coin, tf, since)
    except Exception:  # noqa: BLE001
        raise HTTPException(502, "The exchange didn't answer. Trying again.") from None


@app.get("/api/markets")
async def markets():
    return await engine.markets_view()


@app.get("/api/practice")
async def practice_get():
    return engine.practice_state()


@app.get("/api/practice/quote")
def practice_quote(side: str, dollars: float):
    if side not in ("YES", "NO") or not 0 < dollars < 1e6:
        raise HTTPException(400, "Pick a side and an amount.")
    return practice.quote(engine.fresh_book(), side, dollars, config.FEE_RATE)


@app.post("/api/practice/{action}")
async def practice_do(action: str, body: dict = Body(default={})):
    """Pretend money only. Nothing here can reach your Kalshi account."""
    try:
        if action == "buy":
            done = engine.practice.buy(engine.market, engine.fresh_book(), body.get("side"), body.get("dollars"), config.COIN)
        elif action == "sell":
            done = engine.practice.sell(int(body.get("id") or 0), engine.market, engine.fresh_book())
        elif action == "reset":
            done = engine.practice.reset()
        else:
            raise HTTPException(404, "unknown action")
    except practice.PracticeError as e:
        raise HTTPException(400, str(e)) from None
    return {**engine.practice_state(), "receipt": done}      # "done" is the list of finished trades


@app.get("/api/rules")
def get_rules():
    return {"rules": engine.rules, "defaults": rules_mod.DEFAULTS}


@app.post("/api/rules")
def post_rules(new: dict = Body(...)):
    return {"rules": engine.set_rules(new)}


@app.get("/api/strategies")
def get_strategies():
    return {"strategies": engine.strategies, "presets": {k: {"name": v["name"], "desc": v["desc"]}
                                                         for k, v in strat_mod.PRESETS.items()},
            "decisions": engine.strat_state}


@app.post("/api/strategies")
def new_strategy(body: dict = Body(...)):
    try:
        items = strat_mod.create(body.get("name", ""), body.get("preset", "math"), body.get("rules"))
    except KeyError as e:
        raise HTTPException(400, f"unknown preset {e}")
    return {"strategies": engine.set_strategies(items)}


@app.post("/api/strategies/{sid}")
def change_strategy(sid: str, body: dict = Body(...)):
    try:
        items = strat_mod.update(sid, body)
    except KeyError:
        raise HTTPException(404, "no such strategy")
    return {"strategies": engine.set_strategies(items)}


@app.delete("/api/strategies/{sid}")
def remove_strategy(sid: str):
    items = strat_mod.delete(sid)
    if not items:
        raise HTTPException(400, "keep at least one strategy")
    return {"strategies": engine.set_strategies(items)}


@app.get("/api/scans")
async def scans(limit: int = 100, strategy: str | None = None):
    import time as _t
    return {"scans": engine.store.scans(min(limit, 1000), strategy),
            "blocks_today": engine.store.block_reasons(_t.time() - 86400, strategy)}


@app.get("/api/calls")
async def calls():
    return engine.calls_state()


@app.get("/api/decisions")
async def decisions(n: int = 24):
    return engine.decisions(max(1, min(n, 200)))


@app.get("/api/proof")
async def proof_data():
    return engine.proof_state()


@app.get("/api/proof.csv")
async def proof_csv():
    return PlainTextResponse(engine.proof_csv(), media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="s33k3r-grade-a-proof.csv"'})


@app.get("/report")
def report_page():
    return FileResponse(STATIC / "report.html")


@app.get("/api/report")
def report_data():
    path = config.DB_PATH.parent / "report.json"
    return json.loads(path.read_text()) if path.exists() else {"missing": True}


@app.get("/api/blend")
def blend_data():
    path = config.DB_PATH.parent / "blend_report.json"
    return json.loads(path.read_text()) if path.exists() else {"missing": True}


@app.get("/api/maker")
def maker_data():
    path = config.DB_PATH.parent / "maker_report.json"
    return json.loads(path.read_text()) if path.exists() else {"missing": True}


@app.get("/api/compare")
def compare_data():
    path = config.ROOT / "data" / "compare.json"
    return json.loads(path.read_text()) if path.exists() else {"missing": True}


@app.get("/api/history")
async def history():
    return engine.history()
