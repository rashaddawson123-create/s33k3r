import sqlite3

from s33k3r import indicators as ind
from s33k3r import rules
from s33k3r.calls import CallLog, fee_per_contract

BASE = {"p": 0.6, "secs_left": 300, "yes_bid": 0.48, "yes_ask": 0.50, "no_ask": 0.52,
        "edge_yes": 0.08, "edge_no": -0.15, "ind": {"trend": "down", "rsi": 80}}


def test_defaults_and_basic_signal():
    r = dict(rules.DEFAULTS)
    assert rules.evaluate(r, BASE)[0] == "YES"
    assert rules.evaluate(r, {**BASE, "stale": True})[0] == "STALE"
    assert rules.evaluate(r, {**BASE, "secs_left": 890})[0] == "WAIT"
    assert rules.evaluate(r, {**BASE, "edge_yes": 0.01})[0] == "NO TRADE"


def test_filters_block_with_reasons():
    r = {**rules.DEFAULTS, "trend_filter": True}
    sig, notes = rules.evaluate(r, BASE)
    assert sig == "NO TRADE" and "trend is down" in notes[0]
    r = {**rules.DEFAULTS, "rsi_filter": True}
    assert "RSI 80" in rules.evaluate(r, BASE)[1][0]
    r = {**rules.DEFAULTS, "sides": "no"}
    assert "turned off" in rules.evaluate(r, BASE)[1][0]
    r = {**rules.DEFAULTS, "max_price": 0.45}
    assert "outside" in rules.evaluate(r, BASE)[1][0]
    r = {**rules.DEFAULTS, "max_spread": 0.01}
    assert "spread" in rules.evaluate(r, BASE)[1][0]


def test_clean_enforces_types_and_limits():
    r = rules.clean({"min_edge": "0.9", "rsi_high": 120.7, "sides": "sideways", "paper": 0, "contracts": 5,
                     "min_price": 0.8, "max_price": 0.2, "junk": 1}, dict(rules.DEFAULTS))
    assert r["min_edge"] == 0.5 and r["rsi_high"] == 100 and r["sides"] == "both"
    assert "paper" not in r and "contracts" not in r                 # paper trading is gone; old keys are ignored
    assert r["min_price"] == 0.2 and r["max_price"] == 0.8 and "junk" not in r


def test_calls_record_settle_and_stats():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    log = CallLog(db)
    tick = {"yes_ask": 0.40, "no_ask": 0.62, "p_fair": 0.55, "secs_left": 300,
            "edge_yes": 0.13, "edge_no": -0.2, "btc": 92000}
    assert log.add("W1", 1000, "YES", tick)
    assert log.add("W1", 1000, "NO", tick) is None                 # one call per round per strategy
    assert log.add("W2", 1900, "NO", tick)
    assert log.add("W3", 2800, "WAIT", tick) is None
    s = log.summary()
    assert len(s["open"]) == 2 and s["calls"] == 0 and s["right_rate"] is None
    log.settle("W1", "yes")
    log.settle("W2", "yes")
    s = log.summary()
    win = 0.60 - fee_per_contract(0.40)
    loss = -0.62 - fee_per_contract(0.62)
    assert s["calls"] == 2 and s["right"] == 1 and abs(s["avg_price"] - 0.51) < 1e-9
    assert abs(s["total_per_contract"] - round(win + loss, 4)) < 1e-9 and abs(s["per_contract"] - (win + loss) / 2) < 1e-9
    assert log.recent_sides("math", 5) == ["YES", "NO"]


def test_fee_per_contract_matches_table():
    assert fee_per_contract(0.5, contracts=100) == 0.0175 and fee_per_contract(0.5) == 0.018


def test_macd_chop_profile_cone():
    closes = [100 + i * 0.5 for i in range(60)]
    line, sig, hist = ind.macd_series(closes)
    assert line[-1] > 0 and line[0] is None
    bars = [{"t": i * 60, "o": c, "h": c + 1, "l": c - 1, "c": c, "v": 1.0} for i, c in enumerate(closes)]
    chop = ind.chop_series(bars)
    assert chop[-1] is not None and chop[-1] < 50                     # steady trend = low chop
    flat = [{"t": i * 60, "o": 100, "h": 101, "l": 99, "c": 100 + (i % 2), "v": 1.0} for i in range(60)]
    assert ind.chop_series(flat)[-1] > 60                              # sideways = high chop
    prof = ind.volume_profile(bars)
    assert prof["val"] <= prof["poc"] <= prof["vah"]
    c = ind.cone(100.0, 1e-4, 1000.0, 1900.0, 60)
    assert c["t"][0] == 960 and c["t"][-1] == 1860 + 0 or c["t"][-1] <= 1900
    assert c["u95"][-1] > c["u68"][-1] > 100 > c["l68"][-1] > c["l95"][-1]


def test_merge_live_higher_timeframe():
    cs = [{"t": 0, "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 1}]
    m = ind.merge_live(cs, [(120, 3.0), (200, 1.0)], period=300)
    assert m[-1]["h"] == 3.0 and m[-1]["c"] == 1.0 and len(m) == 1


def test_grade_a_by_edge_ignores_agreement_bonus():
    """The watch scoreboard must grade by edge alone, matching the blend backtest —
    a call that is only grade A because other signals agreed must not count."""
    db = sqlite3.connect(":memory:"); db.row_factory = sqlite3.Row
    cl = CallLog(db)
    tick = {"yes_ask": 0.50, "no_ask": 0.50, "p_fair": 0.6, "no_ask_size": 0, "secs_left": 800, "btc": 90000, "rules_sig": "b1-x"}
    cl.add("T1", 1000, "YES", {**tick, "edge_yes": 0.07, "edge_no": -0.1, "agree": 0}, strategy="early_blend")  # A by edge
    cl.add("T2", 1000, "YES", {**tick, "edge_yes": 0.05, "edge_no": -0.1, "agree": 4}, strategy="early_blend")  # B by edge, A only via agree
    cl.settle("T1", "yes"); cl.settle("T2", "no")
    a = cl.grade_a_by_edge("early_blend")
    assert a["calls"] == 1 and a["right"] == 1                 # only the genuine edge-A call counts
    assert cl.summary("early_blend")["by_grade"]["A"]["calls"] == 2   # stored grade (with agree) counts both


def test_summary_leaves_out_calls_made_at_late_prices(tmp_path):
    from s33k3r.store import Store
    s = Store(tmp_path / "r.db")
    log = CallLog(s.db)

    def call(ticker, at, side="YES", strategy="math"):
        log.add(ticker, at + 900, side, {"yes_ask": 0.5, "no_ask": 0.5, "p_fair": 0.6, "edge_yes": 0.1, "edge_no": 0.1}, strategy=strategy)
        s.db.execute("UPDATE calls SET opened_ts=? WHERE ticker=? AND strategy=?", [at, ticker, strategy])
        log.settle(ticker, "yes")
    call("OLD", 100)
    call("OLD2", 110, strategy="strong_momentum")
    assert log.summary()["calls"] == 2 and log.summary()["late"] == 0          # nothing recorded yet: nothing to leave out
    s.db.execute("INSERT INTO ticks (ts, ticker, ind) VALUES (100, 'OLD', '{}')")
    s.db.execute("INSERT INTO ticks (ts, ticker, ind) VALUES (200, 'NEW', '{\"quotes\": \"book\"}')")
    call("NEW", 200, "NO")                                                      # no rules_sig, but a real price
    a, m = log.summary(), log.summary("math")
    assert (a["calls"], a["right"], a["late"], a["real_since"]) == (1, 0, 2, 200)
    assert (m["calls"], m["late"], len(m["recent"])) == (1, 1, 1)
    assert log.summary(since=105)["late"] == 1 and log.summary(since=300)["calls"] == 0
    assert log.recent_sides("math", 5) == ["YES", "NO"]                         # what the strategies trade on is unchanged
