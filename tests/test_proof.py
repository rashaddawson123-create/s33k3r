import json
import random
import sqlite3

import pytest

from s33k3r import config, proof
from s33k3r.calls import CallLog


def _db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    return CallLog(db)


def _call(log, i, edge, win, sig="b1-abc", price=0.55, size=25.0):
    log.add(f"T{i}", 1000 + i, "YES",
            {"yes_ask": price, "no_ask": 1 - price + 0.01, "p_fair": 0.7, "secs_left": 800,
             "edge_yes": edge, "edge_no": -0.1, "btc": 1, "rules_sig": sig, "yes_ask_size": size},
            strategy="early_blend")
    log.settle(f"T{i}", "yes" if win else "no")


def test_stats_and_range():
    s = proof.stats([0.4, -0.6, 0.4, 0.4])
    assert s["n"] == 4 and s["wins"] == 3
    assert s["avg"] == pytest.approx(0.15)
    assert s["lo"] < s["avg"] < s["hi"]
    assert proof.stats([])["avg"] is None


def _rs(pnl, mark=0.03, spread=0.1):
    """Rounds with these results; 60-second prices average `mark`, swinging `spread` either side."""
    return [{"t": i, "pnl": p, "mark": None if mark is None else mark + (spread if i % 2 else -spread)}
            for i, p in enumerate(pnl)]


def _mix(wins, losses, win=0.45, loss=-0.55):
    """Wins and losses spread evenly, so no long streak at either end."""
    n, out, w = wins + losses, [], 0
    for i in range(1, n + 1):
        take = round(wins * i / n) > w
        w += take
        out.append(win if take else loss)
    return out


def test_first_line_reached_decides():
    assert proof.verdict([])["stage"] == "collecting"
    assert proof.verdict(_rs(_mix(60, 40)))["stage"] == "collecting"      # +5 cents after 100 rounds: still too early
    v = proof.verdict(_rs(_mix(5, 45)))
    assert v["stage"] == "stop" and v["at"] == 30                         # a disaster stops at the first chance, not before
    assert proof.verdict(_rs(_mix(3, 26)))["stage"] == "collecting"
    assert proof.verdict(_rs(_mix(112, 87)))["stage"] == "collecting"     # 199 rounds: no look yet
    assert proof.verdict(_rs(_mix(112, 88)))["stage"] == "go_small"


def test_the_one_look_needs_both_scores():
    good = _mix(112, 88)
    assert proof.verdict(_rs(good, mark=0.0))["stage"] == "stop"          # won, but the price a minute later says luck
    v = proof.verdict(_rs(_mix(108, 92)))                                 # price moved our way, but it lost money
    assert v["stage"] == "stop" and "below zero" in v["text"]
    v = proof.verdict(_rs(good, mark=None))
    assert v["stage"] == "stop" and "can't be judged" in v["text"]


def test_the_look_happens_once():
    first = _rs(_mix(112, 88), mark=0.0)
    later = [{"t": 1000 + i, "pnl": p, "mark": 0.4} for i, p in enumerate(_mix(80, 20))]
    assert proof.verdict(first + later)["stage"] == "stop"                # better rounds afterwards don't reopen it
    ok = _rs(_mix(112, 88))
    assert proof.verdict(ok + _rs(_mix(20, 25)))["stage"] == "go_small"   # and a normal dip doesn't undo a pass


def test_proven_when_the_pretend_dollar_reaches_twenty():
    v = proof.verdict(_rs(_mix(1300, 700)))
    assert v["stage"] == "proven" and v["at"] > 100 and v["bank"] >= 20
    assert proof.verdict(_rs(_mix(1300, 700) + [-0.55] * 60))["stage"] == "proven"   # stays decided


def test_no_edge_rarely_passes():
    """The old lines let a coin flip through a third of the time at 100 calls."""
    rnd = random.Random(5)
    small = proven = 0
    for _ in range(400):
        rs = [{"t": i, "pnl": 0.45 if rnd.random() < 0.55 else -0.55, "mark": rnd.gauss(0, 0.106)} for i in range(400)]
        seen = proof.verdict(rs)["stage"]
        small += seen == "go_small"
        proven += seen == "proven"
    assert small / 400 < 0.05 and proven / 400 < 0.05


def test_markout_is_after_costs_for_both_sides():
    c = {"side": "YES", "price": 0.50, "fee": 0.018, "mid60": 0.55}
    assert proof.markout(c) == pytest.approx(0.032)
    assert proof.markout({**c, "side": "NO"}) == pytest.approx(-0.068)
    assert proof.markout({**c, "mid60": None}) is None


def test_the_price_a_minute_later_is_saved_once():
    log = _db()
    _call(log, 1, 0.12, True)
    t = log.db.execute("SELECT opened_ts FROM calls").fetchone()[0]
    assert log.mark("T1", t + 40, .59, .61) == 0                          # too early
    assert log.mark("T1", t + 62, .50, .61) == 0                          # too wide to be a real price
    assert log.mark("T1", t + 62, None, .61) == 0
    assert log.mark("T2", t + 62, .59, .61) == 0                          # another round
    assert log.mark("T1", t + 64, .59, .61) == 1
    assert log.mark("T1", t + 66, .69, .71) == 0                          # once only
    assert log.db.execute("SELECT mid60 FROM calls").fetchone()[0] == pytest.approx(.60)
    _call(log, 3, 0.12, True)
    assert log.mark("T3", t + 200, .59, .61) == 0                         # too late to be the same test


def test_coins_in_the_same_round_count_once():
    base = {"side": "YES", "price": .5, "fee": .02, "mid60": .56, "opened_ts": 1}
    rs = proof.rounds([{**base, "coin": "btc", "close_ts": 900, "pnl": .48}, {**base, "coin": "eth", "close_ts": 900, "pnl": -.52},
                       {**base, "coin": "btc", "close_ts": 1800, "pnl": .48, "mid60": None}])
    assert [round(r["pnl"], 4) for r in rs] == [-.02, .48] and rs[0]["coins"] == ["btc", "eth"]
    assert rs[0]["mark"] == pytest.approx(.04) and rs[1]["mark"] is None


def test_shelved_when_calls_are_too_rare(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "data").mkdir()
    def report(per_month):
        ms = [{"month": f"2026-{m}", "rounds": 2880, "grade_a": {"n": per_month}} for m in ("10", "11", "12")]
        (tmp_path / "data" / "blend_report.json").write_text(json.dumps({"strategy_check": {"by_month": ms}}))
    assert proof.pace(["btc"], [], 0) is None and proof.verdict([], None)["stage"] == "collecting"
    report(2)
    p = proof.pace(["btc"], [], 0)
    assert p == pytest.approx(2 / 30 * 56) and proof.verdict([], p)["stage"] == "shelved"
    now = 100 * 86400                                                     # live calls came back: 8 a day for 40 days
    live = [{"t": now - 40 * 86400 + i * 10800, "pnl": 0.1, "mark": 0.1} for i in range(320)]
    assert proof.pace(["btc"], live, now) > 200
    report(160)
    assert proof.verdict([], proof.pace(["btc"], [], 0))["stage"] == "collecting"


def test_new_lines_restart_the_count(monkeypatch):
    old = proof.rules_sig({"a": 1})
    monkeypatch.setitem(proof.LINES, "version", 3)
    assert proof.rules_sig({"a": 1}) != old and old.startswith(proof.QUOTES)


def test_only_grade_a_and_current_rules_count():
    log = _db()
    _call(log, 1, 0.12, True)                 # grade A, current rules
    _call(log, 2, 0.12, False, sig="b1-old")     # grade A, older rules -> not counted
    _call(log, 3, 0.01, True)                 # not grade A
    out = proof.coin_calls("btc", "early_blend", "b1-abc", log.db)
    assert len(out["rows"]) == 1 and out["older_rules"] == 1
    assert out["rows"][0]["ask_size"] == 25.0


def test_rules_sig_is_stable_and_order_free():
    assert proof.rules_sig({"a": 1, "b": 2}) == proof.rules_sig({"b": 2, "a": 1})
    assert proof.rules_sig({"a": 1}) != proof.rules_sig({"a": 2})


def test_other_coins_count_only_after_their_backtest(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "data" / "eth").mkdir(parents=True)
    assert proof.counts_toward("btc")
    assert not proof.counts_toward("eth")
    rep = {"strategy_check": {"by_grade": {"A": {"n": 500, "avg_pnl": 0.04, "ci_low": 0.01, "ci_high": 0.07}}}}
    (tmp_path / "data" / "eth" / "blend_report.json").write_text(json.dumps(rep))
    assert proof.counts_toward("eth")


def test_build_and_csv_combine_counted_coins(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    log = _db()
    for i in range(5):
        _call(log, i, 0.12, i % 2 == 0)
    d = proof.build("early_blend", ["btc", "sol"], "btc", log.db, "b1-abc")
    assert d["n"] == 5 and d["calls"] == 5 and d["series"][-1]["n"] == 5 and d["mark"]["n"] == 0
    sol = next(c for c in d["coins"] if c["coin"] == "sol")
    assert not sol["counts"] and not sol["running"]
    assert d["fills"]["known"] == 5 and d["fills"]["thin"] == 0
    csv_text = proof.to_csv("early_blend", ["btc", "sol"], "btc", log.db, "b1-abc")
    assert csv_text.count("\n") == 6 and csv_text.startswith("coin,ticker")


def test_calls_made_on_late_prices_never_count():
    log = _db()
    _call(log, 1, 0.12, True, sig="abc")      # before Dec 26: scored on prices nobody could buy at
    _call(log, 2, 0.12, True, sig=None)
    _call(log, 3, 0.12, True)
    for sig in ("b1-abc", None):
        assert [r["ticker"] for r in proof.coin_calls("btc", "early_blend", sig, log.db)["rows"]] == ["T3"]
    assert log.grade_a_by_edge("early_blend")["calls"] == 1
