"""Multi-year accuracy test: Binance zip reading, window building, regimes and scoring (offline)."""
import io
import math
import random
import zipfile

from s33k3r.kalshi15 import __main__ as cli
from s33k3r.kalshi15 import accuracy as A


def _bars(n, start=1_700_000_100, drift=0.0, seed=1, p0=30000.0):
    rnd = random.Random(seed)
    t0 = start // 60 * 60
    out, p = [], p0
    for i in range(n):
        o = p
        p = p * math.exp(drift + rnd.gauss(0, 0.0008))
        out.append({"t": t0 + 60 * i, "o": o, "h": max(o, p) * 1.0002, "l": min(o, p) * 0.9998, "c": p, "v": 1.0})
    return out


def _zip(path, rows, micro=False):
    buf = io.StringIO()
    for b in rows:
        t = b["t"] * (1_000_000 if micro else 1000)
        buf.write(f"{t},{b['o']},{b['h']},{b['l']},{b['c']},1,{t + 59999},0,1,0,0,0\n")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(path.stem + ".csv", buf.getvalue())


def test_read_zip_handles_milli_and_microseconds(tmp_path):
    rows = _bars(5)
    _zip(tmp_path / "BTCUSDT-1m-2024-12.zip", rows)
    _zip(tmp_path / "BTCUSDT-1m-2025-01.zip", rows, micro=True)
    a = A.read_zip(tmp_path / "BTCUSDT-1m-2024-12.zip")
    b = A.read_zip(tmp_path / "BTCUSDT-1m-2025-01.zip")
    assert [r[0] for r in a] == [r[0] for r in b] == [x["t"] for x in rows]
    bars = A.load([tmp_path / "BTCUSDT-1m-2024-12.zip", tmp_path / "BTCUSDT-1m-2025-01.zip"])
    assert len(bars) == 5                      # duplicates dropped


def test_months_stop_at_last_finished_month():
    ms = A.months(2017, 2018, now=1_517_443_200)       # 2018-02-01
    assert ms[0] == (2017, 9) and ms[-1] == (2018, 1)


def test_regime_labels():
    ts = [i * 3600 for i in range(24 * 40)]
    up = [100 * (1.2 ** (i / (24 * 30))) for i in range(len(ts))]
    assert A.regime(ts, up, ts[-1] + 60) == "bull"
    down = [100 * (0.85 ** (i / (24 * 30))) for i in range(len(ts))]
    assert A.regime(ts, down, ts[-1] + 60) == "bear"
    crash = up[:-24] + [up[-25] * 0.85] * 24
    assert A.regime(ts, crash, ts[-1] + 60) == "crash"
    assert A.regime(ts[:100], up[:100], ts[99] + 60) == "unknown"


def test_evaluate_builds_windows_and_scores():
    bars = _bars(60 * 24 * 16)                         # 16 days: 12.5 days of HTF warm-up, then windows
    start, end = bars[0]["t"] + 13 * 86400, bars[-1]["t"]
    recs = A.evaluate(bars, start, end)
    assert recs
    wins = {r[0] for r in recs}
    assert all(w % 900 == 0 for w in wins)
    for r in recs[:50]:
        op, left, reg, p, side_yes, p123, res, price, strike, sigma = r
        assert left in A.CHECKPOINTS and 0 < p < 1 and res in (0, 1)
        assert side_yes == (price >= strike)
    rep = A.summarize(recs)
    o = rep["overall"]
    assert o["n"] == len(recs) and 0 < o["brier"] < 0.25
    assert 0.5 < o["side_right"] <= 1
    assert sum(c["n"] for c in rep["calibration"]) == len(recs)
    assert set(rep["by_minutes_left"]) == {"10", "5", "2"}
    assert rep["verdict"] and "accuracy only" in rep["verdict"][-1]
    assert "MULTI-YEAR ACCURACY" in A.render(rep)


def test_outcome_uses_last_minute_average_vs_strike():
    bars = _bars(60 * 24 * 14, seed=3)
    start = bars[0]["t"] + 13 * 86400
    recs = A.evaluate(bars, start, start + 3600)
    pos = {b["t"]: b for b in bars}
    for r in recs:
        strike = A._avg(pos[r[0] - 60])
        final = A._avg(pos[r[0] + 840])
        assert r[6] == (1 if final >= strike else 0)
        assert abs(r[8] - strike) < 1e-9


def test_sigma_scale_walk_forward():
    recs = []
    rnd = random.Random(0)
    for y in range(2018, 2024):
        t = int(A.time.mktime((y, 6, 1, 0, 0, 0, 0, 0, 0)))
        for i in range(400):
            price, strike = 100 + rnd.gauss(0, 0.3), 100.0
            res = 1 if price + rnd.gauss(0, 0.15) >= strike else 0
            recs.append((t + i * 900, 300, "sideways", 0.5, price >= strike, False, res, price, strike, 0.0005))
    sc = A.sigma_scale(recs)
    assert sc["test"] == "2021–2023" and sc["best"] in A.SCALES
    assert sc["test_best"] <= sc["test_now"] + 1e-9


def test_cli_accuracy_offline(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("S33K3R_BINANCE_DIR", str(tmp_path / "bn"))
    monkeypatch.setattr(A, "out_path", lambda: tmp_path / "accuracy.json")
    bars = _bars(60 * 24 * 60, start=1_704_067_200 - 40 * 86400, seed=5)   # Nov 22 2023 → Jan 21 2024
    (tmp_path / "bn").mkdir()
    by_month = {}
    for b in bars:
        g = A.time.gmtime(b["t"])
        by_month.setdefault((g.tm_year, g.tm_mon), []).append(b)
    for (y, m), rows in by_month.items():
        _zip(tmp_path / "bn" / A.fname(y, m), rows)
    monkeypatch.setattr(A, "download", lambda ms, dest=None, progress=None:
                        [tmp_path / "bn" / A.fname(y, m) for y, m in ms if (tmp_path / "bn" / A.fname(y, m)).exists()])
    assert cli.main(["accuracy", "--since", "2024", "--to", "2024", "--workers", "1"]) == 0
    out = capsys.readouterr().out
    assert "MULTI-YEAR ACCURACY" in out and "2024" in out
    assert A.saved(tmp_path / "accuracy.json")["checks"] > 0
