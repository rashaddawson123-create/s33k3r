from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from s33k3r.kalshi15 import track
from s33k3r.kalshi15.__main__ import main
from s33k3r.spot import journal, web

DAY = datetime(2026, 12, 19, 10, 0)
BT = {"walk_forward": {"live_test": {"trades": 50, "win_rate": 0.82, "pnl_per_trade": 0.9}}, "strategies": []}


@pytest.fixture(autouse=True)
def tmpdir_journal(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path))
    return tmp_path


def tickets(wins, losses):
    for i in range(wins + losses):
        won = i < wins
        journal.log("yes", 4, True, 0.5 if won else -1, 2, "x", now=DAY, pnl_usd=5 if won else -10,
                    source="kalshi", ticker=f"T{i}", prob_win=0.8, result="yes" if won else "no")


def test_no_backtest_and_too_few_tickets():
    assert "No backtest" in track.compare(report={})["status"]
    tickets(3, 1)
    t = track.compare(report=BT)
    assert t["paper"]["trades"] == 4 and "from 20" in t["status"] and t["z"] is None
    assert t["gate"] == {"profitable_rule_followed": 3, "goal": 100, "reached": False, "live_orders": False}


def test_flags_a_win_rate_well_below_the_backtest():
    tickets(12, 13)
    t = track.compare(report=BT)
    assert t["z"] < -2 and "well below" in t["status"]


def test_in_line_and_manual_rows_ignored():
    journal.log("long", 4, True, -1, 2, "spot", now=DAY)
    tickets(17, 3)
    t = track.compare(report=BT)
    assert t["paper"]["trades"] == 20 and "in line" in t["status"]


def test_endpoint_and_cli(capsys):
    c = TestClient(web.create_app(sim=True))
    d = c.get("/api/kalshi/track").json()
    assert d["gate"]["live_orders"] is False and d["settings"]["min_edge"] == 0.03
    assert main(["track"]) == 0 and "Live orders: OFF" in capsys.readouterr().out
