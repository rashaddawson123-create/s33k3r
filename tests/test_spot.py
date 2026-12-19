"""S33K3R v2 spot engine: pillars, risk rules, journal lock, verdict card."""
from datetime import datetime, timedelta

import pytest

from s33k3r.spot import card, data, journal, pillars as P
from s33k3r.spot.risk import RiskConfig, RiskRuleError, check_stop_move, lock_status, position_size, reward_risk
from s33k3r.spot.verdict import Verdict, evaluate

T0 = 1_700_000_000 // 86400 * 86400


def bars(closes, tf=300, t0=T0, wick=1.0, vols=None):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        o = prev
        out.append({"t": t0 + tf * i, "o": o, "h": max(o, c) + wick, "l": min(o, c) - wick, "c": c,
                    "v": (vols or {}).get(i, 10.0)})
        prev = c
    return out


def zigzag(start, legs):
    """Price path of alternating legs: each leg is (bars, step)."""
    path, p = [], start
    for n, step in legs:
        for _ in range(n):
            p += step
            path.append(p)
    return path


# ------------------------------------------------------------------- risk rules
def test_position_size_risks_one_percent():
    sz = position_size(RiskConfig(), entry=60_000, stop=58_800)       # $1,200 stop
    assert sz["risk_usd"] == pytest.approx(10.0)
    assert sz["btc"] == pytest.approx(10 / 1200)
    assert not sz["capped"]


def test_position_size_capped_at_account_value_on_spot():
    sz = position_size(RiskConfig(), entry=60_000, stop=59_700)       # $300 stop would need $2,000 of BTC
    assert sz["capped"] and sz["usd"] == pytest.approx(1000)
    assert sz["risk_usd"] == pytest.approx(5.0)


def test_risk_limits_enforced():
    with pytest.raises(RiskRuleError):
        RiskConfig(risk_pct=2.0)
    with pytest.raises(RiskRuleError):
        RiskConfig(daily_loss_pct=5.0)
    assert RiskConfig().risk_usd == 10 and RiskConfig().daily_loss_usd == 20


def test_reward_risk():
    assert reward_risk(100, 90, 120) == pytest.approx(2.0)
    assert reward_risk(100, 110, 80) == pytest.approx(2.0)
    assert reward_risk(100, 110, 120) is None                          # stop on the wrong side


def test_stops_never_widen():
    assert check_stop_move("long", 100, 95, 97) == 97                  # tightening is fine
    assert check_stop_move("short", 100, 105, 100) == 100
    with pytest.raises(RiskRuleError):
        check_stop_move("long", 100, 95, 94)
    with pytest.raises(RiskRuleError):
        check_stop_move("short", 100, 105, 106)


def test_lock_on_daily_loss_or_two_losses():
    cfg = RiskConfig()
    assert lock_status(cfg, -20.0, 0)[0]
    assert not lock_status(cfg, -19.99, 1)[0]
    assert lock_status(cfg, +5, 2)[0]


# --------------------------------------------------------------------- journal
def test_journal_two_losses_lock_today_only(tmp_path):
    day = datetime(2026, 12, 18, 10, 0)
    journal.log("long", 4, True, -1, 2, "stopped out", now=day, path=tmp_path)
    assert not journal.state(day, tmp_path)["locked"]
    journal.log("short", 4, True, -1, 3, "stopped again", now=day + timedelta(hours=1), path=tmp_path)
    st = journal.state(day + timedelta(hours=2), tmp_path)
    assert st["locked"] and st["equity"] == pytest.approx(980) and st["day_pnl"] == pytest.approx(-20)
    assert not journal.state(day + timedelta(days=1), tmp_path)["locked"]


def test_journal_win_resets_streak(tmp_path):
    day = datetime(2026, 12, 18, 10, 0)
    journal.log("long", 4, True, -1, 2, "a", now=day, path=tmp_path)
    journal.log("long", 4, True, 2.5, 2, "b", now=day, path=tmp_path)
    st = journal.state(day, tmp_path)
    assert st["streak"] == 0 and st["day_pnl"] == pytest.approx(15) and not st["locked"]


def test_journal_rejects_bad_input(tmp_path):
    with pytest.raises(ValueError):
        journal.log("up", 4, True, 1, 2, "x", path=tmp_path)
    with pytest.raises(ValueError):
        journal.log("long", 4, True, 1, 9, "x", path=tmp_path)


# --------------------------------------------------------------------- pillars
def test_atr_and_closed():
    b = bars([100] * 20, wick=1.0)
    assert P.atr(b) == pytest.approx(2.0)
    assert len(P.closed(b, 300, b[-1]["t"] + 10)) == 19
    assert len(P.closed(b, 300, b[-1]["t"] + 300)) == 20


def test_structure_up_down_range():
    up = bars(zigzag(100, [(6, 2), (4, -1.5)] * 6), tf=3600)
    down = bars(zigzag(200, [(6, -2), (4, 1.5)] * 6), tf=3600)
    flat = bars(zigzag(100, [(6, 2), (6, -2)] * 6), tf=3600)
    assert P.structure(up)[0] == "up"
    assert P.structure(down)[0] == "down"
    assert P.structure(flat)[0] == "range"


def test_htf_trend_pass_and_wrong_side_of_ema():
    h1 = bars(zigzag(100, [(6, 2), (4, -1.5)] * 10), tf=3600)
    h4 = data.prices.aggregate([dict(b) for b in h1], 14400)
    good = P.htf_trend(h1, h4, h1[-1]["c"])
    assert good.passed and good.data["direction"] == "long"
    bad = P.htf_trend(h1, h4, 1.0)                                      # price far below the EMAs
    assert not bad.passed and "EMA" in bad.reason


def test_key_location():
    lv = [(100.0, "prior day low"), (130.0, "prior day high")]
    assert P.key_location("long", 101.0, lv, atr15=4).passed            # within ½ ATR above support
    far = P.key_location("long", 115.0, lv, atr15=4)
    assert not far.passed and "100" in far.wait_for
    assert P.key_location("short", 129.0, lv, atr15=4).passed


def test_momentum_break_and_overextension():
    path = [100 + (i % 2) * 0.2 for i in range(40)]
    path += [101, 103, 105, 104, 103, 102.5, 102, 102.4, 103]          # swing high ~105
    path += [104, 104.5, 106.5]                                         # close breaks above it
    p = P.momentum("long", bars(path, wick=0.3))
    assert p.passed and "broke" in p.reason
    hot = P.momentum("long", bars([100 + i for i in range(60)], wick=0.1))
    assert not hot.passed and "overextended" in hot.reason


def test_execution_rr_and_news():
    pl = {"entry": 100.0, "stop": 95.0, "risk": 5.0, "target": 108.0, "target_name": "1H swing high",
          "rr": 1.6, "tp1": 107.5}
    q = {"a": 100.0, "b": 100.01}
    low = P.execution("long", pl, q, 60, True, 2.0)
    assert not low.passed and "$99" in low.wait_for                     # (108 + 2·95) / 3 = 99.33
    ok = {**pl, "target": 112.0, "rr": 2.4}
    assert P.execution("long", ok, q, 60, True, 2.0).passed
    assert "macro" in P.execution("long", ok, q, 60, False, 2.0).reason
    assert not P.execution("long", ok, {"a": 100, "b": 101}, 60, True, 2.0).passed   # 1% exchange gap


# --------------------------------------------------------------------- verdict
def test_locked_session_card():
    v = evaluate({}, RiskConfig(), locked=True, lock_reason="2 losses in a row (limit 2)")
    assert v.call == "SESSION LOCKED"
    assert "SESSION LOCKED — STEP AWAY" in card.render(v)


def test_sim_run_produces_four_pillars():
    d = data.simulated(seed=3)
    v = evaluate(d, RiskConfig(), news_clear=True)
    assert v.call in ("ENTER LONG", "ENTER SHORT", "NO TRADE") and len(v.pillars) == 4
    text = card.render(v)
    assert "Confluence Score" in text and text.count("[Pass]") + text.count("[Fail]") == 4


def test_enter_card_shows_plan_and_size():
    pl = {"entry": 60_000.0, "stop": 58_800.0, "risk": 1200.0, "target": 63_000.0, "target_name": "4H swing high",
          "rr": 2.5, "tp1": 61_800.0}
    ps = [P.Pillar(n, True, "ok") for n in ("HTF Trend (1H/4H)", "Key Location", "Momentum & Volatility",
                                             "R:R & Execution Sanity")]
    v = Verdict("ENTER LONG", ps, pl, position_size(RiskConfig(), 60_000, 58_800), price=60_000)
    text = card.render(v)
    assert "`4 / 4`" in text and "$58,800.00" in text and "0.00833 BTC" in text
