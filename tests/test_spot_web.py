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
    r = client.get("/api/check?sim=false")
    assert r.status_code == 503 and "Sim" in r.json()["detail"]


def test_cli_serve_is_wired(monkeypatch):
    got = {}
    monkeypatch.setattr(web, "serve", lambda host, port, sim: got.update(host=host, port=port, sim=sim))
    assert main(["serve", "--port", "8123", "--sim"]) == 0
    assert got == {"host": "127.0.0.1", "port": 8123, "sim": True}
