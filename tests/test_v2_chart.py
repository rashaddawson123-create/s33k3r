"""The v2 page shows the recorder's own Live chart in a frame (static/panel.js)."""
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "s33k3r" / "static"


def test_v2_shows_the_recorders_own_chart():
    v2, rec, panel = ((STATIC / f).read_text() for f in ("kalshi.html", "app.html", "panel.js"))
    assert "/?panel=chart" in v2 and 'src="/static/panel.js"' in rec
    assert 'get("panel") !== "chart") return' in panel          # the normal recorder page is left alone
    for name in ('class="card chartcard"', 'id="staleBar"', 'href="#charts"'):
        assert name in rec                                      # what panel.js picks out of the page
