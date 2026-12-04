#!/usr/bin/env python3
"""End-to-end test against a running BenchDesk agent.

Creates a real bench through the API, waits for it, then checks that the site
answers, the settings switches work, "Open site" returns an auto-login link, and that
stop/start/delete clean up. Used by CI on a real Docker host; also runs against the
demo agent (--demo) to check the script itself.

    python scripts/e2e.py --version version-15 [--apps erpnext] [--agent http://localhost:8800]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

TIMEOUT_CREATE = 60 * 60


class Agent:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def call(self, method: str, path: str, body: dict | None = None, ok=(200, 201)):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "Origin": self.base})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            if e.code in ok:
                return json.loads(detail)
            raise SystemExit(f"{method} {path} -> {e.code}: {detail}") from None

    def raw(self, method: str, path: str, body: dict | None = None) -> int:
        """Just the HTTP status (for checks that expect an error)."""
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "Origin": self.base})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def wait_job(self, job_id: str, timeout: int) -> dict:
        start, last_step = time.time(), None
        while time.time() - start < timeout:
            job = self.call("GET", f"/api/jobs/{job_id}")
            step = job["steps"][min(job["current"], len(job["steps"]) - 1)]["name"]
            if step != last_step:
                print(f"  [{int(time.time() - start):>4}s] {step}", flush=True)
                last_step = step
            if job["status"] in ("done", "failed", "cancelled"):
                return job
            time.sleep(5)
        raise SystemExit(f"job {job_id} did not finish in {timeout}s")


def http_status(url: str, host: str | None = None) -> int:
    req = urllib.request.Request(url, headers={"Host": host} if host else {})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError:
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default="http://localhost:8800")
    ap.add_argument("--version", default="version-15")
    ap.add_argument("--apps", default="", help="comma-separated catalog apps, e.g. erpnext")
    ap.add_argument("--name", default=None)
    ap.add_argument("--demo", action="store_true", help="agent runs with BENCHDESK_DEMO=1")
    ap.add_argument("--keep", action="store_true", help="don't delete the bench at the end")
    args = ap.parse_args()

    agent = Agent(args.agent)
    name = args.name or f"e2e{args.version.split('-')[-1]}"
    site = f"{name}.localhost"
    apps = [a for a in args.apps.split(",") if a]
    failures: list[str] = []

    def check(cond: bool, what: str):
        print(("  ✓ " if cond else "  ✗ ") + what, flush=True)
        if not cond:
            failures.append(what)

    print("== health")
    health = agent.call("GET", "/api/health")
    check(health["docker"]["ok"], f"docker reachable ({health['docker'].get('version')})")
    checks = agent.call("GET", f"/api/preflight?frappe_version={args.version}")["checks"]
    for c in checks:
        print(f"    {c['status']:>4}  {c['label']}: {c['message']}")

    print(f"== create {name} ({args.version}, apps: {apps or 'frappe only'})")
    res = agent.call("POST", "/api/benches", {
        "name": name, "frappe_version": args.version, "apps": [{"name": a} for a in apps],
        "sites": [{"name": name, "apps": apps}], "force": True})
    job = agent.wait_job(res["job"]["id"], TIMEOUT_CREATE)
    check(job["status"] == "done", f"create job finished: {job['status']} {job.get('error') or ''}")
    if job["status"] != "done":
        return 1

    bench = agent.call("GET", f"/api/benches/{name}")
    port = bench["web_port"]
    check(bench["status"] == "running", f"bench status running (got {bench['status']})")
    check([s["name"] for s in bench["sites"]] == [site], "site recorded")
    check(bench["sites"][0]["apps"] == apps, f"apps on site: {bench['sites'][0]['apps']}")

    print("== site answers")
    if args.demo:
        print("  (demo: skipped real HTTP)")
    else:
        status = 0
        for _ in range(36):  # first start builds assets; allow 3 minutes
            status = http_status(f"http://127.0.0.1:{port}/api/method/ping", host=site)
            if status == 200:
                break
            time.sleep(5)
        check(status == 200, f"GET /api/method/ping via Host {site} -> {status}")
        check(http_status(f"http://127.0.0.1:{port}/login", host=site) == 200, "login page loads")
        for _ in range(12):
            if agent.call("GET", f"/api/benches/{name}")["web_up"]:
                break
            time.sleep(5)
        check(agent.call("GET", f"/api/benches/{name}")["web_up"], "agent sees web server up")

    print("== settings")
    st = agent.call("GET", f"/api/benches/{name}/sites/{site}/settings")
    check(st["values"].get("developer_mode") is True, "developer mode on by default")
    st = agent.call("POST", f"/api/benches/{name}/sites/{site}/settings", {"key": "server_script_enabled", "value": True})
    check(st["values"].get("server_script_enabled") is True, "server scripts switched on")
    st = agent.call("POST", f"/api/benches/{name}/sites/{site}/settings", {"key": "maintenance_mode", "value": True})
    check(st["values"].get("maintenance_mode") is True, "maintenance on")
    st = agent.call("POST", f"/api/benches/{name}/sites/{site}/settings", {"key": "maintenance_mode", "value": False})
    check(st["values"].get("maintenance_mode") is False, "maintenance off")
    st = agent.call("POST", f"/api/benches/{name}/sites/{site}/settings", {"key": "scheduler", "value": False})
    check(st["values"].get("scheduler") is False, "scheduler off")

    print("== faster MariaDB settings")
    create_log = "\n".join(agent.call("GET", f"/api/jobs/{res['job']['id']}/log")["lines"])
    check(args.demo or "MariaDB tuned for development" in create_log, "MariaDB speed settings applied")

    print("== backup, then restore it as a slim copy")
    job = agent.wait_job(agent.call("POST", f"/api/benches/{name}/sites/{site}/backup")["id"], 900)
    check(job["status"] == "done", "backup taken")
    sets = agent.call("GET", f"/api/benches/{name}/sites/{site}/backups")["backups"]
    check(bool(sets) and "database" in sets[0]["files"], f"backup listed ({len(sets)})")
    if sets:
        recommended = [t["table"] for t in agent.call("GET", "/api/slim-tables")["tables"] if t["recommended"]]
        job = agent.wait_job(agent.call("POST", f"/api/benches/{name}/sites/{site}/restore", {
            "backup_id": sets[0]["id"], "skip_tables": recommended, "admin_password": "admin"})["id"], 1800)
        log = "\n".join(agent.call("GET", f"/api/jobs/{job['id']}/log")["lines"])
        check(job["status"] == "done", f"slim restore finished: {job['status']} {job.get('error') or ''}")
        check(args.demo or "Dropped rows of" in log, "slim copy made (sqlcut report in log)")
        if not args.demo:
            status = 0
            for _ in range(24):
                status = http_status(f"http://127.0.0.1:{port}/api/method/ping", host=site)
                if status == 200:
                    break
                time.sleep(5)
            check(status == 200, f"site answers after slim restore -> {status}")
        if job["status"] != "done":
            print("\n".join(log.splitlines()[-60:]))

    print("== server-side --exclude backup restores (migrate recreates the left-out tables)")
    job = agent.wait_job(agent.call("POST", f"/api/benches/{name}/command", {
        "command": f'bench --site {site} backup --exclude "Version,Error Log"'})["id"], 900)
    check(job["status"] == "done", "backup with --exclude taken")
    sets = agent.call("GET", f"/api/benches/{name}/sites/{site}/backups")["backups"]
    if sets:
        job = agent.wait_job(agent.call("POST", f"/api/benches/{name}/sites/{site}/restore", {
            "backup_id": sets[0]["id"], "with_files": False, "migrate": True})["id"], 1800)
        check(job["status"] == "done", f"restore of --exclude backup: {job['status']} {job.get('error') or ''}")
        job = agent.wait_job(agent.call("POST", f"/api/benches/{name}/command", {
            "command": f"bench --site {site} execute frappe.db.table_exists --args \"['Version']\""})["id"], 300)
        log = "\n".join(agent.call("GET", f"/api/jobs/{job['id']}/log", None)["lines"][-15:])
        check(args.demo or "true" in log.lower(), "tabVersion exists again after migrate")
        if not args.demo and "true" not in log.lower():
            print(log)

    print("== open site")
    op = agent.call("POST", f"/api/benches/{name}/sites/{site}/open", {"to": "/app"})
    check(op["auto_login"], f"auto-login session created ({op.get('note') or 'ok'})")
    if not args.demo and op["auto_login"]:
        helper = http_status(f"http://127.0.0.1:{port}/assets/benchdesk-open.html", host=site)
        check(helper == 200, f"helper page served -> {helper}")
        sid = op["url"].split("sid=")[1]
        who = http_status(f"http://127.0.0.1:{port}/api/method/frappe.auth.get_logged_user?sid={sid}", host=site)
        check(who == 200, f"one-time session is logged in -> {who}")
        anon = http_status(f"http://127.0.0.1:{port}/api/method/frappe.auth.get_logged_user", host=site)
        check(anon in (401, 403), f"without it you are a guest -> {anon}")

    print("== apps: git status, branches, safe update")
    st = agent.call("GET", f"/api/benches/{name}/apps/status")["apps"]
    fr = next((a for a in st if a["name"] == "frappe"), {})
    check(fr.get("git") and fr.get("branch") == args.version, f"frappe on {fr.get('branch')} at {fr.get('commit')}")
    check(fr.get("sites") == [site], f"frappe used by {fr.get('sites')}")
    br = agent.call("POST", f"/api/benches/{name}/apps/frappe/branches", {})["branches"]
    check(args.version in br, f"remote branches listed ({len(br)})")
    job = agent.wait_job(agent.call("POST", f"/api/benches/{name}/apps/update", {"apps": []})["id"], 2400)
    log = "\n".join(agent.call("GET", f"/api/jobs/{job['id']}/log")["lines"])
    check(job["status"] == "done", f"update all apps: {job['status']} {job.get('error') or ''}")
    check(args.demo or "BENCHDESK_RESULT frappe" in log, "frappe checked for updates")
    if not args.demo:
        status = 0
        for _ in range(36):
            status = http_status(f"http://127.0.0.1:{port}/api/method/ping", host=site)
            if status == 200:
                break
            time.sleep(5)
        check(status == 200, f"site answers after update + restart -> {status}")
    bad = agent.raw("POST", f"/api/benches/{name}/apps/frappe/switch-branch", {"branch": "x; rm -rf /"})
    check(bad == 422, f"bad branch name refused -> {bad}")
    bad = agent.raw("DELETE", f"/api/benches/{name}/apps/frappe")
    check(bad == 422, f"frappe can't be removed -> {bad}")

    print("== stop / start")
    job = agent.wait_job(agent.call("POST", f"/api/benches/{name}/stop")["id"], 300)
    check(job["status"] == "done" and agent.call("GET", f"/api/benches/{name}")["status"] == "stopped", "stopped")
    job = agent.wait_job(agent.call("POST", f"/api/benches/{name}/start")["id"], 600)
    check(job["status"] == "done", f"started again ({job.get('error') or 'ok'})")

    if not args.keep:
        print("== delete")
        job = agent.wait_job(agent.call("DELETE", f"/api/benches/{name}")["id"], 600)
        check(job["status"] == "done", "delete job finished")
        benches = [b["name"] for b in agent.call("GET", "/api/benches")]
        check(name not in benches, "bench removed")

    print()
    if failures:
        print(f"FAILED: {len(failures)} check(s)")
        for f in failures:
            print("  -", f)
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
