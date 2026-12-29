import random

import pytest

from s33k3r import levels as lv
from s33k3r.store import Store


def bars_from(closes, wick=2.0, t0=0):
    return [{"t": t0 + i * 60, "o": c, "h": c + wick, "l": c - wick, "c": c, "v": 1.0} for i, c in enumerate(closes)]


def zigzag(lo=100_000, hi=100_100, legs=6, n=10):
    """Bounces between lo and hi: support at lo, resistance at hi."""
    out = []
    for k in range(legs):
        a, b = (lo, hi) if k % 2 == 0 else (hi, lo)
        out += [a + (b - a) * j / n for j in range(n)]
    return out + [(lo + hi) / 2] * 2


def test_finds_the_range_edges():
    out = lv.find_levels(bars_from(zigzag()), 100_050)
    r = next(x for x in out if x["name"] == "R1")
    s = next(x for x in out if x["name"] == "S1")
    assert r["price"] == pytest.approx(100_102, abs=3) and r["touches"] >= 2 and r["kind"] == "level"
    assert s["price"] == pytest.approx(99_998, abs=3) and s["touches"] >= 2
    assert [x["price"] for x in out] == sorted((x["price"] for x in out), reverse=True)


def test_broken_resistance_becomes_support():
    out = lv.find_levels(bars_from(zigzag()), 100_200)
    assert any(x["side"] == "support" and abs(x["price"] - 100_102) < 3 for x in out)


def test_never_uses_unfinished_or_unconfirmed_bars():
    base = bars_from(zigzag())
    spike = {"t": 1e6, "o": 1, "h": 500_000, "l": 1, "c": 1, "v": 1}
    assert lv.find_levels(base + [spike], 100_050) == lv.find_levels(base + [dict(base[-1])], 100_050)
    # a brand-new high is not a swing until `wing` calmer bars follow it
    rising = bars_from([100 + i for i in range(20)])
    assert not [s for s in lv.swings(rising) if s[0] > 20 - 1 - 4]


def test_turns_close_together_count_once():
    closes = [100.0] * 6 + [150, 149, 150] + [100.0] * 10
    out = lv.find_levels(bars_from(closes, wick=1), 120)
    top = next(x for x in out if x["side"] == "resistance")
    assert top["touches"] == 1 and top["kind"] == "extreme"       # one visit is not a tested level


def test_side_without_a_level_falls_back_to_the_range_edge():
    out = lv.find_levels(bars_from([100 + i for i in range(40)]), 120)
    assert {x["kind"] for x in out} == {"extreme"}
    assert next(x for x in out if x["side"] == "resistance")["price"] == 100 + 38 + 2


def test_no_data_flat_market_and_no_price():
    assert lv.find_levels([], 100) == []
    assert lv.find_levels(bars_from([100] * 50), None) == []
    flat = lv.find_levels(bars_from([100] * 50, wick=0), 100)
    assert flat == []                                             # nothing turned, nothing drawn


def test_random_walks_always_give_sane_levels():
    rng = random.Random(7)
    for _ in range(100):
        px, cs = 92_000.0, []
        for _ in range(300):
            px += rng.gauss(0, 25)
            cs.append(px)
        out = lv.find_levels(bars_from(cs, wick=10), px)
        assert len(out) <= 4
        assert sum(x["testing"] for x in out) <= 1                # zones never overlap
        real = sorted(x["price"] for x in out if x["kind"] == "level")
        assert all(b - a >= 20 for a, b in zip(real, real[1:]))
        for x in out:
            assert x["low"] <= x["price"] <= x["high"]
            assert (x["price"] > px) == (x["side"] == "resistance")
            assert x["touches"] >= (2 if x["kind"] == "level" else 1)


def test_shift_moves_the_whole_zone():
    a = lv.find_levels(bars_from(zigzag()), 100_050)
    b = lv.shift(a, 12.5)
    assert all(y[k] - x[k] == pytest.approx(12.5) for x, y in zip(a, b) for k in ("price", "low", "high"))


def test_odds_line_takes_last_value_per_step(tmp_path):
    st = Store(tmp_path / "t.db")
    blank = dict.fromkeys(("secs_left", "btc", "strike", "sigma", "p_fair", "yes_bid", "yes_ask", "no_bid", "no_ask",
                           "yes_ask_size", "no_ask_size", "edge_yes", "edge_no", "signal"))
    for ts, bid in ((100, .40), (103, .50), (106, .60)):
        st.add_tick({**blank, "ts": ts, "ticker": "T", "yes_bid": bid, "yes_ask": bid + .02, "p_fair": .55})
    st.add_tick({**blank, "ts": 111, "ticker": "T", "p_fair": .7})          # no quote: a gap, not a made-up price
    out = st.odds_line(0, 5)
    assert [o["time"] for o in out] == [100, 105, 110]
    assert out[0]["mid"] == pytest.approx(.51) and out[2]["mid"] is None and out[2]["p"] == .7
