"""BenchDesk agent: HTTP + WebSocket API and the bundled web UI."""

from __future__ import annotations

import asyncio
import json
import os

import re
import shlex
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import (appops, __version__, backups, catalog, fixes, gitrepo, newapp, plans, security, site_settings,
               sqlcut, stats, validation, wsl)
from .jobs import JobRunner, plan_function
from .store import Store



# --------------------------------------------------------------------------- models

class AppSpec(BaseModel):
    name: str
    repo: str | None = None
    branch: str | None = None
    private: bool = False
    requires: list[str] = Field(default_factory=list)


class SiteSpec(BaseModel):
    name: str
    apps: list[str] = Field(default_factory=list)
    admin_password: str = "admin"


class CreateBench(BaseModel):
    name: str
    frappe_version: str
    force: bool = False  # create even when a pre-start check fails
    apps: list[AppSpec] = Field(default_factory=list)
    sites: list[SiteSpec] = Field(default_factory=list)
    github_token: str | None = None


class AddApp(BaseModel):
    app: AppSpec
    install_on: list[str] = Field(default_factory=list)
    github_token: str | None = None


class UIFiles(StaticFiles):
    """The UI. index.html must be checked on every load: without a Cache-Control header
    browsers keep it for a while, and after an update they kept showing the old page (it
    points at the old assets/index-<hash>.js). The hashed assets never change: cache them."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if path.replace("\\", "/").startswith("assets/"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            resp.headers["Cache-Control"] = "no-cache"
        return resp


class SavedApp(BaseModel):
    name: str
    repo: str
    title: str | None = None
    private: bool = False
    requires: list[str] = Field(default_factory=list)
    frappe_version: str | None = None  # remember `branch` for this version
    branch: str | None = None


class WslFound(BaseModel):
    distros: list[str] = Field(default_factory=list)
    benches: list[dict] = Field(default_factory=list)


class WslImport(BaseModel):
    key: str
    bench_name: str | None = None
    allow_skipped: bool = False  # import even though some apps can't come along
    force: bool = False          # create even when a pre-start check fails


class AddMissing(BaseModel):
    apps: list[str] = Field(default_factory=list)  # empty = every app BenchDesk can add
    github_token: str | None = None


class InstallApp(BaseModel):
    app: str


class RunCommand(BaseModel):
    command: str


class SetSetting(BaseModel):
    key: str
    value: bool


class RepoCheck(BaseModel):
    repo: str
    branch: str | None = None
    github_token: str | None = None


class RestoreRequest(BaseModel):
    backup_id: str
    with_files: bool = True
    admin_password: str | None = "admin"
    mute_emails: bool = True
    disable_scheduler: bool = True
    migrate: bool = True
    encryption_key: str | None = None
    skip_tables: list[str] = Field(default_factory=list)


class UpdateApps(BaseModel):
    apps: list[str] = Field(default_factory=list)   # empty = all apps on the bench
    local_changes: str = "skip"                      # "skip" | "stash"
    github_token: str | None = None


class SwitchBranch(BaseModel):
    branch: str
    local_changes: str = "skip"
    github_token: str | None = None


class TokenOnly(BaseModel):
    github_token: str | None = None


class RepoInspect(BaseModel):
    repo: str
    frappe_version: str
    branch: str | None = None
    github_token: str | None = None


class GitHubConnect(BaseModel):
    token: str = Field(min_length=10, max_length=300)


class NewAppGitHub(BaseModel):
    owner: str
    private: bool = True


class NewApp(BaseModel):
    name: str
    title: str = ""
    description: str = ""
    publisher: str = ""
    email: str = ""
    license: str = "mit"
    branch: str = "develop"
    install_on: list[str] = Field(default_factory=list)
    github: NewAppGitHub | None = None


class UninstallApp(BaseModel):
    backup: bool = True


class OpenSite(BaseModel):
    to: str = "/app"


class AdminPassword(BaseModel):
    password: str = Field(min_length=4, max_length=128)


# --------------------------------------------------------------------------- helpers

def normalise_site(name: str) -> str:
    return validation.normalise_site(name)


def vscode_uri(bench: str) -> str:
    payload = json.dumps({"containerName": "/" + plans.bench_container(bench)}).encode().hex()
    return f"vscode://vscode-remote/attached-container+{payload}{plans.BENCH_DIR}"


def create_app(store: Store | None = None, backend=None) -> FastAPI:
    data_dir = Path(os.environ.get("BENCHDESK_DATA", "/data"))
    store = store or Store(data_dir)
    if backend is None and os.environ.get("BENCHDESK_DEMO"):
        from .demo_backend import DemoBackend
        backend = DemoBackend()
    if backend is None:
        from .docker_backend import DockerBackend
        backend = DockerBackend()
    runner = JobRunner(store, backend)

    @asynccontextmanager
    async def lifespan(_app):
        # A rebuilt/reinstalled agent is a new container: join the benches' network
        # right away so it can see whether their web servers are up.
        try:
            await asyncio.to_thread(backend.ensure_network, lambda _m: None)
        except Exception:  # noqa: BLE001 - Docker may not be running yet
            pass
        runner.bind(asyncio.get_running_loop())
        yield

    app = FastAPI(title="BenchDesk", version=__version__, lifespan=lifespan)

    class GuardMiddleware:
        """Refuse requests not addressed to localhost or coming from another site
        (see security.py). Pure ASGI so it covers WebSockets too."""

        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if scope["type"] in ("http", "websocket"):
                headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
                reason = security.check(scope.get("method", "GET"), headers.get("host"),
                                        headers.get("origin"), websocket=scope["type"] == "websocket")
                if reason:
                    if scope["type"] == "websocket":
                        await send({"type": "websocket.close", "code": 4403})
                        return
                    body = json.dumps({"detail": reason}).encode()
                    await send({"type": "http.response.start", "status": 403,
                                "headers": [(b"content-type", b"application/json")]})
                    await send({"type": "http.response.body", "body": body})
                    return
            await self.inner(scope, receive, send)

    app.add_middleware(GuardMiddleware)
    app.state.store, app.state.runner, app.state.backend = store, runner, backend

    def get_bench(name: str) -> dict:
        bench = store.get_bench(name)
        if bench is None:
            raise HTTPException(404, f"No bench named {name}")
        return bench

    def busy(bench: str) -> bool:
        return any(j["status"] in ("queued", "running") for j in store.list_jobs(bench, limit=20))

    def public_job(job: dict) -> dict:
        return {k: v for k, v in job.items() if k != "secrets"}

    def with_live_state(b: dict) -> dict:
        b = dict(b)
        b["container"] = backend.container_state(plans.bench_container(b["name"]))
        b["web_up"] = (b["container"] == "running"
                       and backend.http_ok(plans.bench_container(b["name"]), b["web_port"]))
        b["busy"] = busy(b["name"])
        for s in b.get("sites", []):
            s["url"] = plans.site_url(s["name"], b["web_port"])
        b["vscode_uri"] = vscode_uri(b["name"])
        b["container_name"] = plans.bench_container(b["name"])
        return b

    def used_sites(exclude_bench: str | None = None) -> dict[str, str]:
        return {s["name"]: b["name"] for b in store.list_benches() if b["name"] != exclude_bench
                for s in b.get("sites", [])}

    def run_preflight(frappe_version: str | None) -> list[dict]:
        version = catalog.versions().get(frappe_version) if frappe_version else None
        try:
            st = os.statvfs(store.data_dir)
            free = st.f_bavail * st.f_frsize
        except (OSError, AttributeError):
            free = None
        running = sum(1 for b in store.list_benches() if b.get("status") == "running")
        info = backend.system_info() if hasattr(backend, "system_info") else {"ok": True}
        return validation.preflight(info, free, running, version)

    def given_or_saved(token: str | None) -> str | None:
        """A token typed into the form wins; otherwise the connected GitHub account's."""
        return (token or "").strip() or store.github_token()

    def token_for_apps(bench: dict, apps: list[str], token: str | None) -> str | None:
        """The saved account's token is only sent for apps recorded as private, so an
        expired token can't break updates of public apps."""
        if (token or "").strip():
            return token.strip()
        private = {a["name"] for a in bench.get("apps", []) if a.get("private")}
        return store.github_token() if private & set(apps) else None

    def remember_branches(apps: list[dict], frappe_version: str) -> None:
        """Saved custom apps put on a bench: remember the branch used for this Frappe version."""
        saved = {a["name"]: a for a in store.custom_apps()}
        for a in apps:
            s = saved.get(a["name"])
            if s and a.get("repo") == s.get("repo") and a.get("branch"):
                store.remember_custom_branch(a["name"], frappe_version, a["branch"])

    def check_custom_apps(apps: list[dict], token: str | None, frappe_version: str) -> None:
        seen = set()
        for a in apps:
            if a["name"] in seen:
                raise HTTPException(422, f"App {a['name']} is listed twice")
            seen.add(a["name"])
            if catalog.catalog_app(a["name"]) and a["repo"] == catalog.catalog_app(a["name"])["repo"]:
                continue  # catalog branches are verified when the catalog is updated
            res = validation.check_repo(a["repo"], a["branch"] or None, token if a["private"] else None)
            if not res["ok"]:
                raise HTTPException(422, f"{a['name']}: {res['message']}")
            problem = gitrepo.compat_problem(a["repo"], a["branch"] or res.get("default_branch"),
                                             frappe_version, a["private"], token)
            if problem:
                raise HTTPException(422, f"{a['name']}: {problem}")

    def submit(bench: str, title: str, steps, secrets=None, kind="task") -> dict:
        return public_job(runner.submit(bench, title, steps, secrets, kind))

    def submit_plan(bench: str, title: str, fn: str, args: dict, secrets=None, kind="task", extra=None) -> dict:
        steps = plan_function(fn)(**args)
        return public_job(runner.submit(bench, title, steps, secrets, kind, plan={"fn": fn, "args": args},
                                        extra=extra))

    # ----------------------------------------------------------------- meta
    @app.get("/api/health")
    def health():
        return {"agent": __version__, "docker": backend.ping()}

    @app.get("/api/catalog")
    def get_catalog():
        data = dict(catalog.load_catalog())
        if not catalog.prebuilt_enabled():
            data.pop("prebuilt", None)  # the wizard then promises no quick setup
        return data

    # ----------------------------------------------------------------- live stats
    stats_cache: dict = {"at": 0.0, "data": None, "info_at": 0.0, "info": {}}

    @app.get("/api/stats")
    def get_stats():
        """Live numbers for the dashboard; cached 3 s so several open tabs don't
        make Docker sample every container again."""
        now = time.time()
        if stats_cache["data"] is not None and now - stats_cache["at"] < 3:
            return stats_cache["data"]
        if now - stats_cache["info_at"] > 60 and hasattr(backend, "system_info"):
            stats_cache["info"], stats_cache["info_at"] = backend.system_info(), now
        info = stats_cache["info"]
        benches = store.list_benches()
        live = [b["name"] for b in benches
                if backend.container_state(plans.bench_container(b["name"])) == "running"]
        per: dict[str, dict] = {}
        if live and hasattr(backend, "bench_stats"):
            with ThreadPoolExecutor(max_workers=min(6, len(live))) as pool:
                per = dict(zip(live, pool.map(backend.bench_stats, live)))
        sizes = backend.volume_sizes() if hasattr(backend, "volume_sizes") else {}
        out_benches = {}
        for b in benches:
            st = dict(per.get(b["name"]) or {"running": False})
            st["disk"] = sizes.get(plans.bench_volume(b["name"]))
            out_benches[b["name"]] = st
        data = {
            "docker": {"mem_total": info.get("mem_total"), "cpus": info.get("cpus")},
            "cache_disk": sizes.get("benchdesk-cache"),
            "process_labels": stats.process_labels(),
            "benches": out_benches,
            "totals": {
                "running": sum(1 for v in out_benches.values() if v.get("running")),
                "mem": sum(v.get("mem") or 0 for v in out_benches.values()),
                "cpu": round(sum(v.get("cpu") or 0 for v in out_benches.values()), 1),
                "disk": sum(v["disk"] for v in out_benches.values() if (v.get("disk") or 0) > 0),
            },
        }
        stats_cache.update(at=now, data=data)
        return data

    @app.post("/api/benches/stop-all")
    def stop_all():
        jobs = []
        for b in store.list_benches():
            if b.get("status") == "running" and not busy(b["name"]):
                jobs.append(submit(b["name"], f"Stop {b['name']}", plans.stop_plan(b)))
        stats_cache["data"] = None
        return {"jobs": jobs}

    @app.get("/api/slim-tables")
    def slim_tables():
        """Tables a slim copy can leave empty, with why that's safe for development."""
        return {"tables": [{"table": t, "label": label, "recommended": rec, "why": why}
                           for t, (label, rec, why) in sqlcut.TABLES.items()]}

    @app.get("/api/preflight")
    def preflight(frappe_version: str | None = None):
        return {"checks": run_preflight(frappe_version)}

    @app.post("/api/validate/repo")
    def validate_repo(req: RepoCheck):
        return validation.check_repo(req.repo.strip(), (req.branch or "").strip() or None,
                                     given_or_saved(req.github_token))

    @app.post("/api/repo/inspect")
    def inspect_repo(req: RepoInspect):
        """Paste a link: app name, branches, public/private, Frappe version fit."""
        branch = (req.branch or "").strip() or None
        if branch and appops.branch_problem(branch):
            raise HTTPException(422, appops.branch_problem(branch))
        try:
            catalog.version_info(req.frappe_version)
            return gitrepo.inspect(req.repo, req.frappe_version, branch, given_or_saved(req.github_token))
        except (gitrepo.RepoError, catalog.CatalogError) as e:
            raise HTTPException(422, str(e)) from e

    # ----------------------------------------------------------------- saved custom apps
    @app.get("/api/custom-apps")
    def list_custom_apps():
        return {"apps": store.custom_apps()}

    @app.post("/api/custom-apps")
    def save_custom_app(req: SavedApp):
        name = req.name.strip()
        if not appops.APP_RE.match(name) or name == "frappe":
            raise HTTPException(422, f"{name!r} is not a valid app name")
        if catalog.catalog_app(name):
            raise HTTPException(409, f"{name} is already in the standard apps")
        repo = req.repo.strip()
        if not re.match(r"^https://[^\s]+$", repo):
            raise HTTPException(422, "Give the app's https:// git link")
        branch = (req.branch or "").strip() or None
        if branch and appops.branch_problem(branch):
            raise HTTPException(422, appops.branch_problem(branch))
        if req.frappe_version:
            try:
                catalog.version_info(req.frappe_version)
            except catalog.CatalogError as e:
                raise HTTPException(422, str(e)) from e
        app_ = {"name": name, "title": (req.title or "").strip() or None, "repo": repo,
                "private": req.private, "requires": [r for r in req.requires if r and r != name]}
        return store.save_custom_app(app_, req.frappe_version, branch)

    @app.delete("/api/custom-apps/{app_name}")
    def remove_custom_app(app_name: str):
        if not store.remove_custom_app(app_name):
            raise HTTPException(404, f"{app_name} is not in your saved apps")
        return {"ok": True}

    # ----------------------------------------------------------------- import from WSL
    # The Windows helper (wsl_import.ps1, served below) scans every WSL Linux with
    # wsl_scan.py, posts the result to /api/wsl/found, imports with /api/wsl/import and
    # then uploads each site's backup to /restore-upload. See wsl.py.
    def wsl_imports() -> dict:
        return json.loads(store.setting("wsl_imports") or "{}")

    def wsl_view() -> dict:
        found = json.loads(store.setting("wsl_found") or "null")
        if not found:
            return {"scanned_at": None, "distros": [], "benches": [], "helper": "/api/wsl/import.ps1"}
        imports = wsl_imports()
        names = [b["name"] for b in store.list_benches()]
        used = used_sites()
        has_token = bool(store.github_token())
        out = []
        for f in found.get("benches", []):
            p = wsl.plan(f, names, used, imports.get(wsl.bench_key(f)), has_token)
            if p["bench_name"] and not p["imported"]:
                names.append(p["bench_name"])  # two benches found: two different names
                used.update({s["to"]: p["bench_name"] for s in p["sites"]})
            out.append(p)
        return {"scanned_at": found.get("scanned_at"), "distros": found.get("distros", []),
                "benches": out, "helper": "/api/wsl/import.ps1"}

    @app.get("/api/wsl/scan.py")
    def wsl_scan_script():
        return PlainTextResponse(wsl.SCAN_SRC.read_text(encoding="utf-8"))

    @app.get("/api/wsl/import.ps1")
    def wsl_helper_script():
        return PlainTextResponse(wsl.HELPER_SRC.read_text(encoding="utf-8"))

    @app.get("/api/wsl")
    def wsl_get():
        return wsl_view()

    @app.post("/api/wsl/found")
    def wsl_found(req: WslFound):
        benches = []
        for b in req.benches[:50]:
            if not isinstance(b, dict) or not isinstance(b.get("path"), str):
                continue
            b = {**b, "distro": str(b.get("distro") or "")[:100]}
            b["apps"] = [a for a in (b.get("apps") or [])[:200] if isinstance(a, dict) and isinstance(a.get("name"), str)]
            b["sites"] = [s for s in (b.get("sites") or [])[:200] if isinstance(s, dict) and isinstance(s.get("name"), str)]
            benches.append(b)
        wsl.probe_access(benches, store.github_token())
        store.set_setting("wsl_found", json.dumps({"scanned_at": time.time(),
                                                   "distros": [d[:100] for d in req.distros[:20]],
                                                   "benches": benches}))
        return wsl_view()

    @app.delete("/api/wsl")
    def wsl_hide():
        store.set_setting("wsl_found", None)
        return wsl_view()

    @app.post("/api/wsl/import")
    def wsl_import(req: WslImport):
        p = next((b for b in wsl_view()["benches"] if b["key"] == req.key), None)
        if p is None:
            raise HTTPException(404, "That bench isn't in the last WSL scan; scan again")
        if p["problem"]:
            raise HTTPException(422, p["problem"])
        if p["imported"]:
            bench = get_bench(p["imported"]["bench"])
            create = next((j for j in store.list_jobs(bench["name"], limit=50) if j.get("kind") == "create"), None)
            return {"bench": with_live_state(bench), "job": public_job(create) if create else None,
                    "sites": p["sites"], "resumed": True}
        if p["skipped"] and not req.allow_skipped:
            raise HTTPException(409, "These apps can't be imported: "
                                + "; ".join(f"{s['app']} ({s['why']})" for s in p["skipped"]))
        name = (req.bench_name or "").strip() or p["bench_name"]
        create = CreateBench(name=name, frappe_version=p["frappe_version"], force=req.force,
                             apps=[AppSpec(**a) for a in p["apps"]], sites=[])
        res = start_create(create, {"imported_from": {"distro": p["distro"], "path": p["path"]}})
        imports = wsl_imports()
        imports[req.key] = {"bench": name, "sites": p["sites"], "at": time.time()}
        store.set_setting("wsl_imports", json.dumps(imports))
        return {**res, "sites": p["sites"], "resumed": False}

    # ----------------------------------------------------------------- GitHub account
    def account_view() -> dict:
        acc = store.github_account()
        if not acc or not store.github_token():
            return {"connected": False}
        return {"connected": True, **{k: acc.get(k) for k in ("login", "name", "email", "avatar_url",
                                                              "owners", "scopes")}}

    @app.get("/api/github")
    def github_get():
        return account_view()

    @app.post("/api/github")
    def github_connect(req: GitHubConnect):
        token = req.token.strip()
        try:
            acc = gitrepo.github_account(token)
        except gitrepo.RepoError as e:
            raise HTTPException(422, str(e)) from e
        store.set_setting("github_token", token)
        store.set_setting("github_account", json.dumps(acc))
        return account_view()

    @app.delete("/api/github")
    def github_disconnect():
        store.set_setting("github_token", None)
        store.set_setting("github_account", None)
        return account_view()

    @app.get("/api/validate/names")
    def validate_names(bench: str | None = None, site: str | None = None, for_bench: str | None = None):
        out: dict = {}
        if bench is not None:
            out["bench"] = validation.bench_name_problem(bench, [b["name"] for b in store.list_benches()])
        if site is not None:
            full = validation.normalise_site(site)
            out["site"] = validation.site_name_problem(full, used_sites())
            out["site_full"] = full
        return out

    # ----------------------------------------------------------------- benches
    @app.get("/api/benches")
    def list_benches():
        return [with_live_state(b) for b in store.list_benches()]

    @app.get("/api/benches/{name}")
    def bench_detail(name: str):
        return with_live_state(get_bench(name))

    @app.post("/api/benches", status_code=201)
    def create_bench(req: CreateBench):
        return start_create(req)

    def start_create(req: CreateBench, extra: dict | None = None) -> dict:
        """Check a new bench and submit its create job. `extra` is saved on the bench."""
        problem = validation.bench_name_problem(req.name, [b["name"] for b in store.list_benches()])
        if problem:
            raise HTTPException(409 if "already exists" in problem else 422, problem)
        try:
            version = catalog.version_info(req.frappe_version)
            apps = catalog.order_apps([catalog.resolve_app(a.model_dump(), req.frappe_version)
                                       for a in req.apps])
        except catalog.CatalogError as e:
            raise HTTPException(422, str(e)) from e
        token = given_or_saved(req.github_token) if any(a["private"] for a in apps) else None
        if any(a["private"] for a in apps) and not token:
            raise HTTPException(422, "Private apps need a GitHub token: connect your GitHub account")

        app_names = [a["name"] for a in apps]
        sites = []
        taken = used_sites()
        for s in req.sites:
            unknown = set(s.apps) - set(app_names)
            if unknown:
                raise HTTPException(422, f"Site {s.name} uses apps not on the bench: {sorted(unknown)}")
            full = normalise_site(s.name)
            problem = (validation.site_name_problem(full, taken)
                       or validation.admin_password_problem(s.admin_password or "admin"))
            if problem:
                raise HTTPException(422, problem)
            taken[full] = req.name  # also catches duplicates within this request
            ordered = [a for a in app_names if a in s.apps]  # dependency order
            sites.append({"name": full, "apps": ordered, "admin_password": s.admin_password or "admin"})

        if not req.force:
            blockers = validation.blocking(run_preflight(req.frappe_version))
            if blockers:
                raise HTTPException(422, " ".join(blockers))
        check_custom_apps(apps, token, req.frappe_version)

        web, sio = store.allocate_ports()
        bench = store.save_bench({
            "name": req.name, "frappe_version": req.frappe_version, "mariadb": version["mariadb"],
            "web_port": web, "socketio_port": sio, "status": "creating",
            # ready-made image to start from (None: plain frappe/bench, set up from scratch)
            "image": catalog.prebuilt_image(req.frappe_version, apps),
            "apps": [{k: a[k] for k in ("name", "repo", "branch", "private")} for a in apps],
            "sites": [],
            **(extra or {}),
        })
        remember_branches(apps, req.frappe_version)
        args = {"bench": bench, "apps": apps, "sites": sites,
                "db_root_password": store.db_root_password(), "token": token}
        job = submit_plan(req.name, f"Create bench {req.name}", "create_bench_plan", args,
                          [store.db_root_password(), *appops.token_secrets(token)], kind="create")
        return {"bench": with_live_state(store.get_bench(req.name)), "job": job}

    def guarded(name: str) -> dict:
        bench = get_bench(name)
        if busy(name):
            raise HTTPException(409, "Another job is running on this bench; wait for it to finish")
        return bench

    @app.post("/api/benches/{name}/start")
    def start(name: str):
        bench = guarded(name)
        return submit_plan(name, f"Start {name}", "start_plan", {"bench": bench})

    @app.post("/api/benches/{name}/stop")
    def stop(name: str):
        bench = guarded(name)
        return submit(name, f"Stop {name}", plans.stop_plan(bench))

    @app.post("/api/benches/{name}/restart")
    def restart(name: str):
        bench = guarded(name)
        return submit(name, f"Restart {name}", plans.stop_plan(bench) + plans.start_plan(bench))

    @app.delete("/api/benches/{name}")
    def delete(name: str):
        bench = guarded(name)
        return submit(name, f"Delete {name}", plans.delete_bench_plan(bench, store.db_root_password()),
                      [store.db_root_password()])

    @app.post("/api/benches/{name}/apps")
    def add_app(name: str, req: AddApp):
        bench = guarded(name)
        try:
            app_ = catalog.resolve_app(req.app.model_dump(), bench["frappe_version"])
        except catalog.CatalogError as e:
            raise HTTPException(422, str(e)) from e
        present = {a["name"] for a in bench.get("apps", [])}
        missing = [d for d in app_["requires"] if d not in present]
        if missing:
            raise HTTPException(422, f"{app_['name']} needs {missing} on the bench first")
        token = given_or_saved(req.github_token) if app_["private"] else None
        if app_["private"] and not token:
            raise HTTPException(422, "Private apps need a GitHub token: connect your GitHub account")
        if app_["name"] in {a["name"] for a in bench.get("apps", [])}:
            raise HTTPException(409, f"{app_['name']} is already on this bench")
        check_custom_apps([app_], token, bench["frappe_version"])
        remember_branches([app_], bench["frappe_version"])
        sites = {s["name"] for s in bench.get("sites", [])}
        bad = set(req.install_on) - sites
        if bad:
            raise HTTPException(422, f"Unknown sites: {sorted(bad)}")
        return submit_plan(name, f"Add app {app_['name']}", "add_app_plan",
                           {"bench": bench, "app": app_, "install_on": req.install_on,
                            "token": token, "db_root_password": store.db_root_password()},
                           [*appops.token_secrets(token), store.db_root_password()])

    @app.post("/api/benches/{name}/new-app")
    def new_app(name: str, req: NewApp):
        """bench new-app, optionally with a new GitHub repository it is pushed to."""
        bench = guarded(name)
        spec = {k: (getattr(req, k) or "").strip() for k in
                ("name", "title", "description", "publisher", "email", "license", "branch")}
        problem = newapp.spec_problem(spec)
        if problem:
            raise HTTPException(422, problem)
        if spec["name"] in bench_app_names(bench):
            raise HTTPException(409, f"{spec['name']} is already on this bench")
        sites = {s["name"] for s in bench.get("sites", [])}
        bad = set(req.install_on) - sites
        if bad:
            raise HTTPException(422, f"Unknown sites: {sorted(bad)}")
        github, token = None, None
        if req.github:
            token = store.github_token()
            if not token:
                raise HTTPException(422, "Connect your GitHub account first (top right), or untick GitHub.")
            owner = req.github.owner.strip()
            if not re.match(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$", owner):
                raise HTTPException(422, "Pick the GitHub account or organisation for the repository.")
            github = {"owner": owner, "private": req.github.private}
        return submit_plan(name, f"New app {spec['name']}", "new_app_plan",
                           {"bench": bench, "spec": spec, "install_on": req.install_on,
                            "db_root_password": store.db_root_password(), "github": github, "token": token},
                           [*appops.token_secrets(token), store.db_root_password()])

    @app.post("/api/benches/{name}/sites")
    def add_site(name: str, req: SiteSpec):
        bench = guarded(name)
        site = normalise_site(req.name)
        problem = (validation.site_name_problem(site, used_sites())
                   or validation.admin_password_problem(req.admin_password or "admin"))
        if problem:
            raise HTTPException(409 if "already used" in problem else 422, problem)
        bench_apps = [a["name"] for a in bench.get("apps", [])]
        unknown = set(req.apps) - set(bench_apps)
        if unknown:
            raise HTTPException(422, f"Apps not on this bench: {sorted(unknown)}")
        spec = {"name": site, "apps": [a for a in bench_apps if a in req.apps],
                "admin_password": req.admin_password or "admin"}
        return submit_plan(name, f"Create site {site}", "add_site_plan",
                           {"bench": bench, "site": spec, "db_root_password": store.db_root_password()},
                           [store.db_root_password()])

    def get_site(bench: dict, site: str) -> dict:
        for s in bench.get("sites", []):
            if s["name"] == site:
                return s
        raise HTTPException(404, f"No site {site} on {bench['name']}")

    @app.post("/api/benches/{name}/sites/{site}/install-app")
    def install_app(name: str, site: str, req: InstallApp):
        bench = guarded(name)
        s = get_site(bench, site)
        if req.app not in {a["name"] for a in bench.get("apps", [])}:
            raise HTTPException(422, f"{req.app} is not on this bench; add it first")
        if req.app in s["apps"]:
            raise HTTPException(409, f"{req.app} is already installed on {site}")
        return submit_plan(name, f"Install {req.app} on {site}", "install_app_plan",
                           {"bench": bench, "site": site, "app": req.app,
                            "db_root_password": store.db_root_password()}, [store.db_root_password()])

    site_commands = {
        "migrate": ("Migrate {site}", "bench --site {site} migrate"),
        "backup": ("Back up {site}", "bench --site {site} backup --with-files\n"
                                     "ls -lh sites/{site}/private/backups | tail -n 5"),
        "clear-cache": ("Clear cache on {site}", "bench --site {site} clear-cache"),
        "build": ("Build assets", "bench build"),
    }

    # ----------------------------------------------------------------- site settings
    def require_running(bench: dict) -> str:
        container = plans.bench_container(bench["name"])
        if backend.container_state(container) != "running":
            raise HTTPException(409, "Start the bench first")
        return container

    def read_settings(bench: dict, site: str) -> dict:
        container = require_running(bench)
        code, out = backend.exec_output(container, site_settings.read_script(site))
        values = site_settings.parse_read(out) if code == 0 else None
        if values is None:
            raise HTTPException(500, "Could not read site settings: " + (out.strip()[-400:] or f"exit {code}"))
        return {"settings": site_settings.describe(), "values": values}

    @app.get("/api/benches/{name}/sites/{site}/settings")
    def get_settings(name: str, site: str):
        bench = get_bench(name)
        get_site(bench, site)
        return read_settings(bench, site)

    @app.post("/api/benches/{name}/sites/{site}/settings")
    def set_setting(name: str, site: str, req: SetSetting):
        bench = guarded(name)
        get_site(bench, site)
        if req.key not in site_settings.SETTINGS:
            raise HTTPException(422, f"Unknown setting {req.key}")
        container = require_running(bench)
        code, out = backend.exec_output(container, site_settings.set_script(site, req.key, req.value))
        if code != 0:
            raise HTTPException(500, out.strip()[-600:] or f"exit {code}")
        return read_settings(bench, site)

    @app.post("/api/benches/{name}/sites/{site}/open")
    def open_site(name: str, site: str, req: OpenSite):
        """URL that opens the site as the current browser user, or as Administrator
        when nobody is logged in yet."""
        bench = get_bench(name)
        get_site(bench, site)
        to = req.to if req.to.startswith("/") and not req.to.startswith("//") else "/app"
        base = plans.site_url(site, bench["web_port"])
        container = require_running(bench)
        code, out = backend.exec_output(container, site_settings.open_site_script(site))
        sid = site_settings.parse_sid(out) if code == 0 else None
        url = f"{base}/{site_settings.OPEN_HELPER_PATH}#to={quote(to)}"
        if sid:
            url += f"&sid={quote(sid)}"
        return {"url": url, "auto_login": bool(sid),
                "note": None if sid else (out.strip()[-300:] or "could not create a login session")}

    # ----------------------------------------------------------------- backups
    def site_backups(bench: dict, site: str) -> list[dict]:
        container = require_running(bench)
        code, out = backend.exec_output(container, backups.list_script(site))
        files = backups.parse_json_line(out) if code == 0 else None
        if files is None:
            raise HTTPException(500, "Could not list backups: " + (out.strip()[-300:] or f"exit {code}"))
        return backups.group(files)

    @app.get("/api/benches/{name}/sites/{site}/backups")
    def list_backups(name: str, site: str):
        bench = get_bench(name)
        get_site(bench, site)
        return {"backups": site_backups(bench, site), "dir": backups.backup_dir(site)}

    @app.get("/api/benches/{name}/sites/{site}/backups/{filename}")
    def download_backup(name: str, site: str, filename: str):
        bench = get_bench(name)
        get_site(bench, site)
        if not backups.BACKUP_FILE_RE.match(filename) or ".." in filename:
            raise HTTPException(422, "Invalid file name")
        require_running(bench)
        try:
            size, gen = backend.stream_file(plans.bench_container(name),
                                            f"{backups.backup_dir(site)}/{filename}")
        except FileNotFoundError as e:
            raise HTTPException(404, "Backup file not found") from e
        return StreamingResponse(gen, media_type="application/octet-stream", headers={
            "Content-Disposition": f'attachment; filename="{filename}"', "Content-Length": str(size)})

    TABLE_RE = re.compile(r"^[A-Za-z0-9_][\w .-]{0,62}$")
    SITE_KEY_RE = re.compile(r"^[A-Za-z0-9_=-]{16,200}$")  # Fernet key: url-safe base64

    def restore_opts(admin_password, mute_emails, disable_scheduler, migrate, encryption_key, skip_tables=()):
        if admin_password is not None and admin_password != "":
            problem = validation.admin_password_problem(admin_password)
            if problem:
                raise HTTPException(422, problem)
        tables = []
        for t in skip_tables or ():
            if not TABLE_RE.match(t or ""):
                raise HTTPException(422, f"Invalid table name {t!r}")
            tables.append(sqlcut.table_name(t))
        bad = sqlcut.protected(tables)
        if bad:
            raise HTTPException(422, "These tables are needed for the site to work and can't be left empty: "
                                     + ", ".join(bad))
        key = (encryption_key or "").strip() or None
        if tables and key:
            raise HTTPException(422, "A slim copy can't be made from an encrypted backup. "
                                     "Untick 'slim copy', or use a backup that isn't encrypted.")
        return backups.RestoreOptions(admin_password=admin_password or None, mute_emails=mute_emails,
                                      disable_scheduler=disable_scheduler, migrate=migrate,
                                      encryption_key=key, skip_tables=tuple(dict.fromkeys(tables)))

    @app.post("/api/benches/{name}/sites/{site}/restore")
    def restore_backup(name: str, site: str, req: RestoreRequest):
        bench = guarded(name)
        get_site(bench, site)
        match = next((b for b in site_backups(bench, site) if b["id"] == req.backup_id), None)
        if match is None:
            raise HTTPException(404, "Backup not found")
        opts = restore_opts(req.admin_password, req.mute_emails, req.disable_scheduler, req.migrate,
                            req.encryption_key, req.skip_tables)
        if opts.skip_tables and match.get("encrypted"):
            raise HTTPException(422, "This backup is encrypted, so a slim copy can't be made from it.")
        pw = store.db_root_password()
        return submit(name, f"Restore {site} from {req.backup_id[:15]}",
                      backups.restore_existing_plan(bench, site, match, pw, opts, req.with_files),
                      [pw, opts.encryption_key, opts.admin_password if opts.admin_password != "admin" else None])

    @app.post("/api/benches/{name}/restore-upload")
    def restore_upload(
        name: str,
        site: str = Form(...),
        new_site: bool = Form(False),
        database: UploadFile = File(...),
        public_files: UploadFile | None = File(None),
        private_files: UploadFile | None = File(None),
        admin_password: str = Form("admin"),
        mute_emails: bool = Form(True),
        disable_scheduler: bool = Form(True),
        migrate: bool = Form(True),
        encryption_key: str = Form(""),
        skip_tables: str = Form(""),
        site_encryption_key: str = Form(""),
    ):
        """Upload a backup (e.g. downloaded from Frappe Cloud) and restore it into a new
        or existing site of this bench."""
        import tarfile
        import uuid as _uuid

        bench = guarded(name)
        target = normalise_site(site)
        if new_site:
            problem = validation.site_name_problem(target, used_sites())
            if problem:
                raise HTTPException(422, problem)
        else:
            get_site(bench, target)
        if not (database.filename or "").endswith((".sql.gz", ".sql")):
            raise HTTPException(422, "The database file must be a .sql.gz (or .sql) backup")
        for f, label in ((public_files, "Public files"), (private_files, "Private files")):
            if f is not None and f.filename and not f.filename.endswith((".tar", ".tgz", ".tar.gz")):
                raise HTTPException(422, f"{label} must be a .tar or .tgz backup")
        try:
            tables = json.loads(skip_tables) if skip_tables.strip() else []
            assert isinstance(tables, list)
        except (ValueError, AssertionError) as e:
            raise HTTPException(422, "skip_tables must be a JSON list of table names") from e
        opts = restore_opts(admin_password, mute_emails, disable_scheduler, migrate, encryption_key, tables)
        site_key = site_encryption_key.strip()
        if site_key and not SITE_KEY_RE.match(site_key):
            raise HTTPException(422, "site_encryption_key doesn't look like a Frappe encryption key")
        opts.site_encryption_key = site_key or None
        require_running(bench)

        upload_id = _uuid.uuid4().hex[:12]
        updir = store.data_dir / "uploads"
        updir.mkdir(exist_ok=True)
        tar_path = updir / f"{upload_id}.tar"
        names: dict[str, str] = {}
        try:
            with tarfile.open(tar_path, "w") as tf:
                for key, up, default in (("database", database, "database.sql.gz"),
                                         ("public", public_files, "files.tar"),
                                         ("private", private_files, "private-files.tar")):
                    if up is None or not up.filename:
                        continue
                    fname = re.sub(r"[^\w.-]", "_", up.filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]) or default
                    if key == "database" and not fname.endswith((".sql.gz", ".sql")):
                        fname = default
                    up.file.seek(0, 2)
                    info = tarfile.TarInfo(fname)
                    info.size, info.mode, info.uid, info.gid = up.file.tell(), 0o644, 1000, 1000
                    info.uname = info.gname = "frappe"
                    info.mtime = int(time.time())
                    up.file.seek(0)
                    tf.addfile(info, up.file)
                    names[key] = fname
        except Exception:
            tar_path.unlink(missing_ok=True)
            raise
        pw = store.db_root_password()
        title = f"Restore {'new site ' if new_site else ''}{target} from upload"
        return submit(name, title,
                      backups.restore_upload_plan(bench, target, new_site, upload_id, names, pw, opts),
                      [pw, opts.encryption_key, opts.site_encryption_key,
                       opts.admin_password if opts.admin_password != "admin" else None])

    @app.post("/api/benches/{name}/sites/{site}/admin-password")
    def admin_password(name: str, site: str, req: AdminPassword):
        bench = guarded(name)
        get_site(bench, site)
        container = require_running(bench)
        code, out = backend.exec_output(container, site_settings.admin_password_script(site, req.password))
        if code != 0:
            raise HTTPException(500, out.replace(req.password, "******").strip()[-600:] or f"exit {code}")
        return {"ok": True}

    @app.post("/api/benches/{name}/sites/{site}/{op}")
    def site_op(name: str, site: str, op: str):
        if op not in site_commands:
            raise HTTPException(404, f"Unknown operation {op}")
        bench = guarded(name)
        get_site(bench, site)
        title, cmd = site_commands[op]
        q = shlex.quote(site)
        return submit(name, title.format(site=site), plans.site_command_plan(bench, title.format(site=site),
                                                                            cmd.format(site=q)))

    @app.post("/api/benches/{name}/command")
    def run_command(name: str, req: RunCommand):
        bench = guarded(name)
        cmd = req.command.strip()
        if not cmd.startswith("bench "):
            raise HTTPException(422, "Only bench commands can be run here (start with 'bench ')")
        if "\n" in cmd:
            raise HTTPException(422, "One command at a time")
        return submit(name, cmd, plans.site_command_plan(bench, cmd, cmd))

    # ----------------------------------------------------------------- apps (git)
    def bench_app_names(bench: dict) -> list[str]:
        return ["frappe"] + [a["name"] for a in bench.get("apps", [])]

    def check_app(bench: dict, app: str) -> None:
        if not appops.APP_RE.match(app) or app not in bench_app_names(bench):
            raise HTTPException(404, f"No app {app} on {bench['name']}")

    def check_mode(mode: str) -> None:
        if mode not in ("skip", "stash"):
            raise HTTPException(422, "local_changes must be 'skip' or 'stash'")

    @app.get("/api/benches/{name}/apps/status")
    def apps_status(name: str):
        bench = get_bench(name)
        container = require_running(bench)
        code, out = backend.exec_output(container, appops.status_script())
        apps = appops.parse_status(out) if code == 0 else None
        if apps is None:
            raise HTTPException(500, "Could not read the apps: " + (out.strip()[-300:] or f"exit {code}"))
        sites = bench.get("sites", [])
        for a in apps:
            a["sites"] = [s["name"] for s in sites if a["name"] == "frappe" or a["name"] in s["apps"]]
        return {"apps": apps}

    @app.get("/api/benches/{name}/apps/dependencies")
    def apps_dependencies(name: str):
        """What the bench's apps need from each other (read from their code), the install
        order, cycles, and what the developers should change (depscan.py)."""
        bench = get_bench(name)
        container = require_running(bench)
        script = f"cd {plans.BENCH_DIR}\npython3 - <<'BENCHDESK_DEPSCAN'\n{plans.DEPSCAN_SRC}\nBENCHDESK_DEPSCAN\n"
        code, out = backend.exec_output(container, script)
        line = next((x for x in out.splitlines() if x.startswith("DEPSCAN_JSON ")), None)
        if code != 0 or line is None:
            raise HTTPException(500, "Could not read the apps' code: " + (out.strip()[-300:] or f"exit {code}"))
        return json.loads(line[len("DEPSCAN_JSON "):])

    @app.post("/api/benches/{name}/apps/{app_name}/branches")
    def app_branches(name: str, app_name: str, req: TokenOnly):
        bench = get_bench(name)
        check_app(bench, app_name)
        github_token = token_for_apps(bench, [app_name], req.github_token)
        container = require_running(bench)
        code, out = backend.exec_output(container, appops.branches_script(app_name, github_token))
        if code != 0:
            msg = out.strip()[-300:]
            if github_token:
                msg = msg.replace(github_token, "******")
            raise HTTPException(502, "Could not list branches (private repo? add a GitHub token): " + msg)
        return {"branches": [b for b in out.split() if appops.BRANCH_RE.match(b)][:500]}

    @app.post("/api/benches/{name}/apps/update")
    def update_apps(name: str, req: UpdateApps):
        bench = guarded(name)
        check_mode(req.local_changes)
        apps = req.apps or bench_app_names(bench)
        for a in apps:
            check_app(bench, a)
        title = f"Update {apps[0]}" if len(apps) == 1 else f"Update {len(apps)} apps"
        token = token_for_apps(bench, apps, req.github_token)
        return submit_plan(name, title, "appops.update_plan",
                           {"bench": bench, "apps": apps, "local_changes": req.local_changes, "token": token},
                           appops.token_secrets(token))

    @app.post("/api/benches/{name}/apps/{app_name}/switch-branch")
    def switch_branch(name: str, app_name: str, req: SwitchBranch):
        bench = guarded(name)
        check_app(bench, app_name)
        check_mode(req.local_changes)
        branch = req.branch.strip()
        problem = appops.branch_problem(branch)
        if problem:
            raise HTTPException(422, problem)
        token = token_for_apps(bench, [app_name], req.github_token)
        return submit(name, f"Switch {app_name} to {branch}",
                      appops.switch_branch_plan(bench, app_name, branch, req.local_changes, token),
                      appops.token_secrets(token))

    @app.post("/api/benches/{name}/sites/{site}/uninstall-app/{app_name}")
    def uninstall_app(name: str, site: str, app_name: str, req: UninstallApp):
        bench = guarded(name)
        s = get_site(bench, site)
        check_app(bench, app_name)
        if app_name == "frappe":
            raise HTTPException(422, "frappe can't be uninstalled from a site")
        if app_name not in s["apps"]:
            raise HTTPException(409, f"{app_name} is not installed on {site}")
        needs = [a for a in appops.dependents(bench, app_name) if a in s["apps"]]
        if needs:
            raise HTTPException(409, f"Uninstall {', '.join(needs)} first: it needs {app_name}")
        return submit(name, f"Uninstall {app_name} from {site}", appops.uninstall_plan(bench, site, app_name, req.backup))

    @app.delete("/api/benches/{name}/apps/{app_name}")
    def remove_app(name: str, app_name: str):
        bench = guarded(name)
        check_app(bench, app_name)
        if app_name == "frappe":
            raise HTTPException(422, "frappe can't be removed from a bench")
        on = [s["name"] for s in bench.get("sites", []) if app_name in s["apps"]]
        if on:
            raise HTTPException(409, f"{app_name} is installed on {', '.join(on)}; uninstall it there first")
        needs = appops.dependents(bench, app_name)
        if needs:
            raise HTTPException(409, f"Remove {', '.join(needs)} first: it needs {app_name}")
        return submit(name, f"Remove {app_name} from {name}", appops.remove_plan(bench, app_name))

    @app.get("/api/benches/{name}/logs")
    def bench_logs(name: str, lines: int = 300):
        get_bench(name)
        lines = max(10, min(lines, 2000))
        code, out = backend.exec_output(plans.bench_container(name),
                                        f"tail -n {lines} {plans.START_LOG} 2>/dev/null || true")
        return {"lines": out.splitlines() if code == 0 else []}

    # ----------------------------------------------------------------- jobs
    @app.get("/api/jobs")
    def list_jobs(bench: str | None = None, limit: int = 30):
        return [public_job(j) for j in store.list_jobs(bench, limit=min(limit, 200))]

    @app.get("/api/jobs/{job_id}")
    def job_detail(job_id: str):
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(404, "No such job")
        return public_job(job)

    @app.get("/api/jobs/{job_id}/log")
    def job_log(job_id: str, tail: int | None = None):
        if store.get_job(job_id) is None:
            raise HTTPException(404, "No such job")
        return {"lines": runner.read_log(job_id, tail=tail if tail and tail > 0 else None)}

    def failed_job(job_id: str) -> dict:
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(404, "No such job")
        return job

    def job_missing(job: dict) -> tuple[dict | None, dict]:
        empty = {"apps": [], "doctypes": []}
        bench = store.get_bench(job["bench"])
        if bench is None or job["status"] not in ("failed", "cancelled"):
            return bench, empty
        return bench, fixes.missing_apps(runner.read_log(job["id"]), bench, store.custom_apps())

    @app.get("/api/jobs/{job_id}/missing-apps")
    def missing_apps(job_id: str):
        """Apps a failed job lacked (an app needs them), and whether BenchDesk can add them."""
        return job_missing(failed_job(job_id))[1]

    @app.post("/api/jobs/{job_id}/add-missing")
    def add_missing(job_id: str, req: AddMissing):
        """Add the apps a failed job lacked to its bench, then retry the job."""
        job = failed_job(job_id)
        if job["status"] not in ("failed", "cancelled"):
            raise HTTPException(409, "Only a failed job can be fixed and retried")
        bench, found = job_missing(job)
        if bench is None:
            raise HTTPException(404, f"The bench {job['bench']} is gone")
        guarded(bench["name"])
        offer = {o["name"]: o for o in found["apps"] if o["add"]}
        names = req.apps or list(offer)
        unknown = [n for n in names if n not in offer]
        if not names or unknown:
            raise HTTPException(422, f"Can't add {', '.join(unknown)} from here: add it on the Apps tab"
                                if unknown else "Nothing to add: this job didn't stop for a missing app")
        try:
            resolved = [catalog.resolve_app(offer[n]["add"], bench["frappe_version"]) for n in names]
        except catalog.CatalogError as e:
            raise HTTPException(422, str(e)) from e
        present = set(bench_app_names(bench))
        chosen = {a["name"] for a in resolved}
        for a in resolved:
            lacking = [d for d in a["requires"] if d not in present and d not in chosen]
            if lacking:
                raise HTTPException(422, f"{a['name']} needs {', '.join(lacking)} too; add it as well")
        try:
            resolved = catalog.order_apps([{**a, "requires": [d for d in a["requires"] if d in chosen]}
                                           for a in resolved])
        except catalog.CatalogError as e:
            raise HTTPException(422, str(e)) from e
        token = given_or_saved(req.github_token) if any(a["private"] for a in resolved) else None
        if any(a["private"] for a in resolved) and not token:
            raise HTTPException(422, "Private apps need a GitHub token: connect your GitHub account")
        check_custom_apps(resolved, token, bench["frappe_version"])
        remember_branches(resolved, bench["frappe_version"])
        title = f"Add {', '.join(a['name'] for a in resolved)} and retry"
        return submit_plan(bench["name"], title, "add_apps_then_retry_plan",
                           {"bench": bench, "apps": resolved, "job_id": job_id, "token": token},
                           appops.token_secrets(token), extra={"retries": job_id})

    @app.post("/api/jobs/{job_id}/retry")
    def retry(job_id: str):
        try:
            return public_job(runner.retry(job_id))
        except KeyError as e:
            raise HTTPException(404, "No such job") from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        try:
            return public_job(runner.cancel(job_id))
        except KeyError as e:
            raise HTTPException(404, "No such job") from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.websocket("/api/jobs/{job_id}/stream")
    async def stream(ws: WebSocket, job_id: str):
        await ws.accept()
        job = store.get_job(job_id)
        if job is None:
            await ws.close(code=4404)
            return
        q = runner.subscribe(job_id)
        try:
            await ws.send_json({"type": "job", "job": public_job(store.get_job(job_id))})
            await ws.send_json({"type": "backlog", "lines": runner.read_log(job_id)})
            while True:
                event = await q.get()
                await ws.send_json(event)
        except WebSocketDisconnect:
            pass
        finally:
            runner.unsubscribe(job_id, q)

    # ----------------------------------------------------------------- UI
    ui_dir = Path(os.environ.get("BENCHDESK_UI", Path(__file__).resolve().parents[2] / "ui" / "dist"))
    if ui_dir.is_dir():
        app.mount("/", UIFiles(directory=ui_dir, html=True), name="ui")

    return app


def run() -> None:
    import uvicorn

    uvicorn.run(create_app(), host="0.0.0.0", port=int(os.environ.get("BENCHDESK_PORT", "8800")))


if __name__ == "__main__":
    run()
