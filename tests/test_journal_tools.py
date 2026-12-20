"""Journal delete / notes / stats, and old journal files still loading."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from s33k3r.spot import journal, web
from s33k3r.spot.__main__ import main as spot_main
from s33k3r.spot.risk import RiskRuleError

DAY = datetime(2026, 12, 19, 10, 0)


@pytest.fixture(autouse=True)
def tmpdir_journal(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path))
    return tmp_path


def test_old_journal_files_load_and_upgrade(tmp_path):
    (tmp_path / "journal.csv").write_text(
        "date_time,direction,score,rule_followed,r_multiple,pnl_usd,emotion,lesson\n"
        "2026-12-19 09:00,short,4,Y,2.00,20.00,2,random test\n")
    r = journal.rows()[0]
    assert r["source"] == "manual" and r["ticker"] == "" and r["r_multiple"] == "2.00"
    journal.log("long", 4, True, -1, 2, "x", now=DAY)
    header = (tmp_path / "journal.csv").read_text().splitlines()[0]
    assert header.split(",") == journal.FIELDS and len(journal.rows()) == 2


def test_delete_a_typed_in_row_keeps_an_audit_copy(tmp_path):
    journal.log("short", 4, True, 2, 2, "random test", now=DAY)
    journal.log("long", 4, True, 1, 2, "real", now=DAY)
    with pytest.raises(ValueError, match="why"):
        journal.delete(0, "2026-12-19 10:00", "")
    with pytest.raises(ValueError, match="changed"):
        journal.delete(0, "2026-12-18 10:00", "test")
    gone = journal.delete(0, "2026-12-19 10:00", "test entry", now=DAY)
    assert gone["lesson"] == "random test" and [r["lesson"] for r in journal.rows()] == ["real"]
    assert "test entry" in (tmp_path / "journal_deleted.csv").read_text()
    assert journal.state(DAY)["equity"] == 1010


def test_cannot_delete_ticket_rows_or_a_loss_to_escape_the_lock():
    journal.log("yes", 4, True, -1, None, "", now=DAY, pnl_usd=-9.9, source="kalshi-auto", ticker="T", result="no")
    with pytest.raises(RiskRuleError, match="Kalshi"):
        journal.delete(0, "2026-12-19 10:00", "don't like it", now=DAY)
    journal.log("long", 4, True, -1, 2, "loss", now=DAY)
    assert journal.state(DAY)["locked"]
    with pytest.raises(RiskRuleError, match="LOCKED"):
        journal.delete(1, "2026-12-19 10:00", "oops", now=DAY)


def test_notes_only_fill_blank_rows():
    journal.log("yes", 4, True, 0.5, None, "", now=DAY, pnl_usd=5, source="kalshi-auto", ticker="T", result="yes")
    with pytest.raises(ValueError):
        journal.log("long", 4, True, 1, None, "", now=DAY)     # only auto rows may be blank
    assert journal.stats()["notes_to_add"] == 1
    r = journal.annotate(0, "2026-12-19 10:00", 3, "held it", rule_followed=True)
    assert r["emotion"] == "3" and journal.stats()["notes_to_add"] == 0
    with pytest.raises(ValueError, match="already"):
        journal.annotate(0, "2026-12-19 10:00", 2, "again")


def test_stats_win_rate_avg_r_and_progress():
    for r, rule in ((1.0, True), (0.6, False), (-1.0, True), (2.0, True)):
        journal.log("yes" if r < 1.5 else "long", 4, rule, r, 2, "x", now=DAY, pnl_usd=r * 10)
    s = journal.stats()
    assert s["trades"] == 4 and s["wins"] == 3 and s["win_rate"] == 0.75
    assert s["avg_r"] == pytest.approx(0.65) and s["profitable_rule_followed"] == 2 and s["goal"] == 100
    assert s["kalshi"]["trades"] == 3 and s["spot"]["trades"] == 1 and s["worst_streak"] == 1


def test_dashboard_delete_notes_and_stats():
    c = TestClient(web.create_app(sim=True))
    journal.log("short", 4, True, 2, 2, "random test", now=DAY)
    d = c.get("/api/account").json()
    assert d["journal"][0]["index"] == 0 and d["stats"]["trades"] == 1
    assert c.post("/api/journal/delete", json={"index": 0, "date_time": "x", "reason": "t"}).status_code == 400
    d = c.post("/api/journal/delete", json={"index": 0, "date_time": "2026-12-19 10:00", "reason": "test"}).json()
    assert d["journal"] == [] and d["stats"]["trades"] == 0
    journal.log("no", 4, True, -1, None, "", now=DAY, pnl_usd=-9, source="kalshi-auto", ticker="T", result="yes")
    assert c.post("/api/journal/delete", json={"index": 0, "date_time": "2026-12-19 10:00", "reason": "t"}).status_code == 409
    d = c.post("/api/journal/notes", json={"index": 0, "date_time": "2026-12-19 10:00", "emotion": 4,
                                           "lesson": "too close to strike", "rule_followed": True}).json()
    assert d["journal"][0]["emotion"] == "4"
    assert "journal.js" in c.get("/").text and "journal.js" in c.get("/spot").text


def test_cli_journal_list_and_delete(capsys):
    journal.log("short", 4, True, 2, 2, "random test", now=DAY)
    assert spot_main(["journal"]) == 0
    assert "1. 2026-12-19 10:00 short" in capsys.readouterr().out
    assert spot_main(["journal", "--delete", "1"]) == 2                     # needs a reason
    assert spot_main(["journal", "--delete", "1", "--reason", "test entry"]) == 0
    assert journal.rows() == []


# ------------------------------------------------------------ auto-logging settled Kalshi tickets
def _ticket(tmp_path, sim=False, close_ts=1000.0):
    import json
    t = {"ticker": "KXBTC15M-T", "side": "yes", "price": 0.6, "contracts": 16, "fee": 0.17, "cost": 9.77,
         "payout": 16.0, "prob_win": 0.71, "edge": 0.09, "strike": 100000, "score": 4, "close_ts": close_ts,
         "opened_ts": close_ts - 400, "sim": sim}
    (tmp_path / "kalshi_ticket.json").write_text(json.dumps(t))
    return t


def test_settle_due_logs_kalshi_result_itself(tmp_path):
    import asyncio
    from s33k3r.kalshi15 import paper
    _ticket(tmp_path)

    async def posted(_t):
        return "yes"

    async def not_yet(_t):
        return None

    async def broken(_t):
        raise OSError("down")

    now = datetime(2026, 12, 19, 10, 0).timestamp()
    assert asyncio.run(paper.settle_due(posted, now=999)) is None            # window still open
    assert asyncio.run(paper.settle_due(not_yet, now=now)) is None and paper.ticket()
    assert asyncio.run(paper.settle_due(broken, now=now)) is None and paper.ticket()
    out = asyncio.run(paper.settle_due(posted, now=now))
    assert out["won"] and out["pnl"] == 6.23 and paper.ticket() is None
    r = journal.rows()[0]
    assert r["source"] == "kalshi-auto" and r["emotion"] == "" and r["result"] == "yes"
    assert r["ticker"] == "KXBTC15M-T" and float(r["prob_win"]) == 0.71
    assert journal.stats()["notes_to_add"] == 1


def test_settle_due_leaves_sim_tickets_alone(tmp_path):
    import asyncio
    from s33k3r.kalshi15 import paper
    _ticket(tmp_path, sim=True)

    async def posted(_t):
        return "no"
    assert asyncio.run(paper.settle_due(posted, now=5000)) is None and paper.ticket()


def test_dashboard_check_auto_settles(tmp_path, monkeypatch):
    _ticket(tmp_path, close_ts=datetime(2026, 12, 19, 10, 0).timestamp())

    async def posted(_t, http=None):
        return "no"
    monkeypatch.setattr("s33k3r.kalshi15.web.market.fetch_result", posted)
    c = TestClient(web.create_app(sim=True))
    d = c.get("/api/kalshi/check?sim=true").json()
    assert d["auto_settled"]["won"] is False and d["ticket"] is None
    assert d["journal"][0]["source"] == "kalshi-auto" and d["account"]["streak"] == 1
