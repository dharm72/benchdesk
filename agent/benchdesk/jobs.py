"""Job runner: executes plans step by step, streams logs, supports retry."""

from __future__ import annotations

import asyncio
import re
import threading
import time
import uuid
from collections import defaultdict

from . import plans
from .docker_backend import PortInUse
from .store import Store

MAX_PORT_ATTEMPTS = 5
STALL_SECONDS = 600  # warn when a step prints nothing for this long


class Cancelled(Exception):
    pass


def plan_function(name: str):
    """A job's stored plan names the function that builds its steps: `create_bench_plan`
    (in plans) or `appops.update_plan`."""
    if name.startswith("appops."):
        from . import appops

        return getattr(appops, name[len("appops."):], None)
    return getattr(plans, name, None) if name else None

# Lines that usually carry the real reason a command failed.
_ERROR_PATTERNS = [
    re.compile(r"^(ERROR\b|E: |fatal: |error: |npm ERR!|yarn error|Error: )"),
    re.compile(r"\b\w+(Error|Exception): (?!Command failed)"),
]


def find_error_line(lines: list[str]) -> str | None:
    for pattern in _ERROR_PATTERNS:
        for line in reversed(lines):
            text = line.strip()
            if text and pattern.search(text):
                return text[:300]
    return None


class JobRunner:
    def __init__(self, store: Store, backend):
        self.store = store
        self.backend = backend
        self.loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: dict[str, set[asyncio.Queue]] = defaultdict(set)
        self._bench_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._tasks: set[asyncio.Task] = set()
        self._cancel: set[str] = set()
        self._last_output: dict[str, float] = {}
        self._watchdog_started = False

    # ----------------------------------------------------------------- lifecycle
    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        if not self._watchdog_started:
            self._watchdog_started = True
            threading.Thread(target=self._watchdog, daemon=True, name="benchdesk-watchdog").start()
        # Jobs interrupted by an agent restart are marked failed so they can be retried.
        for job in self.store.list_jobs(limit=500):
            if job["status"] in ("queued", "running"):
                job["status"] = "failed"
                job["error"] = ("Interrupted (laptop shut down, Docker restarted or agent updated). "
                                "Press Retry to continue from this step.")
                for step in job["steps"]:
                    if step.get("status") == "running":
                        step["status"] = "failed"
                self.store.save_job(job)
                if job.get("kind") == "create":
                    self.store.update_bench(job["bench"], lambda b: b.update(status="error"))
        self.reconcile()

    def reconcile(self) -> None:
        """After a reboot the bench containers may be stopped (or restarted without
        `bench start`), so benches recorded as running are re-checked."""
        for bench in self.store.list_benches():
            if bench.get("status") != "running":
                continue
            container = plans.bench_container(bench["name"])
            running = False
            if self.backend.container_state(container) == "running":
                code, _ = self.backend.exec_output(container, 'pgrep -f "[h]oncho start" >/dev/null')
                running = code == 0
            if not running:
                self.store.update_bench(bench["name"], lambda b: b.update(status="stopped"))

    def submit(self, bench: str, title: str, steps: list[plans.Step], secrets: list[str] | None = None,
               kind: str = "task", plan: dict | None = None, extra: dict | None = None) -> dict:
        """`plan` = {"fn": <plans function name>, "args": {...}} lets Retry rebuild the
        steps with the latest code, so a fixed agent also fixes an old failed job.
        `extra` is saved on the job as is (e.g. {"retries": <job id>})."""
        job = {
            **(extra or {}),
            "id": uuid.uuid4().hex[:12], "bench": bench, "title": title, "kind": kind, "plan": plan,
            "status": "queued", "created": time.time(), "started": None, "finished": None,
            "current": 0, "error": None, "secrets": [s for s in (secrets or []) if s],
            "steps": [dict(s.to_dict(), status="pending") for s in steps],
        }
        self.store.save_job(job)
        self._launch(job["id"])
        return job

    def retry(self, job_id: str) -> dict:
        job = self.store.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        if job["status"] not in ("failed", "cancelled"):
            raise ValueError("Only failed or cancelled jobs can be retried")
        job["status"] = "queued"
        job["error"] = None
        job["stalled"] = False
        self._cancel.discard(job_id)
        new_steps = self._latest_steps(job)
        # An optional step that failed (e.g. a fetch that hit a network error) let the job go on
        # and fail later, at the Summary. Retrying only the Summary can't help, so start again
        # from that step (and re-run what follows it).
        for i, step in enumerate(job["steps"][:job["current"]]):
            wants = new_steps[i].get("retry") if new_steps else step.get("retry")
            if step.get("status") == "skipped" and wants:
                job["current"] = i
                break
        refreshed = self._refresh_steps(job, new_steps)
        for step in job["steps"][job["current"]:]:
            step["status"] = "pending"
        self.store.save_job(job)
        if refreshed:
            self._append(job, "(using the latest step definitions from this agent version)")
        self._append(job, f"\n=== Retrying from step {job['current'] + 1} ===")
        self._launch(job_id)
        return job

    # ----------------------------------------------------------------- cancel / watchdog
    def cancel(self, job_id: str) -> dict:
        job = self.store.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        if job["status"] not in ("queued", "running"):
            raise ValueError("Only queued or running jobs can be cancelled")
        self._cancel.add(job_id)
        self._append(job, "\n■ Cancel requested — stopping the current step...")
        step = job["steps"][job["current"]] if job["current"] < len(job["steps"]) else None
        if step and step.get("kind") == "exec" and hasattr(self.backend, "cancel_exec"):
            threading.Thread(target=self.backend.cancel_exec,
                             args=(plans.bench_container(job["bench"]), self._pidfile(job_id)),
                             daemon=True).start()
        return job

    @staticmethod
    def _pidfile(job_id: str) -> str:
        return f"/tmp/benchdesk-step-{job_id}.pid"

    def _watchdog(self) -> None:
        while True:
            time.sleep(30)
            try:
                self.check_stalled()
            except Exception:  # noqa: BLE001 - never let the watchdog die
                pass

    def check_stalled(self, now: float | None = None) -> None:
        now = now or time.time()
        for job_id, last in list(self._last_output.items()):
            if now - last < STALL_SECONDS:
                continue
            job = self.store.get_job(job_id)
            if not job or job["status"] != "running" or job.get("stalled"):
                continue
            job["stalled"] = True
            mins = int((now - last) // 60)
            self._append(job, f"\n⚠ No output for {mins} minutes. The step may be stuck "
                              "(or just slow, like a big download). You can Cancel and then Retry.")
            self._save(job)

    def _latest_steps(self, job: dict) -> list[dict] | None:
        """The job's steps as this agent version would build them (None if unknown or different)."""
        plan = job.get("plan") or self._rebuild_create_plan(job)
        fn = plan_function(plan.get("fn", "")) if plan else None
        if fn is None:
            return None
        try:
            new_steps = [st.to_dict() for st in fn(**plan["args"])]
        except Exception:  # noqa: BLE001 - fall back to the stored steps
            return None
        if [x["name"] for x in new_steps] != [x["name"] for x in job["steps"]]:
            return None
        return new_steps

    def _refresh_steps(self, job: dict, new_steps: list[dict] | None = None) -> bool:
        """Swap in up-to-date step definitions for the steps that have not run yet."""
        changed = False
        if new_steps:
            for old, new in zip(job["steps"][job["current"]:], new_steps[job["current"]:]):
                for key in ("script", "user", "action", "args", "optional", "retry", "kind"):
                    if old.get(key) != new.get(key):
                        old[key] = new[key]
                        changed = True
        # Jobs created before plans were stored: patch known bugs in place.
        for step in job["steps"][job["current"]:]:
            script = step.get("script", "")
            if "\nbench setup procfile\n" in script and "rm -f Procfile" not in script:
                step["script"] = script.replace("\nbench setup procfile\n",
                                                "\nrm -f Procfile\nbench setup procfile\n")
                changed = True
        return changed

    def _rebuild_create_plan(self, job: dict) -> dict | None:
        """Jobs made by the first agent version did not store their plan. For bench
        creation it can be rebuilt from the bench record and the step names."""
        if job.get("kind") != "create":
            return None
        bench = self.store.get_bench(job["bench"])
        if not bench:
            return None
        from . import catalog

        apps = []
        for a in bench.get("apps", []):
            known = catalog.catalog_app(a["name"])
            apps.append({"name": a["name"], "repo": a["repo"], "branch": a.get("branch", ""),
                         "private": bool(a.get("private")),
                         "requires": list(known.get("requires", [])) if known else []})
        sites: list[dict] = []
        for st in job["steps"]:
            name = st["name"]
            if name.startswith("Create site "):
                sites.append({"name": name[len("Create site "):], "apps": [], "admin_password": "admin"})
            elif name.startswith("Install ") and " on " in name and sites:
                app, site = name[len("Install "):].split(" on ", 1)
                for s in sites:
                    if s["name"] == site:
                        s["apps"].append(app)
        return {"fn": "create_bench_plan",
                "args": {"bench": bench, "apps": apps, "sites": sites,
                         "db_root_password": self.store.db_root_password(), "token": None}}

    def _scrub(self, job: dict) -> None:
        """A finished job is never retried, so it no longer needs one-off secrets such
        as a GitHub token: remove them from the saved scripts and plan."""
        import json as _json

        keep = self.store.db_root_password()
        drop = [x for x in job.get("secrets", []) if x and x != keep]
        if not drop:
            return
        text = _json.dumps({"steps": job["steps"], "plan": job.get("plan")})
        for secret in drop:
            text = text.replace(_json.dumps(secret)[1:-1], "******")
        cleaned = _json.loads(text)
        job["steps"], job["plan"] = cleaned["steps"], cleaned["plan"]
        job["secrets"] = [x for x in job["secrets"] if x not in drop]

    def _launch(self, job_id: str) -> None:
        assert self.loop is not None, "runner not bound to an event loop"

        def schedule():
            task = self.loop.create_task(asyncio.to_thread(self._run, job_id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        self.loop.call_soon_threadsafe(schedule)

    # ----------------------------------------------------------------- logs
    def subscribe(self, job_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subscribers[job_id].add(q)
        return q

    def unsubscribe(self, job_id: str, q: asyncio.Queue) -> None:
        self._subscribers[job_id].discard(q)

    def _publish(self, job_id: str, event: dict) -> None:
        if not self.loop:
            return
        for q in list(self._subscribers.get(job_id, ())):
            self.loop.call_soon_threadsafe(q.put_nowait, event)

    def _mask(self, job: dict, line: str) -> str:
        for s in job.get("secrets", []):
            line = line.replace(s, "******")
            # A line cut short (a command echoed in 100 characters) can end in part of one.
            for k in range(len(s) - 1, 7, -1):
                if line.endswith(s[:k]):
                    line = line[:-k] + "******"
                    break
        return line

    def _append(self, job: dict, line: str) -> None:
        if job["id"] in self._last_output:
            self._last_output[job["id"]] = time.time()
        line = self._mask(job, line)
        with self.store.log_path(job["id"]).open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        self._publish(job["id"], {"type": "log", "line": line})

    def read_log(self, job_id: str, tail: int | None = None) -> list[str]:
        path = self.store.log_path(job_id)
        if not path.exists():
            return []
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[-tail:] if tail else lines

    def _save(self, job: dict) -> None:
        self.store.save_job(job)
        public = {k: v for k, v in job.items() if k != "secrets"}
        self._publish(job["id"], {"type": "job", "job": public})

    # ----------------------------------------------------------------- execution
    def _run(self, job_id: str) -> None:
        job = self.store.get_job(job_id)
        lock = self._bench_locks[job["bench"]]
        if not lock.acquire(blocking=False):
            self._append(job, "Waiting for another job on this bench to finish...")
            lock.acquire()
        try:
            job = self.store.get_job(job_id)
            job["status"] = "running"
            job["started"] = job["started"] or time.time()
            self._save(job)
            self._last_output[job_id] = time.time()
            while job["current"] < len(job["steps"]):
                if job_id in self._cancel:
                    raise Cancelled()
                idx = job["current"]
                step = job["steps"][idx]
                step["status"] = "running"
                step["started"] = time.time()
                self._save(job)
                self._append(job, f"\n=== [{idx + 1}/{len(job['steps'])}] {step['name']} ===")
                ok, err = self._run_step(job, step)
                step["finished"] = time.time()
                if job_id in self._cancel:
                    step["status"] = "cancelled"
                    raise Cancelled()
                if ok:
                    step["status"] = "done"
                elif step.get("optional"):
                    step["status"] = "skipped"
                    self._append(job, f"(optional step failed, continuing: {err})")
                else:
                    step["status"] = "failed"
                    job["status"] = "failed"
                    job["error"] = f"{step['name']}: {err}"
                    job["finished"] = time.time()
                    self._append(job, f"\n✗ Failed: {err}")
                    if job["kind"] == "create":
                        self.store.update_bench(job["bench"], lambda b: b.update(status="error"))
                    self._save(job)
                    return
                job["current"] = idx + 1
                self._save(job)
            job["status"] = "done"
            job["finished"] = time.time()
            self._append(job, "\n✓ Done")
            self._scrub(job)
            self._save(job)
        except Cancelled:
            job["status"] = "cancelled"
            job["error"] = "Cancelled. Press Retry to continue from this step."
            job["finished"] = time.time()
            self._append(job, "\n■ Cancelled")
            if job["kind"] == "create":
                self.store.update_bench(job["bench"], lambda b: b.update(status="error"))
            self._save(job)
        except Exception as e:  # noqa: BLE001 - never leave a job stuck in "running"
            job["status"] = "failed"
            job["error"] = f"Internal error: {e}"
            job["finished"] = time.time()
            self._append(job, f"\n✗ Internal error: {e}")
            self._save(job)
        finally:
            self._cancel.discard(job_id)
            self._last_output.pop(job_id, None)
            lock.release()

    def _run_step(self, job: dict, step: dict) -> tuple[bool, str]:
        log = lambda line: self._append(job, line)  # noqa: E731
        try:
            if step["kind"] == "exec":
                self._ensure_running(job, log)
                bench = self.store.get_bench(job["bench"]) or {}
                env = {"BENCHDESK_WEB_PORT": str(bench.get("web_port", "")),
                       "BENCHDESK_SOCKETIO_PORT": str(bench.get("socketio_port", ""))}
                recent: list[str] = []

                def log_and_keep(line: str) -> None:
                    recent.append(line)
                    if len(recent) > 400:
                        del recent[:100]
                    log(line)

                code = self.backend.exec_stream(plans.bench_container(job["bench"]), step["script"],
                                                step.get("user", "frappe"), log_and_keep, env=env,
                                                pidfile=self._pidfile(job["id"]))
                if code == 0:
                    return True, ""
                reason = find_error_line([self._mask(job, x) for x in recent])
                return False, f"exit code {code}" + (f" — {reason}" if reason else "")
            handler = getattr(self, f"_action_{step['action']}", None)
            if handler is None:
                return False, f"unknown action {step['action']}"
            handler(job, log, **step.get("args", {}))
            return True, ""
        except Exception as e:  # noqa: BLE001
            return False, str(e)

    def _ensure_running(self, job: dict, log) -> None:
        """Steps that run inside the bench need its containers. After a reboot the
        bench container is stopped, and a Retry resumes past the steps that start it,
        so start everything again here when needed."""
        container = plans.bench_container(job["bench"])
        if self.backend.container_state(container) == "running":
            return
        if any(st.get("action") == "remove_bench" for st in job["steps"]):
            return  # deleting: don't rebuild containers just to remove them
        bench = self.store.get_bench(job["bench"])
        if not bench:
            return  # e.g. deleting a bench whose record is gone
        from . import catalog

        log("Bench container isn't running (computer restarted or Docker was closed?). Starting it...")
        version = catalog.version_info(bench["frappe_version"])
        self.backend.ensure_network(log)
        self.backend.ensure_mariadb(version["mariadb"], self.store.db_root_password(), log)
        self._action_ensure_bench_containers(job, log, bench=bench["name"])
        log("Bench container started; continuing")

    # ----------------------------------------------------------------- actions
    def _action_ensure_network(self, job, log):
        self.backend.ensure_network(log)

    def _action_ensure_mariadb(self, job, log, version):
        self.backend.ensure_mariadb(version, self.store.db_root_password(), log)

    def _action_ensure_bench_containers(self, job, log, bench):
        tried: set[int] = set()
        for _ in range(MAX_PORT_ATTEMPTS):
            b = self.store.get_bench(bench)
            try:
                self.backend.ensure_bench_containers(b, log)
                return
            except PortInUse:
                tried |= {b["web_port"], b["socketio_port"]}
                web, sio = self.store.allocate_ports(extra_used=tried)
                log(f"Port {b['web_port']} or {b['socketio_port']} is busy on your computer; "
                    f"switching to {web}/{sio}")
                self.store.update_bench(bench, lambda x: x.update(web_port=web, socketio_port=sio))
        raise RuntimeError("Could not find free ports for this bench")

    def _action_start_existing_containers(self, job, log, bench):
        self.backend.start_existing_containers(bench, log)

    def _action_stop_bench_containers(self, job, log, bench):
        self.backend.stop_bench_containers(bench, log)

    def _action_remove_bench(self, job, log, bench):
        self.backend.remove_bench(bench, log)
        self.store.delete_bench(bench)
        log("Bench deleted")

    def _action_set_status(self, job, log, bench, status):
        self.store.update_bench(bench, lambda b: b.update(status=status))

    def _action_start_bench(self, job, log, bench):
        """Start processes at the end of creation (best effort: the bench is usable
        even if this fails, so errors are logged instead of failing the job)."""
        b = self.store.get_bench(bench)
        version_steps = plans.start_plan(b)
        exec_step = next(s for s in version_steps if s.name == "Start bench processes")
        code = self.backend.exec_stream(plans.bench_container(bench), exec_step.script, "frappe", log)
        if code == 0:
            self.store.update_bench(bench, lambda x: x.update(status="running"))
        else:
            log("Could not start processes automatically; use Start on the dashboard.")

    def _action_record_site(self, job, log, site, apps):
        def fn(b):
            sites = [s for s in b.get("sites", []) if s["name"] != site]
            sites.append({"name": site, "apps": list(apps)})
            b["sites"] = sorted(sites, key=lambda s: s["name"])
        self.store.update_bench(job["bench"], fn)

    def _action_record_app(self, job, log, app):
        def fn(b):
            apps = [a for a in b.get("apps", []) if a["name"] != app["name"]]
            apps.append({k: app[k] for k in ("name", "repo", "branch", "private") if k in app})
            b["apps"] = apps
        self.store.update_bench(job["bench"], fn)

    def _action_retry_job(self, job, log, job_id):
        """Retry another (failed) job of this bench. It waits for this one to finish:
        jobs of one bench take turns."""
        other = self.store.get_job(job_id)
        if other is None or other["bench"] != job["bench"]:
            raise RuntimeError("The job to retry is gone")
        if other["status"] not in ("failed", "cancelled"):
            log(f"'{other['title']}' isn't waiting for a retry ({other['status']}); nothing to do")
            return
        self.retry(job_id)
        log(f"Retrying '{other['title']}' from the step that failed (it starts when this job ends)")

    def _action_github_create_repo(self, job, log, owner, repo_name, private, description=""):
        """Uses the saved GitHub account, so the token is never stored in the job."""
        from . import gitrepo

        token = self.store.github_token()
        account = self.store.github_account() or {}
        if not token:
            raise RuntimeError("No GitHub account is connected. Connect it (top right), then press Retry.")
        try:
            res = gitrepo.create_repo(token, owner, account.get("login", ""), repo_name, private, description)
        except gitrepo.RepoError as e:
            raise RuntimeError(str(e)) from e
        log(res["message"])

    def _action_copy_upload(self, job, log, upload_id, dest):
        tar_path = self.store.data_dir / "uploads" / f"{upload_id}.tar"
        if not tar_path.exists():
            raise RuntimeError("The uploaded backup is gone (BenchDesk was reinstalled?). Upload it again.")
        self.backend.put_tar(plans.bench_container(job["bench"]), dest, str(tar_path), log)

    def _action_remove_upload(self, job, log, upload_id):
        tar_path = self.store.data_dir / "uploads" / f"{upload_id}.tar"
        if tar_path.exists():
            tar_path.unlink()
            log("Removed the uploaded copy from BenchDesk's storage")

    def _action_sync_site_apps(self, job, log, site):
        """Record which apps the site really has (after a restore they come from the backup)."""
        import json as _json

        script = (plans.DB_CLIENT_CONF + plans.SITE_STATE_FN
                  + f"\ncd {plans.BENCH_DIR}\nsite_state {site}\n")
        code, out = self.backend.exec_output(plans.bench_container(job["bench"]), script)
        state = out.strip().splitlines()[-1] if out.strip() else ""
        if code != 0 or not state.startswith("ok:"):
            raise RuntimeError(f"Could not read the site's apps ({state or code})")
        apps = [a for a in _json.loads(state[3:]) if a != "frappe"]
        bench_apps = [a["name"] for a in (self.store.get_bench(job["bench"]) or {}).get("apps", [])]
        ordered = [a for a in bench_apps if a in apps] + [a for a in apps if a not in bench_apps]

        def fn(b):
            sites = [x for x in b.get("sites", []) if x["name"] != site]
            sites.append({"name": site, "apps": ordered})
            b["sites"] = sorted(sites, key=lambda x: x["name"])
        self.store.update_bench(job["bench"], fn)
        log(f"{site} has: frappe{', ' + ', '.join(ordered) if ordered else ''}")

    def _action_note_installed_apps(self, job, log, site):
        """Installing an app also installs the bench apps it needs (depscan): record those too."""
        import json as _json

        script = (plans.DB_CLIENT_CONF + plans.SITE_STATE_FN
                  + f"\ncd {plans.BENCH_DIR}\nsite_state {site}\n")
        code, out = self.backend.exec_output(plans.bench_container(job["bench"]), script)
        state = out.strip().splitlines()[-1] if out.strip() else ""
        if code != 0 or not state.startswith("ok:"):
            raise RuntimeError(f"Could not read the site's apps ({state or code})")
        has = set(_json.loads(state[3:]))
        bench_apps = [a["name"] for a in (self.store.get_bench(job["bench"]) or {}).get("apps", [])]
        added: list[str] = []

        def fn(b):
            for s in b.get("sites", []):
                if s["name"] == site:
                    for a in bench_apps:
                        if a in has and a not in s["apps"]:
                            s["apps"].append(a)
                            added.append(a)
        self.store.update_bench(job["bench"], fn)
        if added:
            log(f"{site} also has: {', '.join(added)} (installed because other apps need them)")

    def _action_record_site_app(self, job, log, site, app):
        def fn(b):
            for s in b.get("sites", []):
                if s["name"] == site and app not in s["apps"]:
                    s["apps"].append(app)
        self.store.update_bench(job["bench"], fn)

    def _action_set_app_branch(self, job, log, app, branch):
        def fn(b):
            for a in b.get("apps", []):
                if a["name"] == app:
                    a["branch"] = branch
        self.store.update_bench(job["bench"], fn)

    def _action_unrecord_site_app(self, job, log, site, app):
        def fn(b):
            for s in b.get("sites", []):
                if s["name"] == site:
                    s["apps"] = [x for x in s["apps"] if x != app]
        self.store.update_bench(job["bench"], fn)

    def _action_unrecord_app(self, job, log, app):
        def fn(b):
            b["apps"] = [a for a in b.get("apps", []) if a["name"] != app]
        self.store.update_bench(job["bench"], fn)
