"""Kalshi backtest on a small synthetic history (no network)."""
import math
import random

import pytest

from s33k3r import history
from s33k3r.kalshi15 import backtest as B
from s33k3r.kalshi15.__main__ import main
from s33k3r.model import fair_prob_yes

T0 = 1_790_000_000 // 3600 * 3600


def make_db(path, days=9, window_days=2, noise=0.08, seed=3):
    rng = random.Random(seed)
    db = history.connect(path)
    n = days * 1440
    p, bars = 95_000.0, []
    for i in range(n):
        o = p
        c = o * math.exp(rng.gauss(0.00001, 0.0007))
        bars.append((T0 + 60 * i, o, max(o, c) * 1.0002, min(o, c) * 0.9998, c, 5.0))
        p = c
    db.executemany("INSERT INTO btc_1m VALUES (?,?,?,?,?,?)", bars)
    close_by_t = {b[0]: b[4] for b in bars}
    start = T0 + (days - window_days) * 86400
    for k in range(window_days * 96 - 1):
        op = start + 900 * k
        cl = op + 900
        strike = close_by_t[op - 60]
        res = "yes" if close_by_t[cl - 60] >= strike else "no"
        tkr = f"KXBTC15M-SYN{cl}"
        db.execute("INSERT INTO hist_windows (ticker, open_ts, close_ts, strike, result, quotes_done) VALUES (?,?,?,?,?,1)",
                   (tkr, op, cl, strike, res))
        for left in history.MINUTES:
            spot = close_by_t[cl - left - 60]
            py = fair_prob_yes(spot, strike, 0.0007 / math.sqrt(60), left)
            mid = min(max(py + rng.uniform(-noise, noise), 0.02), 0.98)
            db.execute("INSERT INTO hist_quotes VALUES (?,?,?,?,?,?)",
                       (tkr, left, round(mid - 0.01, 2), round(mid + 0.01, 2), mid, 10))
    db.commit()
    db.close()


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "hist.db"
    make_db(p)
    return p


def test_backtest_replays_live_rules(db):
    rep = B.run(db, min_h1=100)
    assert rep["windows"] > 150 and rep["evals"] > 1000
    names = [s["name"] for s in rep["strategies"]]
    assert names[3] == "edge ≥3¢" and rep["strategies"][3]["live"]
    by = {s["name"]: s for s in rep["strategies"]}
    # looser edge rules can only add trades
    counts = [by[f"edge ≥{t}¢"]["trades"] for t in (0, 1, 2, 3, 5, 8)]
    assert counts == sorted(counts, reverse=True)
    assert by["pillars 1–3 only (no edge rule)"]["trades"] >= by["edge ≥0¢"]["trades"]
    for s in rep["strategies"]:
        if s.get("trades"):
            assert 0 <= s["win_rate"] <= 1 and s["avg_price"] <= 0.90 and s["staked"] <= 10 * s["trades"] + 1e-9
    assert rep["calibration"]["engine"]["n"] == rep["evals"] and rep["calibration"]["market"]["n"] > 0
    assert rep["verdict"][-1].startswith("Paper only")
    text = B.render(rep)
    assert "← live" in text and "OUT OF SAMPLE" in text and "Not modelled" in text


def test_backtest_skips_windows_without_trend_history(db):
    rep = B.run(db, min_h1=10_000)
    assert rep["windows"] == 0 and rep["skipped"]["short_history"] > 0
    assert "No usable windows" in rep["verdict"][0]


def test_cli_backtest_no_download(db, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(B, "MIN_H1", 100)
    monkeypatch.setattr(B, "out_dir", lambda: tmp_path / "bt")
    monkeypatch.setattr("s33k3r.config.DB_PATH", db)
    assert main(["backtest", "--no-download", "--days", "3650"]) == 0
    out = capsys.readouterr().out
    assert "Kalshi 15m backtest" in out and (tmp_path / "bt" / "kalshi15.json").exists()
    assert B.saved(tmp_path / "bt")["windows"] > 0


def test_slippage_costs_money_and_walk_forward_is_out_of_sample(db):
    rep = B.run(db, min_h1=100, slippage=0.01)
    sl = {r["slippage"]: r for r in rep["slippage_table"]}
    if sl[0.0].get("trades"):
        assert sl[0.0]["trades"] == sl[0.02]["trades"]
        assert sl[0.0]["pnl"] > sl[0.01]["pnl"] > sl[0.02]["pnl"]
    wf = rep["walk_forward"]
    assert wf["train_windows"] + wf["test_windows"] == rep["windows"] and wf["train"][1] <= wf["test"][0]
    assert {g["weight"] for g in wf["grid"]} == set(B.WEIGHTS)
    assert [r["weight"] for r in rep["weights"]] == list(B.WEIGHTS)
    # leaning on Kalshi's price can only shrink the edge, so fewer or equal tickets
    by_w = {r["weight"]: r.get("trades", 0) for r in rep["weights"]}
    assert by_w[0.25] <= by_w[1.0]


def test_simulate_one_ticket_per_window_and_index_range():
    ev = [{"i": 0, "ticker": "A", "close_ts": 1, "engine_yes": 0.8, "market_yes": 0.6, "side": "yes", "price": 0.6,
           "contracts": 16, "fee": 0.17, "result": "yes", "p123": True, "other4": True}]
    ev.append({**ev[0], "close_ts": 2})                              # second check, same window
    ev.append({**ev[0], "i": 1, "ticker": "B", "close_ts": 3, "result": "no"})
    tr = B.simulate(ev, 1.0, 0.03, 0.01)
    assert [t["ticker"] for t in tr] == ["A", "B"] and tr[0]["fill"] == 0.61 and tr[0]["won"] and not tr[1]["won"]
    assert [t["ticker"] for t in B.simulate(ev, 1.0, 0.03, 0.0, lo=1)] == ["B"]
    dear = [{**e, "price": 0.62} for e in ev]
    assert B.simulate(dear, 1.0, 0.03, 0.0) and B.simulate(dear, 0.25, 0.03, 0.0) == []   # blended toward 60¢: no 3¢ edge
