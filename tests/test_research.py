import json
import sqlite3

import pytest

from s33k3r.kalshi15 import backtest as B
from s33k3r.kalshi15 import research as R
from s33k3r.kalshi15 import verdict as V
from s33k3r.kalshi15.__main__ import main
from s33k3r.spot.risk import RiskConfig
from test_backtest import make_db


@pytest.fixture(autouse=True)
def tmpdir_journal(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path))
    monkeypatch.setattr(B, "out_dir", lambda: tmp_path / "bt")
    return tmp_path


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "hist.db"
    make_db(p)
    return p


def add_ticks(path, n_windows=4, ind='{"quotes": "book"}'):
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE index_values (ts REAL PRIMARY KEY, value REAL);
        CREATE TABLE windows (ticker TEXT, open_ts REAL, close_ts REAL, strike REAL, strike_source TEXT, p_5m REAL,
          mkt_5m REAL, p_1m REAL, mkt_1m REAL, signals INT, result TEXT);
        CREATE TABLE ticks (ts REAL, ticker TEXT, secs_left REAL, btc REAL, btc_sources TEXT, strike REAL, sigma REAL,
          p_fair REAL, yes_bid REAL, yes_ask REAL, no_bid REAL, no_ask REAL, yes_ask_size REAL, no_ask_size REAL,
          edge_yes REAL, edge_no REAL, signal TEXT, ind TEXT)""")
    t0 = 1_800_000_000
    db.executemany("INSERT INTO index_values VALUES (?,?)", [(t0 + s, 100_000 + s * 0.5) for s in range(n_windows * 900 + 600)])
    for k in range(n_windows):
        op = t0 + 600 + 900 * k
        db.execute("INSERT INTO windows (ticker, open_ts, close_ts, strike, result) VALUES (?,?,?,?,?)",
                   (f"W{k}", op, op + 900, 100_000 + (op - t0) * 0.5, "yes"))
        for s in range(10, 900, 30):
            db.execute("INSERT INTO ticks (ts, ticker, secs_left, yes_bid, yes_ask, ind) VALUES (?,?,?,?,?,?)",
                       (op + s, f"W{k}", 900 - s, 0.50, 0.52, ind))
    db.commit()
    db.close()


def test_research_tests_every_idea_out_of_sample(db):
    rep = R.run(db, min_h1=100)
    names = [i["name"] for i in rep["ideas"]]
    assert names[0].startswith("Live rules") and len(names) == 8
    for i in rep["ideas"]:
        assert i["verdict"] in ("holds up", "loses money", "too few tickets to judge", "can't tell from luck", "never fired")
    assert set(rep["breakdown"]) == {"price", "minutes_left", "hour_et", "edge", "side"}
    assert rep["tick_lab"]["windows"] == 0 and "No second-by-second" in rep["verdict"][1]
    assert rep["verdict"][-1].startswith("Paper only") and "Live rules" in R.render(rep)


def test_tick_lab_reads_the_recorder(db):
    add_ticks(db)
    lab = R.tick_lab(sqlite3.connect(db))
    assert lab["windows"] == 4 and lab["rows"] and all(r["windows"] <= 4 for r in lab["rows"])


def test_tick_lab_ignores_late_prices(db):
    add_ticks(db, ind="{}")
    assert R.tick_lab(sqlite3.connect(db))["windows"] == 0


def test_edge_status_and_unproven_label(db, tmp_path, capsys):
    assert R.edge_status()["proven"] is False
    rep = R.run(db, min_h1=100)
    rep["ideas"][0]["verdict"] = "holds up"
    R.save(rep)
    assert R.edge_status()["proven"] and R.edge_status()["source"] == "research"


def test_brti_index_drives_the_price(monkeypatch):
    from test_kalshi15 import NOW, UP, _data, _mk
    monkeypatch.setattr(V.K.SP, "htf_trend", lambda h1, h4, p: V.K.SP.Pillar("x", True, "up", data={"direction": "long"}))
    d = _data(UP, _mk())
    d["index"] = [(NOW - 600 + s, 99_000.0) for s in range(600)]     # BRTI well below the strike
    v = V.evaluate(d, RiskConfig(), now=NOW)
    assert v.plan["price_source"] == "BRTI" and v.plan["side"] == "no" and v.price == 99_000.0


def test_cli_research(db, monkeypatch, capsys):
    monkeypatch.setattr("s33k3r.config.DB_PATH", db)
    monkeypatch.setattr(B, "MIN_H1", 100)
    monkeypatch.setattr(R.B, "MIN_H1", 100)
    assert main(["research"]) in (0,)
    assert "edge research" in capsys.readouterr().out


def test_slices_and_fade_rules(monkeypatch):
    e = {"p123": True, "other4": True, "side": "no", "price": 0.55, "hour": 14, "engine_yes": 0.2, "market_yes": 0.45,
         "yb": 0.44, "ya": 0.46, "mid_prev": 0.30, "mv1": 2.5, "ticker": "T", "i": 0, "result": "no"}
    monkeypatch.setattr(R.B, "_edge", lambda ev, w: 0.10)
    assert R.sliced(False, True, 0.60)(e)[0] == "no"
    assert R.sliced(True, False, None)(e) is None            # NO side filtered out
    assert R.sliced(False, False, 0.50)(e) is None           # too expensive
    assert R.sliced(False, True, None)({**e, "hour": 9}) is None
    assert R.slice_label(True, True, 0.6) == "YES only, noon–6pm ET, ask ≤60¢"
    # BTC jumped up 2.5 ATR and Kalshi's mid jumped 15¢ up: fade = buy NO at 1 − yes bid
    got = R.fade(2.0, 0.10)(e)
    assert got[0] == "no" and abs(got[1] - 0.56) < 1e-9
    assert R.fade(3.0, 0.10)(e) is None                      # move not big enough
    assert R.fade(2.0, 0.20)(e) is None                      # Kalshi didn't overreact enough
