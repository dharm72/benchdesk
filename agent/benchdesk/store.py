"""Tiny SQLite store for benches, jobs and settings (JSON documents)."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "logs").mkdir(exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.data_dir / "benchdesk.db", check_same_thread=False)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS benches (name TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, bench TEXT, created REAL, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """
        )
        self._db.commit()
        try:  # holds the MariaDB root password: owner-only
            (self.data_dir / "benchdesk.db").chmod(0o600)
        except OSError:
            pass

    # ----------------------------------------------------------------- settings
    def setting(self, key: str, default_factory=None) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            if row:
                return row[0]
            if default_factory is None:
                return None
            value = default_factory()
            self._db.execute("INSERT INTO settings VALUES (?, ?)", (key, value))
            self._db.commit()
            return value

    def set_setting(self, key: str, value: str | None) -> None:
        """Save a setting; None removes it."""
        with self._lock:
            if value is None:
                self._db.execute("DELETE FROM settings WHERE key=?", (key,))
            else:
                self._db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))
            self._db.commit()

    def github_token(self) -> str | None:
        return self.setting("github_token")

    def github_account(self) -> dict | None:
        raw = self.setting("github_account")
        return json.loads(raw) if raw else None

    # Custom apps the user saved once, offered on every new bench like the catalog's.
    # {name, title, repo, private, requires, branches: {frappe_version: branch}}; no tokens
    # (private ones use the connected GitHub account).
    def custom_apps(self) -> list[dict]:
        raw = self.setting("custom_apps")
        return json.loads(raw) if raw else []

    def save_custom_app(self, app: dict, frappe_version: str | None = None, branch: str | None = None) -> dict:
        apps = self.custom_apps()
        old = next((a for a in apps if a["name"] == app["name"]), None)
        branches = dict((old or {}).get("branches", {}))
        if frappe_version and branch:
            branches[frappe_version] = branch
        new = {**(old or {}), **app, "branches": branches}
        new.setdefault("added", time.time())
        apps = [a for a in apps if a["name"] != app["name"]] + [new]
        self.set_setting("custom_apps", json.dumps(sorted(apps, key=lambda a: a["name"])))
        return new

    def remember_custom_branch(self, name: str, frappe_version: str, branch: str) -> None:
        """A saved app used on a bench: remember the branch picked for that Frappe version."""
        saved = next((a for a in self.custom_apps() if a["name"] == name), None)
        if saved and branch and saved.get("branches", {}).get(frappe_version) != branch:
            self.save_custom_app({"name": name}, frappe_version, branch)

    def remove_custom_app(self, name: str) -> bool:
        apps = self.custom_apps()
        kept = [a for a in apps if a["name"] != name]
        self.set_setting("custom_apps", json.dumps(kept))
        return len(kept) != len(apps)

    def db_root_password(self) -> str:
        return self.setting("db_root_password", lambda: secrets.token_urlsafe(18))

    # ----------------------------------------------------------------- benches
    def list_benches(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT data FROM benches ORDER BY name").fetchall()
        return [json.loads(r[0]) for r in rows]

    def get_bench(self, name: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT data FROM benches WHERE name=?", (name,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_bench(self, bench: dict) -> dict:
        bench["updated"] = time.time()
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO benches VALUES (?, ?)",
                             (bench["name"], json.dumps(bench)))
            self._db.commit()
        return bench

    def update_bench(self, name: str, fn) -> dict | None:
        bench = self.get_bench(name)
        if bench is None:
            return None
        fn(bench)
        return self.save_bench(bench)

    def delete_bench(self, name: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM benches WHERE name=?", (name,))
            self._db.commit()

    def used_ports(self) -> set[int]:
        ports: set[int] = set()
        for b in self.list_benches():
            ports.update({b.get("web_port"), b.get("socketio_port")})
        ports.discard(None)
        return ports

    def allocate_ports(self, extra_used: set[int] | None = None) -> tuple[int, int]:
        used = self.used_ports() | (extra_used or set())
        offset = 1
        while (8000 + offset) in used or (9000 + offset) in used:
            offset += 1
        return 8000 + offset, 9000 + offset

    # ----------------------------------------------------------------- jobs
    def save_job(self, job: dict) -> dict:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO jobs VALUES (?, ?, ?, ?)",
                             (job["id"], job.get("bench"), job["created"], json.dumps(job)))
            self._db.commit()
        return job

    def get_job(self, job_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def list_jobs(self, bench: str | None = None, limit: int = 50) -> list[dict]:
        with self._lock:
            if bench:
                rows = self._db.execute(
                    "SELECT data FROM jobs WHERE bench=? ORDER BY created DESC LIMIT ?",
                    (bench, limit)).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT data FROM jobs ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def log_path(self, job_id: str) -> Path:
        return self.data_dir / "logs" / f"{job_id}.log"
