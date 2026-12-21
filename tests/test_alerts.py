import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from s33k3r.kalshi15 import alerts
from s33k3r.kalshi15.__main__ import main
from s33k3r.kalshi15.verdict import KVerdict
from s33k3r.spot import web
from s33k3r.spot.pillars import Pillar


@pytest.fixture(autouse=True)
def tmpdir_journal(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path))
    monkeypatch.delenv("S33K3R_NTFY_TOPIC", raising=False)
    return tmp_path


def verdict(call="BUY YES", ticker="KXBTC15M-A", passed=4):
    ps = [Pillar(str(i), i < passed, "r") for i in range(4)]
    plan = {"ticker": ticker, "side": "yes" if "YES" in call else "no", "price": 0.6, "contracts": 16, "cost": 9.77,
            "prob_win": 0.71, "edge": 0.09, "close_ts": 1_800_000_000, "secs_left": 300}
    return KVerdict(call, ps, plan)


def client(sent):
    def handler(req: httpx.Request):
        sent.append((str(req.url), req.headers.get("Title"), req.content.decode()))
        return httpx.Response(200, json={})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_setup_makes_a_private_topic():
    s = alerts.setup()
    assert s["on"] and s["topic"].startswith("s33k3r-") and len(s["topic"]) == 19
    with pytest.raises(ValueError):
        alerts.setup("bad topic!")
    alerts.turn_off()
    assert not alerts.settings()["on"] and alerts.settings()["topic"] == s["topic"]


def test_alerts_only_on_live_4_of_4_once_per_window():
    sent = []
    go = lambda v, sim=False: asyncio.run(alerts.notify_buy(v, sim=sim, http=client(sent)))  # noqa: E731
    assert not go(verdict())                               # not set up
    alerts.setup("s33k3r-test")
    assert not go(verdict("NO TRADE", passed=3))
    assert not go(verdict(), sim=True)
    assert go(verdict())
    assert not go(verdict())                               # same window: once
    assert go(verdict("BUY NO", ticker="KXBTC15M-B"))
    assert len(sent) == 2 and sent[0][0] == "https://ntfy.sh/s33k3r-test"
    assert sent[0][1].startswith("S33K3R 4/4: BUY YES") and "unproven" in sent[0][1] and "PAPER" in sent[0][2] and "16 x YES @ 60c" in sent[0][2]


def test_cli_and_dashboard(capsys):
    assert main(["alerts"]) == 0 and "not set up" in capsys.readouterr().out
    assert main(["alerts", "--test"]) == 2
    assert main(["alerts", "--setup"]) == 0 and "ntfy" in capsys.readouterr().out
    c = TestClient(web.create_app(sim=True))
    assert c.get("/api/kalshi/alerts").json()["on"]
    assert main(["alerts", "--off"]) == 0
    assert not c.get("/api/kalshi/alerts").json()["on"]
