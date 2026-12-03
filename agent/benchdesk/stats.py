"""Turning raw Docker / ps output into the numbers the dashboard shows.

Pure functions, so they are tested without Docker."""

from __future__ import annotations

import re
from datetime import datetime, timezone

# Frappe processes started by `bench start` (Procfile), as seen in `ps -eo args`.
PROCESSES: list[tuple[str, str, re.Pattern]] = [
    ("web", "Web server", re.compile(r"bench_helper frappe serve|frappe serve|gunicorn")),
    ("socketio", "Realtime (socket.io)", re.compile(r"socketio\.js")),
    ("worker", "Background worker", re.compile(r"bench_helper frappe worker|frappe worker|\brq:worker")),
    ("schedule", "Scheduler", re.compile(r"bench_helper frappe schedule|frappe schedule")),
    ("watch", "Asset watcher", re.compile(r"bench_helper frappe watch|frappe watch|esbuild.*--watch|build\.js.*--watch")),
]


def parse_processes(ps_output: str | None) -> dict[str, bool]:
    lines = [ln for ln in (ps_output or "").splitlines() if "ps -eo" not in ln]
    return {key: any(rx.search(ln) for ln in lines) for key, _label, rx in PROCESSES}


def process_labels() -> dict[str, str]:
    return {key: label for key, label, _rx in PROCESSES}


def cpu_percent(stats: dict) -> float:
    """Same formula as `docker stats`."""
    try:
        cpu = stats["cpu_stats"]
        pre = stats["precpu_stats"]
        cpu_delta = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"]["total_usage"]
        sys_delta = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
        online = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or []) or 1
        if cpu_delta > 0 and sys_delta > 0:
            return round(cpu_delta / sys_delta * online * 100, 1)
    except (KeyError, TypeError):
        pass
    return 0.0


def memory_used(stats: dict) -> int:
    """Same as `docker stats`: usage minus reclaimable page cache."""
    mem = stats.get("memory_stats") or {}
    usage = mem.get("usage") or 0
    detail = mem.get("stats") or {}
    cache = detail.get("inactive_file", detail.get("total_inactive_file", 0)) or 0
    return max(0, usage - cache)


def uptime_seconds(started_at: str | None, now: datetime | None = None) -> int | None:
    if not started_at or started_at.startswith("0001-"):
        return None
    try:
        ts = started_at.rstrip("Z")
        if "." in ts:  # Docker gives nanoseconds; Python takes microseconds
            head, frac = ts.split(".", 1)
            ts = f"{head}.{frac[:6]}"
        started = datetime.fromisoformat(ts).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    now = now or datetime.now(timezone.utc)
    return max(0, int((now - started).total_seconds()))
