"""The S33K3R v2 dashboard API, offline (sim candles, temp journal folder)."""
import pytest
from fastapi.testclient import TestClient

from s33k3r.spot import journal, web
from s33k3r.spot.__main__ import main


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path))
    return TestClient(web.create_app(sim=True))


def test_page_and_config(client):
    r = client.get("/")
    assert r.status_code == 200 and "S33K3R v2" in r.text
    assert client.get("/api/config").json() == {"sim": True}


def test_sim_check_returns_verdict_chart_and_account(client):
    d = client.get("/api/check?sim=true").json()
    v = d["verdict"]
    assert v["call"] in ("ENTER LONG", "ENTER SHORT", "NO TRADE")
    assert len(v["pillars"]) == 4 and 0 <= v["score"] <= 4
    assert d["sim"] is True and d["candles"] and d["levels"]
    assert {"time", "open", "high", "low", "close"} <= set(d["candles"][0])
    a = d["account"]
    assert a["equity"] == 1000 and a["risk_usd"] == 10 and a["daily_loss_usd"] == 20 and a["max_streak"] == 2
    if v["call"] == "NO TRADE":
        assert v["missing"]


def test_journal_logging_and_lock(client):
    for _ in range(2):
        r = client.post("/api/journal", json={"direction": "long", "score": 4, "rule_followed": True,
                                              "r_multiple": -1, "emotion": 2, "lesson": "waited for the close"})
        assert r.status_code == 200
    a = r.json()["account"]
    assert a["locked"] and a["streak"] == 2 and a["day_pnl"] == -20
    assert len(client.get("/api/account").json()["journal"]) == 2
    d = client.get("/api/check?sim=true").json()
    assert d["verdict"]["call"] == "SESSION LOCKED" and d["candles"] == []


def test_journal_rejects_bad_input(client):
    ok = {"direction": "long", "score": 4, "rule_followed": True, "r_multiple": 1, "emotion": 2, "lesson": "x"}
    for bad in ({"direction": "up"}, {"score": 9}, {"emotion": 0}, {"lesson": " "}, {"r_multiple": None}):
        assert client.post("/api/journal", json={**ok, **bad}).status_code == 400
    assert journal.rows() == []


def test_live_failure_is_a_clear_503(client, monkeypatch):
    async def boom():
        raise RuntimeError("503 from Coinbase")
    monkeypatch.setattr(web.data, "fetch_all", boom)
    monkeypatch.setitem(web._cache, "d", None)
    r = client.get("/api/check?sim=false")
    assert r.status_code == 503 and "Sim" in r.json()["detail"]


def test_cli_serve_is_wired(monkeypatch):
    got = {}
    monkeypatch.setattr(web, "serve", lambda host, port, sim: got.update(host=host, port=port, sim=sim))
    assert main(["serve", "--port", "8123", "--sim"]) == 0
    assert got == {"host": "127.0.0.1", "port": 8123, "sim": True}


# ------------------------------------------------------------ live data: retries and fallback
import asyncio  # noqa: E402
import time  # noqa: E402

import httpx  # noqa: E402

from s33k3r.spot import data  # noqa: E402


def _kraken_rows(minutes, n=720):
    t0 = int(time.time()) // (minutes * 60) * (minutes * 60) - (n - 1) * minutes * 60
    return [[t0 + i * minutes * 60, "60000", "60100", "59900", "60050", "60010", "1.5", 10] for i in range(n)]


def _transport(coinbase_status=503, kraken_ok=True, calls=None):
    def handler(req: httpx.Request):
        host = req.url.host
        if calls is not None:
            calls.append(host)
        if "coinbase" in host and "candles" in req.url.path:
            return httpx.Response(coinbase_status, json={"message": "unavailable"})
        if "kraken" in host and "OHLC" in req.url.path:
            if not kraken_ok:
                return httpx.Response(502)
            m = int(req.url.params["interval"])
            return httpx.Response(200, json={"error": [], "result": {"XXBTZUSD": _kraken_rows(m), "last": 0}})
        if "bitstamp" in host and "ohlc" in req.url.path:
            return httpx.Response(503)
        return httpx.Response(404)   # spot quotes: missing exchanges are skipped
    return httpx.MockTransport(handler)


async def _fetch(transport):
    async with httpx.AsyncClient(transport=transport) as http:
        return await data.fetch_all(http)


def test_coinbase_503_retries_then_falls_back_to_kraken(monkeypatch):
    monkeypatch.setattr(data, "BACKOFF", 0)
    calls = []
    d = asyncio.run(_fetch(_transport(calls=calls)))
    assert d["source"] == "Kraken"
    assert calls.count("api.exchange.coinbase.com") >= data.RETRIES   # retried before giving up
    assert len(d["m5"]) == 720 and len(d["h4"]) == 720 and d["m5"][0]["c"] == 60050.0


def test_every_source_failing_names_each_one(monkeypatch):
    monkeypatch.setattr(data, "BACKOFF", 0)
    with pytest.raises(data.CandleError) as e:
        asyncio.run(_fetch(_transport(kraken_ok=False)))
    assert "Coinbase: HTTP 503" in str(e.value) and "Kraken" in str(e.value) and "Bitstamp" in str(e.value)


def test_transient_503_recovers_on_retry(monkeypatch):
    monkeypatch.setattr(data, "BACKOFF", 0)
    n = {"x": 0}

    def handler(req):
        n["x"] += 1
        return httpx.Response(503) if n["x"] == 1 else httpx.Response(200, json=[[1, 1, 2, 1, 2, 3]])

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await data._get(http, "https://api.exchange.coinbase.com/x", {})
    assert asyncio.run(go()).status_code == 200 and n["x"] == 2


def test_live_check_reports_source_and_caches(client, monkeypatch):
    sim = data.simulated()
    n = {"x": 0}

    async def fake():
        n["x"] += 1
        return {**sim, "source": "Kraken"}
    monkeypatch.setattr(web.data, "fetch_all", fake)
    monkeypatch.setitem(web._cache, "d", None)
    a = client.get("/api/check?sim=false").json()
    b = client.get("/api/check?sim=false").json()
    assert a["source"] == "Kraken" and not a["cached"] and b["cached"] and n["x"] == 1


def test_level_roles_mark_broken_levels():
    assert web._role("1H swing low", 101, 100) == "broken, now resistance"
    assert web._role("1H swing high", 99, 100) == "broken, now support"
    assert web._role("1H swing low", 99, 100) == "" and web._role("VWAP", 101, 100) == ""
