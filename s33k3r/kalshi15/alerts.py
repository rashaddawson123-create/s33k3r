"""Phone alerts: when recording stops (recording.py), and when a window hits 4/4 (BUY YES or BUY NO).
Paper only: a 4/4 alert is a nudge to look at the dashboard, never an order.

Channel: ntfy (https://ntfy.sh), free, no account. Install the ntfy app on the phone, subscribe to a topic
name, and the bot posts to that topic. Anyone who knows the topic name can read it, so `setup` makes a
random one.

    python -m s33k3r.kalshi15 alerts --setup      # make a private topic name and save it
    python -m s33k3r.kalshi15 alerts --setup --recording-only     # no 4/4 alerts
    python -m s33k3r.kalshi15 alerts --test       # send a test notification
    python -m s33k3r.kalshi15 alerts --off        # stop alerts

At most one 4/4 alert per window. Simulated checks never alert. Settings live in data/spot/alerts.json
(or set S33K3R_NTFY_TOPIC / S33K3R_NTFY_SERVER).
"""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

import httpx

from ..spot import journal

DEFAULT_SERVER = "https://ntfy.sh"


def _path(path: Path | None = None) -> Path:
    return (path or journal.folder()) / "alerts.json"


def settings(path: Path | None = None) -> dict:
    p = _path(path)
    s = json.loads(p.read_text()) if p.exists() else {}
    topic = os.environ.get("S33K3R_NTFY_TOPIC") or s.get("topic") or ""
    server = (os.environ.get("S33K3R_NTFY_SERVER") or s.get("server") or DEFAULT_SERVER).rstrip("/")
    on = bool(topic) and s.get("on", True)
    return {"topic": topic, "server": server, "on": on, "buys": on and s.get("buys", True), "recording": on,
            "last": s.get("last", "")}


def _save(s: dict, path: Path | None = None) -> None:
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(s, indent=2))


def _raw(path: Path | None = None) -> dict:
    p = _path(path)
    return json.loads(p.read_text()) if p.exists() else {}


def setup(topic: str | None = None, server: str | None = None, path: Path | None = None, buys: bool = True) -> dict:
    topic = (topic or f"s33k3r-{secrets.token_hex(6)}").strip()
    if not topic.replace("-", "").replace("_", "").isalnum() or len(topic) > 64:
        raise ValueError("topic may use letters, numbers, - and _ only (max 64)")
    s = {**_raw(path), "topic": topic, "server": (server or DEFAULT_SERVER).rstrip("/"), "on": True, "buys": buys}
    _save(s, path)
    return settings(path)


def turn_off(path: Path | None = None) -> None:
    _save({**_raw(path), "on": False}, path)


async def send(title: str, message: str, priority: str = "high", tags: str = "chart_with_upwards_trend",
               http: httpx.AsyncClient | None = None, path: Path | None = None, sequence: str = "",
               delay_secs: int = 0) -> bool:
    """`delay_secs`: ntfy holds the message that long. A held message is replaced by the next one with its `sequence`."""
    s = settings(path)
    if not s["topic"]:
        return False
    extra = {**({"X-Sequence-ID": sequence} if sequence else {}), **({"Delay": f"{delay_secs}s"} if delay_secs else {})}
    own = http is None
    http = http or httpx.AsyncClient(timeout=10)
    try:
        r = await http.post(f"{s['server']}/{s['topic']}", content=message.encode(),
                            headers={"Title": title.encode("ascii", "ignore").decode() or "S33K3R",
                                     "Priority": priority, "Tags": tags, **extra})
        return r.status_code < 300
    finally:
        if own:
            await http.aclose()


async def withdraw(sequence: str, http: httpx.AsyncClient | None = None, path: Path | None = None) -> bool:
    """Delete a held message before ntfy delivers it."""
    s = settings(path)
    if not s["topic"]:
        return True
    own = http is None
    http = http or httpx.AsyncClient(timeout=10)
    try:
        return (await http.delete(f"{s['server']}/{s['topic']}/{sequence}")).status_code < 300
    finally:
        if own:
            await http.aclose()


def message(v) -> tuple[str, str]:
    p = v.plan
    side = p["side"].upper()
    closes = time.strftime("%H:%M", time.localtime(p["close_ts"]))
    from .research import edge_status
    proven = edge_status()["proven"]
    title = f"S33K3R 4/4: {v.call}" + ("" if proven else " (unproven edge)")
    body = (f"{p['contracts']} x {side} @ {round(p['price'] * 100)}c on {p['ticker']} · cost ${p['cost']:.2f} (max loss) · "
            f"engine {p['prob_win']:.0%} vs {round(p['price'] * 100)}c, edge +{p['edge'] * 100:.1f}c · window closes {closes} "
            f"({p['secs_left'] / 60:.1f} min left at the check). "
            + ("" if proven else "The backtest hasn't shown these rules beat Kalshi on unseen days: practice only. ")
            + "PAPER ticket only: open the dashboard and re-check before "
            "you record it. No chasing if it's gone.")
    return title, body


async def notify_buy(v, sim: bool = False, http: httpx.AsyncClient | None = None, path: Path | None = None) -> bool:
    """Send one alert per window when the verdict is a live 4/4 BUY. Returns True if one was sent."""
    s = settings(path)
    if sim or not s["buys"] or not v.call.startswith("BUY") or v.score != 4 or not v.plan:
        return False
    key = f"{v.plan['ticker']}:{v.plan['side']}"
    if s["last"] == key:
        return False
    title, body = message(v)
    try:
        ok = await send(title, body, http=http, path=path)
    except httpx.HTTPError:
        return False
    if ok:
        _save({**_raw(path), "last": key}, path)
    return ok
