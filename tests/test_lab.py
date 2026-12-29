from pathlib import Path

import numpy as np
import pytest

pd = pytest.importorskip("pandas")   # only the lab needs it: requirements-lab.txt
from s33k3r.lab import data, engine, gate, page, store  # noqa: E402

IDEAS = Path(engine.__file__).parent / "ideas"


def bars(n=2200, seed=0, drift=0.0003):
    idx = pd.bdate_range("2018-01-01", periods=n)
    rng = np.random.default_rng(seed)
    out = {}
    for a in engine.ASSETS:
        c = 100 * np.exp(np.cumsum(rng.normal(drift, 0.03, n)))
        out[a] = pd.DataFrame({"open": c, "high": c * 1.01, "low": c * .99, "close": c, "volume": 1.0}, idx)
    return out


def flat_weights(d, x):
    return pd.DataFrame({"BTC": x, "ETH": 0.0}, d["BTC"].index)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_LAB_DIR", str(tmp_path / "lab"))
    return tmp_path


def admit(d, upto, key="trend"):
    """Put a shipped idea straight into the bot, as if it joined after bar `upto`."""
    reg = store.read()
    (store.folder() / "ideas").mkdir(parents=True, exist_ok=True)
    (store.folder() / "ideas" / f"{key}.py").write_bytes((IDEAS / f"{key}.py").read_bytes())
    reg["ideas"].append(store.join({"id": key, "name": key, "plain": "", "source": "",
                                    "hash": engine.file_hash(IDEAS / f"{key}.py"),
                                    "examined_at": "2026-12-29T00:00:00+00:00", "exam": {"worst_drop": -0.25}},
                                   str(d["BTC"].index[upto].date()), ("2018-06-01", str(d["BTC"].index[upto].date()))))
    store.write(reg)


def head(d, n):
    return {a: x.iloc[:n] for a, x in d.items()}


def test_simulate_by_hand():
    close = np.array([[100.0, 1], [110, 1], [99, 1]])
    eq = engine.simulate(close, np.array([[1.0, 0], [0.5, 0], [0.5, 0]]), cost=0.01, fee=0)
    assert eq[0] == pytest.approx(0.99)
    assert eq[1] == pytest.approx(0.99 * 1.1 * (1 - 0.01 * 0.5))
    assert eq[2] == pytest.approx(eq[1] * 0.95)   # half invested through a 10% fall, no trade


def test_many_runs_match_one_at_a_time():
    d = bars(300)
    close = np.column_stack([d[a]["close"] for a in engine.ASSETS])
    t = np.random.default_rng(1).choice([0, .25, .5], (300, 7, 2))
    many = engine.simulate(close, t)
    for k in range(7):
        assert np.allclose(many[:, k], engine.simulate(close, t[:, k]))


def test_lookahead_shorting_and_borrowing_are_rejected():
    d = bars(400)
    with pytest.raises(engine.IdeaError, match="looks ahead"):
        engine.check_no_lookahead(lambda x: flat_weights(x, (x["BTC"]["close"].shift(-1) > x["BTC"]["close"]) * 1.0), d)
    with pytest.raises(engine.IdeaError, match="shorting"):
        engine.weights(lambda x: flat_weights(x, -0.1), d)
    with pytest.raises(engine.IdeaError, match="borrowing"):
        engine.weights(lambda x: flat_weights(x, 1.2), d)


@pytest.mark.parametrize("path", sorted(IDEAS.glob("*.py")), ids=lambda p: p.stem)
def test_shipped_ideas_follow_the_rules(path):
    engine.check_no_lookahead(engine.load_idea(path), bars(700), cuts=12)


def test_luck_check_passes_about_as_often_as_it_says():
    """300 strategies that trade at random: about 1% should get past the 1% bar, and about 20% past the 20% bar."""
    rng, p = np.random.default_rng(3), []
    for k in range(300):
        close = np.column_stack([100 * np.exp(np.cumsum(rng.normal(0, .03, 500))), np.ones(500)])
        on = (np.cumsum(rng.random(500) < 0.05) % 2).astype(float)   # flips about every 20 days
        p.append(engine.timing_p(close, np.column_stack([on, on * 0])))
    p = np.array(p)
    assert (p <= 0.01).mean() <= 0.03
    assert 0.13 <= (p <= 0.20).mean() <= 0.27


def test_exam_passes_a_real_edge_and_fails_luck_and_copies():
    d = bars()
    up = (d["BTC"]["close"].shift(-1) > d["BTC"]["close"]).astype(float)
    rng = np.random.default_rng(0)
    good = flat_weights(d, np.where(rng.random(len(up)) < 0.75, up, 1 - up))  # right 75% of the time
    r = gate.exam(d, good, {})
    assert r["checks"]["luck at most 1%"] and r["checks"]["made money"]
    assert not gate.exam(d, good, {"same": good})["checks"]["different from what the bot already runs"]
    assert not gate.exam(d, flat_weights(d, 1.0), {})["passed"]   # always holding has no timing skill


def test_bars_wait_for_the_close_and_monday_includes_the_weekend():
    idx = pd.date_range("2026-12-24", "2026-12-28 20:00", freq="h")
    h = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": np.arange(len(idx), dtype=float), "volume": 1.0}, idx)
    h.loc["2026-12-26 10:00", "high"] = 9.0
    b = data.weekday_bars(h)
    assert [str(x.date()) for x in b.index] == ["2026-12-24", "2026-12-25", "2026-12-28"]
    assert b["high"].iloc[-1] == 9.0 and b["volume"].iloc[-1] == 72
    assert len(data.weekday_bars(h.iloc[:-1])) == 2


def test_ledger_starts_after_joining_and_a_missed_week_changes_nothing(lab, monkeypatch):
    d = bars(800)
    admit(d, 599)
    for n in range(600, 640):
        store.update(head(d, n))
    daily = [(r["bar"], r["account"], r["balance"]) for r in store.ledger()]
    assert daily[0][0] == str(d["BTC"].index[600].date())
    monkeypatch.setenv("S33K3R_LAB_DIR", str(lab / "gap"))
    admit(d, 599)
    store.update(head(d, 610))
    store.update(head(d, 639))
    assert [(r["bar"], r["account"], r["balance"]) for r in store.ledger()] == daily
    assert store.update(head(d, 639))["added"] == []


def test_ledger_refuses_rewritten_history_and_edited_ideas(lab):
    d = bars(800)
    d["BTC"] = d["BTC"].assign(close=100 * 1.004 ** np.arange(800.0))  # always rising, so the trend rule is in
    admit(d, 599)
    store.update(head(d, 640))
    bent = head(d, 641)
    bent["BTC"] = bent["BTC"].copy()
    bent["BTC"].iloc[620, bent["BTC"].columns.get_loc("close")] *= 1.05
    before = store.ledger()
    with pytest.raises(store.LabError, match="replay"):
        store.update(bent)
    assert store.ledger() == before
    p = store.folder() / "ideas" / "trend.py"
    p.write_text(p.read_text() + "\n# tweak\n")
    with pytest.raises(store.LabError, match="edited"):
        store.update(head(d, 641))


def test_bot_splits_money_and_drops_a_benched_strategy(lab):
    d = bars(800)
    admit(d, 599)
    admit(d, 619, "stronger_coin")
    acc = store.accounts(store.read(), d)
    t, s, b = (acc[k][0] for k in ("trend", "stronger_coin", "bot"))
    assert np.allclose(b.iloc[:20], t.iloc[:20])
    assert np.allclose(b.iloc[20:], (t.iloc[20:].to_numpy() + s.to_numpy()) / 2)
    reg = store.read()
    reg["ideas"][1]["spells"][0][1] = str(d["BTC"].index[700].date())
    acc = store.accounts(reg, d)
    assert acc["stronger_coin"][0].index[-1] == d["BTC"].index[-1]   # its own account carries on
    assert np.allclose(acc["bot"][0].iloc[101:], acc["trend"][0].iloc[101:])


def test_one_exam_each_after_a_passed_screen_and_a_yearly_limit(lab, monkeypatch):
    d = bars(1300)
    f = lab / "mine.py"
    f.write_text((IDEAS / "breakout.py").read_text())
    with pytest.raises(store.LabError, match="losing side"):
        store.screen(f, d)
    f.write_text(f.read_text() + '\nLOSING_SIDE = "Traders who sell into strength too early, out of habit, and buy back higher."\n')
    ask = dict(name="n", plain="p", source="s", source_data_to="2025-01")
    with pytest.raises(store.LabError, match="screen"):
        store.exam(f, d, **ask)
    monkeypatch.setattr(gate, "screen", lambda d, w: {"passed": True})
    assert store.screen(f, d)["passed"]
    store.exam(f, d, **ask)
    with pytest.raises(store.LabError, match="already"):
        store.exam(f, d, **ask)
    g = lab / "other.py"
    g.write_text(f.read_text() + "\n# v2\n")
    store.screen(g, d)
    monkeypatch.setattr(gate, "EXAMS_PER_YEAR", 1)
    with pytest.raises(store.LabError, match="used"):
        store.exam(g, d, **ask)


def test_catching_up_past_a_bench_matches_running_daily(lab, monkeypatch):
    d = bars(800)
    c = d["BTC"]["close"].to_numpy().copy()
    c[:620], c[620:] = 100 * 1.004 ** np.arange(620), 100 * 1.004 ** 620 * 0.2   # an 80% crash once invested
    d["BTC"] = d["BTC"].assign(close=c)
    admit(d, 599)
    for n in range(605, 640):
        store.update(head(d, n))
    daily = [(r["bar"], r["account"], r["balance"]) for r in store.ledger()]
    assert store.read()["ideas"][0]["status"] == "benched"
    monkeypatch.setenv("S33K3R_LAB_DIR", str(lab / "gap"))
    admit(d, 599)
    assert "Benched" in store.update(head(d, 639))["changed"][0]
    assert [(r["bar"], r["account"], r["balance"]) for r in store.ledger()] == daily
    store.update(head(d, 700))


def test_ordinary_losing_streak_stays_in_and_a_broken_strategy_goes():
    normal = np.random.default_rng(1).normal(.0006, .012, 1200)   # about 16% a year
    low = gate.expected_low(normal, 126)
    assert 0.65 < low < 0.92            # a 5% loss over half a year is normal
    assert gate.expected_low(normal, 252) < 1
    broken = np.exp(np.cumsum(np.random.default_rng(2).normal(-.003, .012, 252)))
    assert broken[-1] < gate.expected_low(normal, 252)


def test_challenger_needs_a_clear_win():
    rng = np.random.default_rng(4)
    a = np.exp(np.cumsum(rng.normal(0, .01, 126)))
    assert not gate.clearly_better(a, a)
    assert gate.clearly_better(a * np.exp(np.arange(126) * .002), a)
    wins = sum(gate.clearly_better(np.exp(np.cumsum(rng.normal(0, .01, 126))), np.exp(np.cumsum(rng.normal(0, .01, 126))))
               for _ in range(100))
    assert wins <= 22


def test_proven_is_a_high_bar():
    acc = lambda m, s, seed: np.exp(np.cumsum(np.random.default_rng(seed).normal(m, s, 253)))  # noqa: E731
    flat = np.ones(253)
    assert gate.proven_growth(acc(.004, .005, 1), flat, 1, 1) > 0
    assert gate.proven_growth(acc(.0003, .012, 1), flat, 1, 1) < 0
    up = acc(.004, .005, 1)
    assert gate.proven_growth(up, up, 1, 1) <= 0       # only as good as always holding: a rising market, not skill
    assert gate.proven_growth(up, flat, 3, 2) < gate.proven_growth(up, flat, 1, 1)


def test_rare_peeking_is_always_caught():
    d = bars(900)

    def month_end(x):   # trades once a month, one day before knowing it should
        c = x["BTC"]["close"]
        end = pd.Series(c.index.month, c.index) != pd.Series(c.index.month, c.index).shift(-1)
        return flat_weights(x, (c.shift(-1) > c).astype(float).where(end).ffill().fillna(0))

    def dodge(x):       # steps aside the day before a crash
        r = x["BTC"]["close"].pct_change().shift(-1)
        return flat_weights(x, np.where(r < -0.08, 0.0, 1.0))
    for seed in range(8):
        for f in (month_end, dodge):
            with pytest.raises(engine.IdeaError, match="looks ahead"):
                engine.check_no_lookahead(f, d, seed=seed)


def test_a_refused_request_becomes_a_hold_off(lab, monkeypatch):
    class Http:
        def get(self, url, params):
            return data.httpx.Response(418)
    with pytest.raises(data.BadData, match="418"):
        data._page(Http(), {})


def test_bad_prices_are_caught():
    d = bars(400)
    last = d["BTC"].index[-1]
    now, since = last + pd.Timedelta(hours=22), str(d["BTC"].index[-30].date())
    good = {a: float(d[a]["close"].iloc[-1]) for a in d}
    data.check(d, now, since, good)
    with pytest.raises(data.BadData, match="already closed"):
        data.check(d, now + pd.Timedelta(days=4), since, good)
    with pytest.raises(data.BadData, match="no price for"):
        data.check({a: x.drop(x.index[-5]) for a, x in d.items()}, now, since, good)
    with pytest.raises(data.BadData, match="Coinbase"):
        data.check(d, now, since, {**good, "BTC": good["BTC"] * 1.03})
    with pytest.raises(data.BadData, match="double-check"):
        data.check(d, now, since, {})


def test_expected_bar_skips_weekends_and_waits_for_the_close():
    e = lambda s: str(data.expected_bar(pd.Timestamp(s)).date())  # noqa: E731
    assert e("2026-12-28 20:59") == "2026-12-25"
    assert e("2026-12-28 21:00") == "2026-12-28"
    assert e("2026-12-27 23:00") == "2026-12-25"


def test_a_fault_is_remembered_and_clears_on_the_next_good_run(lab):
    d = bars(700)
    admit(d, 599)
    store.fault("prices are late")
    assert store.read()["fault"]["text"] == "prices are late"
    store.update(head(d, 605))
    assert store.read()["fault"] is None
    assert store.read()["events"][0]["text"] == "Held off: prices are late."


def test_page_shows_live_results_and_escapes_text(lab):
    d = bars(2000)
    admit(d, 1700)
    reg = store.read()
    i = reg["ideas"][0]
    i["name"], i["exam"] = "<b>Trend", {"worst_drop": -.25, "yearly": .16, "luck": .05, "passed": False, "through": i["after"]}
    store.write(reg)
    assert "test on past prices" in page.build(d)
    store.update(d)
    out = page.build(d)
    assert "Paper results since" in out and "<b>Trend" not in out and "&lt;b&gt;Trend" in out
    assert "__" not in out.split("<script>")[0].split("</style>")[1]


def test_premium_fills_days_the_monthly_files_lack(monkeypatch):
    hour = 3_600_000
    day = lambda t, v: [(int(pd.Timestamp(t).timestamp() * 1000) + h * hour, v) for h in range(24)]  # noqa: E731

    def files(http, kind, name):
        if kind == "daily":
            return day(name, 0.002)
        if name == "2020-03":
            return []                       # the current month has no monthly file yet
        return [r for t in pd.date_range(name, periods=pd.Period(name).days_in_month)
                if str(t.date()) != "2020-01-10" for r in day(t, 0.001)]
    monkeypatch.setattr(data, "_premium_file", files)
    p = data.premium(pd.Timestamp("2020-03-05 22:00"))
    assert p.index[-1] == pd.Timestamp("2020-03-05") and not p.loc["2020-01-31":].isna().any()
    assert p["2020-01-31"] == pytest.approx((29 * .001 + .002) / 30)   # Jan 1 to 30, Jan 10 from its daily file
    assert p["2020-03-05"] == pytest.approx((26 * .001 + 4 * .002) / 30)


def test_a_feed_with_a_gap_is_refused(monkeypatch):
    d = bars(100)
    x = pd.Series(0.001, d["BTC"].index)
    x.iloc[:20] = np.nan                    # before the feed began: fine
    monkeypatch.setitem(data.FEEDS, "premium", ("BTC", lambda now: x))
    assert "premium" in data.add_feeds(d, ["premium"], None)["BTC"]
    x.iloc[50] = np.nan
    with pytest.raises(data.BadData, match="premium feed is missing"):
        data.add_feeds(d, ["premium"], None)
