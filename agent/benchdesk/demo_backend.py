"""Demo backend: pretends to be Docker so the UI can be tried without it.

    BENCHDESK_DEMO=1 BENCHDESK_DATA=./demo-data python -m benchdesk.main
"""

from __future__ import annotations

import random
import time

from . import plans


class DemoBackend:
    def __init__(self, speed: float = 1.0):
        self.speed = speed
        self.state: dict[str, str] = {}

    def _sleep(self, s: float) -> None:
        time.sleep(s * self.speed)

    def ping(self):
        return {"ok": True, "version": "demo", "os": "demo", "arch": "demo"}

    def system_info(self):
        return {"ok": True, "version": "demo", "mem_total": 8 * 1024 ** 3, "cpus": 4, "arch": "x86_64",
                "os": "demo", "images": {"frappe/bench": True, "mariadb:10.6": True, "mariadb:11.8": False}}

    def bench_stats(self, bench):
        if self.state.get(plans.bench_container(bench)) != "running":
            return {"running": False}
        return {"running": True, "cpu": round(random.uniform(2, 35), 1),
                "mem": int(random.uniform(1.1, 1.9) * 1024 ** 3), "uptime": random.randint(300, 20000),
                "processes": {"web": True, "socketio": True, "worker": True, "schedule": True,
                              "watch": random.random() > 0.2}}

    def volume_sizes(self, max_age=120):
        return {plans.bench_volume(n.removeprefix("benchdesk-")): int(4.2 * 1024 ** 3)
                for n in self.state if n.startswith("benchdesk-")}

    def container_state(self, name):
        return self.state.get(name, "missing")

    def http_ok(self, host, port):
        return self.state.get(host) == "running"

    def ensure_network(self, log):
        log("Network benchdesk-net ready")

    def ensure_mariadb(self, version, pw, log):
        log(f"MariaDB {version} is ready")
        self._sleep(0.5)

    def ensure_bench_containers(self, bench, log):
        if bench.get("image"):
            log(f"Using ready-made bench {bench['image']}")
        log(f"Bench container on :{bench['web_port']} ready")
        self.state[plans.bench_container(bench["name"])] = "running"
        self.state["_version:" + plans.bench_container(bench["name"])] = bench.get("frappe_version", "version-15")
        self._sleep(0.5)

    def start_existing_containers(self, bench, log):
        self.state[plans.bench_container(bench)] = "running"

    def stop_bench_containers(self, bench, log):
        self.state[plans.bench_container(bench)] = "exited"
        log("Stopped")

    def remove_bench(self, bench, log):
        self.state.pop(plans.bench_container(bench), None)

    def exec_stream(self, container, script, user, log, env=None, pidfile=None):
        first = next((line for line in script.splitlines()
                      if line and not line.startswith(("set ", "source ", "cd ", "if ", "  ", "fi"))), "")
        log(f"$ {first[:100]}")
        for i in range(random.randint(4, 10)):
            if self.state.pop("_cancel", False):
                log("Terminated")
                return 143
            log(f"  ... working ({i + 1})")
            self._sleep(0.25)
        if "bench start" in script:
            self.state[container] = "running"
        return 0

    def cancel_exec(self, container, pidfile):
        self.state["_cancel"] = True

    def put_tar(self, container, dest, tar_path, log):
        import os as _os
        log(f"Copying {_os.path.getsize(tar_path) / 1024 ** 2:.1f} MB into the bench...")
        self._sleep(0.5)
        log("Copied")

    def stream_file(self, container, path):
        data = (b"-- demo backup file: " + path.encode() + b"\n") * 200
        return len(data), iter([data])

    def exec_output(self, container, script, user="frappe"):
        import json
        if "private/backups" in script and "os.listdir" in script:
            import time as _t
            now = _t.time()
            site = script.split("/sites/")[1].split("/")[0]
            pre = site.replace(".", "_")
            files = []
            for i, ago in enumerate((3600, 86400 * 2)):
                stamp = _t.strftime("%Y%m%d_%H%M%S", _t.localtime(now - ago))
                files += [{"name": f"{stamp}-{pre}-database.sql.gz", "size": 48_000_000 - i * 1_000_000, "mtime": now - ago},
                          {"name": f"{stamp}-{pre}-files.tar", "size": 120_000_000, "mtime": now - ago},
                          {"name": f"{stamp}-{pre}-private-files.tar", "size": 35_000_000, "mtime": now - ago}]
            return 0, "BENCHDESK_JSON " + json.dumps(files)
        if "APPS_JSON" in script:
            import time as _t
            names = ["frappe", "erpnext", "hrms", "my_custom_app"]
            ver = self.state.get("_version:" + container, "version-15")
            apps = []
            for i, n in enumerate(names):
                apps.append({"name": n, "git": True, "branch": "develop" if n == "my_custom_app" else ver,
                             "detached": False, "commit": f"a1b2c3{i}", "subject": "fix: something useful",
                             "date": "2026-12-01T10:00:00+05:30", "author": "Demo Dev",
                             "upstream": f"upstream/{'develop' if n == 'my_custom_app' else ver}",
                             "remote": "upstream", "url": f"https://github.com/example/{n}",
                             "ahead": 2 if n == "my_custom_app" else 0, "behind": [12, 3, 0, 1][i],
                             "changed": 3 if n == "my_custom_app" else 0,
                             "changed_files": ["my_custom_app/api.py", "my_custom_app/hooks.py", "README.md"]
                             if n == "my_custom_app" else [],
                             "stashes": 0, "fetched": _t.time() - 3600 * (i + 1), "shallow": n != "my_custom_app"})
            return 0, "APPS_JSON " + json.dumps(apps)
        if "ls-remote --heads" in script:
            return 0, "develop\nmain\nversion-14\nversion-15\nversion-16\n"
        if "site_state" in script and "BENCHDESK_SID" not in script:
            return 0, 'ok:["frappe", "erpnext"]'
        vals = self.state.setdefault("_settings", {"developer_mode": True, "server_script_enabled": False,
                                                    "maintenance_mode": False, "mute_emails": False,
                                                    "allow_tests": False, "scheduler": True})
        for key, on, off in [("developer_mode", "developer_mode 1", "developer_mode 0"),
                             ("server_script_enabled", "server_script_enabled 1", "server_script_enabled 0"),
                             ("maintenance_mode", "maintenance-mode on", "maintenance-mode off"),
                             ("mute_emails", "mute_emails 1", "mute_emails 0"),
                             ("allow_tests", "allow_tests 1", "allow_tests 0"),
                             ("scheduler", "enable-scheduler", "disable-scheduler")]:
            if on in script:
                vals[key] = True
            elif off in script:
                vals[key] = False
        if "BENCHDESK_JSON" in script:
            return 0, "BENCHDESK_JSON " + json.dumps(vals)
        if "BENCHDESK_SID" in script:
            return 0, "BENCHDESK_SID demo-session-id"
        if "set-admin-password" in script:
            return 0, ""
        lines = [
            "12:00:01 system           | web.1 started (pid=101)",
            "12:00:01 web.1            |  * Running on http://0.0.0.0:8001",
            "12:00:01 socketio.1       | Realtime service listening on: ws://0.0.0.0:9001",
            "12:00:02 schedule.1       | Scheduler started",
            "12:00:02 worker.1         | 12:00:02 Worker rq:worker:a1b2 started with PID 140, version 1.16",
            "12:00:03 watch.1          | Watching for changes...",
        ]
        for i in range(30):
            lines.append(f"12:01:{i:02d} web.1            | 127.0.0.1 - - \"GET /api/method/frappe.realtime.has_permission HTTP/1.1\" 200 -")
        lines += [
            "12:02:10 worker.1         | Traceback (most recent call last):",
            '12:02:10 worker.1         |   File "apps/frappe/frappe/utils/background_jobs.py", line 245, in execute_job',
            "12:02:10 worker.1         | frappe.exceptions.ValidationError: Email Account not set up",
            "12:02:11 watch.1          | WARNING: asset bundle is large (2.1 MB)",
            "12:02:12 web.1            | 127.0.0.1 - - \"POST /api/method/run_doc_method HTTP/1.1\" 200 -",
        ]
        return 0, "\n".join(lines)
