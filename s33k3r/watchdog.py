"""Is the bot still recording? Tells an outside service every minute, and that service messages you when it goes quiet.

A bot that has crashed, or a laptop that's asleep, can't send its own alert. So this works the other way round: the bot
checks in only while everything is being recorded, and healthchecks.io (free, or anything that works the same way) alerts
you when the check-ins stop. Set HEARTBEAT_URL in .env, one address per computer. Extra coins use HEARTBEAT_URL_ETH and
so on: if they shared one address, a healthy bot would hide a broken one.

Only "ok" or the name of what stopped is sent. No prices, no account, no keys. The address is a secret: it's never shown
on the dashboard or in an error.
"""
from __future__ import annotations

import os
import sqlite3
import time

from . import config

LIMITS = {"prices": 120, "Kalshi": 120, "trade flow": 180}       # seconds without news before it counts as stopped
GRACE = 180                                                      # let everything start up first
GAP = 300                                                        # a hole in the recordings longer than this is a gap


def url() -> str | None:
    name = "HEARTBEAT_URL" if config.COIN == "btc" else f"HEARTBEAT_URL_{config.COIN.upper()}"
    u = os.environ.get(name, "").strip()
    return u if u.startswith("https://") else None


def problems(seen: dict[str, float], now: float, started: float) -> list[str]:
    """What has stopped. `seen` holds when each feed last answered (0 = never)."""
    if now - started < GRACE:
        return []
    return [k for k, limit in LIMITS.items() if now - max(seen.get(k) or 0, started) > limit]


async def check_in(http, address: str, bad: list[str]) -> bool:
    """Healthy: check in. Not healthy: say what stopped where that's supported, otherwise stay quiet so the alert fires."""
    try:
        if not bad:
            r = await http.post(address, content="ok")
        elif address.startswith("https://hc-ping.com/"):
            r = await http.post(address.rstrip("/") + "/fail", content="Stopped: " + ", ".join(bad))
        else:
            return True
        return r.status_code < 300
    except Exception:  # noqa: BLE001  the text of the error could contain the secret address
        return False


def missed(path, now: float | None = None, days: int = 7) -> dict:
    """Holes in the recordings over the last week. Only counts from the first recording on."""
    now = now or time.time()
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        rows = db.execute("SELECT ts - prev FROM (SELECT ts, LAG(ts) OVER (ORDER BY ts) AS prev FROM ticks "
                          "WHERE ts >= ?) WHERE ts - prev > ?", [now - days * 86400, GAP]).fetchall()
        # a hole that began before the week started
        first = db.execute("SELECT MIN(ts) FROM ticks WHERE ts >= ?", [now - days * 86400]).fetchone()[0]
        before = db.execute("SELECT 1 FROM ticks WHERE ts < ? LIMIT 1", [now - days * 86400]).fetchone()
    finally:
        db.close()
    holes = [r[0] for r in rows]
    if first and before and first - (now - days * 86400) > GAP:
        holes.append(first - (now - days * 86400))
    return {"hours": sum(holes) / 3600, "times": len(holes), "days": days}
