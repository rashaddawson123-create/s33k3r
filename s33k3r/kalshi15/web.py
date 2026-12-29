"""Dashboard routes for the Kalshi 15-minute mode. Mounted by `s33k3r.spot.web.create_app`, so one server
shows both pages: Kalshi at `/` (default) and spot at `/spot`. Paper only: no route can place an order."""
from __future__ import annotations

import asyncio
import time

import httpx
from fastapi import Body, FastAPI, HTTPException

from ..spot import journal
from ..spot.risk import RiskRuleError
from . import alerts, assets, auto, calibration, data, golive, market, news, paper, recording, research, settings
from .verdict import KVerdict, evaluate

CHART_BARS = 90           # 1-minute candles on the chart (this window and the ones before it)
BACKGROUND_SECONDS = 30   # while the server runs: auto-settle a finished live ticket this often, page open or not


def verdict_json(v: KVerdict) -> dict:
    return {"call": v.call, "score": v.score, "price": v.price, "missing": v.missing, "wait_for": v.wait_for,
            "lock_reason": v.lock_reason, "plan": v.plan,
            "pillars": [{"name": p.name, "passed": p.passed, "reason": p.reason, "wait_for": p.wait_for,
                         "skipped": p.reason.startswith("not checked")} for p in v.pillars]}


def _bars(bars: list[dict]) -> list[dict]:
    return [{"time": int(b["t"]), "open": b["o"], "high": b["h"], "low": b["l"], "close": b["c"]} for b in bars]


def register(app: FastAPI, sim_default: bool, account_json, journal_json) -> None:
    async def load(sim: bool, asset: str) -> dict:
        if sim:
            return data.simulated(asset=asset)
        try:
            return await data.fetch_all(asset=asset)
        except Exception as e:  # every exchange failed, or Kalshi didn't answer
            raise HTTPException(503, f"Couldn't load live data ({e}). Try again in a minute, or switch to Sim.")

    async def auto_settle() -> dict | None:
        """Log a finished live ticket as soon as Kalshi posts its result (before the lock is read)."""
        out = await paper.settle_due(market.fetch_result)
        return {"won": out["won"], "pnl": out["pnl"], "r": out["r"], "result": out["row"]["result"],
                "ticker": out["ticket"]["ticker"], "bot": bool(out["ticket"].get("strategy"))} if out else None

    async def background():
        while True:
            await asyncio.sleep(BACKGROUND_SECONDS)
            try:
                await auto_settle()
                await calibration.resolve(market.fetch_result)
            except Exception:  # noqa: BLE001  never let the loop die; the next pass tries again
                pass

    trader = auto.AutoTrader()

    async def auto_loop():
        while True:
            try:
                await trader.step()
            except Exception as e:  # noqa: BLE001  never let the loop die; the next pass tries again
                trader.order, trader.message = None, f"Error, retrying: {e}"
            await asyncio.sleep(auto.LOOP_SECS)

    watchdog, counter = recording.Watchdog(), recording.Counter()

    async def recording_loop():
        while True:
            try:
                await watchdog.step()
            except Exception:  # noqa: BLE001  never let the loop die; the next pass tries again
                pass
            await asyncio.sleep(recording.STEP_SECS)

    def start_background():
        loop = asyncio.get_running_loop()
        app.state.k15_task = loop.create_task(background())
        if not sim_default:                                  # the auto trader only ever works on live data
            app.state.k15_auto_task = loop.create_task(auto_loop())
            app.state.k15_recording_task = loop.create_task(recording_loop())

    app.router.on_startup.append(start_background)

    async def check(sim: bool, asset: str) -> tuple[KVerdict, dict | None]:
        st = journal.state()
        if st["locked"]:
            return evaluate({}, st["risk_cfg"], locked=True, lock_reason=st["lock_reason"]), None
        d = await load(sim, asset)
        v = evaluate(d, st["risk_cfg"], **settings.evaluate_kwargs(),
                     events=news.extra_events())
        if not sim:
            calibration.record(v.plan, v.call, v.score)      # live checks only: for the calibration chart
            await alerts.notify_buy(v)                       # phone alert, only on a live 4/4, once per window
        return v, d

    @app.get("/api/kalshi/check")
    async def kalshi_check(sim: bool = sim_default, asset: str = assets.DEFAULT):
        try:
            a = assets.get(asset)
        except ValueError as e:
            raise HTTPException(400, str(e))
        settled = await auto_settle()
        v, d = await check(sim, a.key)
        sb = v.pillars[1].data if len(v.pillars) > 1 else {}
        buffer = {"up": sb["strike"] + sb["atr_1m"], "down": sb["strike"] - sb["atr_1m"]} if sb.get("atr_1m") else None
        return {"buffer": buffer, "verdict": verdict_json(v), "candles": _bars(d["m1"][-CHART_BARS:]) if d else [],
                "asset": {"key": a.key, "name": a.name, "series": a.series}, "sim": sim,
                "source": "Simulated" if sim else (d or {}).get("source", ""), "checked_at": time.time(),
                "account": account_json(), "ticket": paper.ticket(), "auto_settled": settled,
                "edge_status": research.edge_status(),
                **({"journal": journal_json(), "stats": journal.stats()} if settled else {})}

    @app.post("/api/kalshi/take")
    async def kalshi_take(body: dict = Body(default={})):
        sim, asset = bool(body.get("sim", sim_default)), str(body.get("asset", assets.DEFAULT))
        # always a fresh server-side check: the page can't paper-trade a verdict the engine didn't just give
        v, _ = await check(sim, asset)
        try:
            t = paper.take(v, sim=sim)
        except RiskRuleError as e:
            raise HTTPException(409, str(e))
        return {"ticket": t, "verdict": verdict_json(v), "account": account_json()}

    def auto_json() -> dict:
        s = auto.load()
        return {"on": s["on"], "missed": s["missed"], "available": not sim_default, "message": trader.message,
                "source": trader.source, "last_ok": trader.last_ok, "ticket": paper.ticket(),
                "results": auto.results(), "golive": golive.status()}

    @app.get("/api/kalshi/auto")
    def kalshi_auto():
        return auto_json()

    @app.post("/api/kalshi/auto")
    async def kalshi_auto_switch(body: dict = Body(...)):
        on = body.get("on") is True
        if on and sim_default:
            raise HTTPException(409, "the auto trader needs live data: start the dashboard without --sim")
        auto.save({"on": on})
        await trader.step()
        return auto_json()

    @app.get("/api/kalshi/recording")
    def kalshi_recording():
        return recording.status(counter)

    @app.get("/api/kalshi/track")
    def kalshi_track():
        from . import track
        return {**track.compare(), "settings": settings.load()}

    @app.get("/api/kalshi/alerts")
    def kalshi_alerts():
        s = alerts.settings()
        return {"on": s["on"], "buys": s["buys"], "topic": s["topic"], "server": s["server"]}

    @app.post("/api/kalshi/alerts/test")
    async def kalshi_alerts_test():
        if not alerts.settings()["topic"]:
            raise HTTPException(409, "alerts aren't set up: run python -m s33k3r.kalshi15 alerts --setup")
        try:
            ok = await alerts.send("S33K3R test", "Test alert from your S33K3R dashboard. Paper only.", priority="default",
                                   tags="white_check_mark")
        except httpx.HTTPError as e:
            raise HTTPException(503, f"ntfy didn't answer ({e})")
        if not ok:
            raise HTTPException(503, "ntfy refused the message")
        return {"sent": True}

    @app.get("/api/kalshi/backtest")
    def kalshi_backtest():
        from . import backtest
        from . import accuracy
        return {"report": backtest.saved(), "research": research.saved(), "accuracy": accuracy.saved()}

    @app.get("/api/kalshi/calibration")
    def kalshi_calibration():
        return calibration.summary()

    @app.get("/api/kalshi/ticket")
    async def kalshi_ticket():
        settled = await auto_settle()
        return {"ticket": paper.ticket(), "account": account_json(), "auto_settled": settled}

    @app.post("/api/kalshi/settle")
    async def kalshi_settle(body: dict = Body(...)):
        t = paper.ticket()
        if not t:
            raise HTTPException(409, "no open paper ticket")
        res = body.get("result")
        if not res:
            if t.get("sim"):
                raise HTTPException(400, "simulated ticket: pick how it settled (YES or NO)")
            if time.time() < t["close_ts"]:
                raise HTTPException(409, "the window is still open")
            try:
                async with httpx.AsyncClient(timeout=12) as http:
                    res = market.result(await market.market(http, t["ticker"]))
            except httpx.HTTPError as e:
                raise HTTPException(503, f"Kalshi didn't answer ({e}). Try again, or pick the result yourself.")
            if not res:
                raise HTTPException(409, "Kalshi hasn't posted the result yet (usually a minute or two after the "
                                         "close). Try again, or pick the result yourself.")
        try:
            out = paper.settle(str(res), bool(body.get("rule_followed", True)), int(body.get("emotion", 0)),
                               str(body.get("lesson", "")))
        except RiskRuleError as e:
            raise HTTPException(409, str(e))
        except (TypeError, ValueError) as e:
            raise HTTPException(400, str(e) or "fill in every field")
        return {**out, "result": res, "account": account_json(), "journal": journal_json(), "stats": journal.stats()}

    @app.post("/api/kalshi/cancel")
    def kalshi_cancel():
        try:
            t = paper.cancel()
        except RiskRuleError as e:
            raise HTTPException(409, str(e))
        return {"cancelled": t, "account": account_json()}
