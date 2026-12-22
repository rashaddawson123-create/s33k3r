from datetime import datetime

import pytest

from s33k3r.kalshi15 import news, settings
from s33k3r.kalshi15.__main__ import main

ET = news.ET


@pytest.fixture(autouse=True)
def tmpdir_journal(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path))
    return tmp_path


def win(y, mo, d, h, mi):
    o = datetime(y, mo, d, h, mi, tzinfo=ET).timestamp()
    return o, o + 900


def test_830_release_windows_on_weekdays_only():
    assert "8:30" in news.scheduled(*win(2026, 12, 18, 8, 15))         # Friday 8:15–8:30
    assert news.scheduled(*win(2026, 12, 18, 8, 30))                    # 8:30–8:45
    assert news.scheduled(*win(2026, 12, 18, 8, 45)) is None
    assert news.scheduled(*win(2026, 12, 19, 8, 15)) is None            # Saturday


def test_fomc_days_and_added_events(tmp_path):
    assert "FOMC" in news.scheduled(*win(2026, 12, 9, 14, 15))
    assert news.scheduled(*win(2026, 12, 10, 14, 15)) is None
    assert "FOMC" in news.scheduled(*win(2027, 1, 27, 14, 0)) and "FOMC" in news.scheduled(*win(2027, 11, 17, 14, 0))
    assert news.scheduled(*win(2027, 10, 27, 14, 0)) is None            # strategy meeting, no rate decision
    (tmp_path / "news_days.csv").write_text("# date time label\n2028-01-26 14:00 FOMC\nbad line\n")
    ev = news.extra_events()
    assert len(ev) == 1 and "FOMC at 14:00" in news.scheduled(*win(2028, 1, 26, 14, 30), ev)
    assert news.scheduled(*win(2028, 1, 26, 15, 0), ev) is None


def test_volatility_jump():
    calm = [{"t": i * 60, "o": 100, "h": 100.5, "l": 99.5, "c": 100} for i in range(120)]
    assert news.jump(calm) is None
    wild = calm[:-15] + [{"t": 0, "o": 100, "h": 104, "l": 96, "c": 100} for _ in range(15)]
    assert "volatility jump" in news.jump(wild)


def test_blend_and_settings():
    assert settings.blend(0.8, 0.6, 1.0) == 0.8 and settings.blend(0.8, None, 0.5) == 0.8
    mid = settings.blend(0.8, 0.6, 0.5)
    assert 0.6 < mid < 0.8
    assert settings.load() == {"engine_weight": 1.0, "min_edge": 0.03}
    with pytest.raises(ValueError):
        settings.save({"engine_weight": 0})
    with pytest.raises(ValueError):
        settings.save({"min_edge": 0.5})
    assert main(["settings", "--engine-weight", "0.5", "--min-edge", "4"]) == 0
    assert settings.evaluate_kwargs() == {"engine_weight": 0.5, "min_edge": 0.04}
