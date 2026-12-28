import os
import time

import pytest
from fastapi.testclient import TestClient

from benchdesk import catalog, plans
from benchdesk.docker_backend import PortInUse
from benchdesk.main import create_app
from benchdesk.store import Store


class FakeBackend:
    """Records what the agent asks Docker to do."""

    def __init__(self):
        self.calls = []
        self.scripts = []
        self.fail_on = None          # substring of a script that should fail once
        self.busy_ports = set()
        self.containers = {}

    def ping(self):
        return {"ok": True, "version": "fake"}

    def system_info(self):
        return getattr(self, "info", {"ok": True, "version": "fake", "mem_total": 8 * 1024 ** 3, "cpus": 4,
                                      "arch": "x86_64", "images": {"frappe/bench": True}})

    def container_state(self, name):
        return self.containers.get(name, "missing")

    def http_ok(self, host, port):
        return False

    def ensure_network(self, log):
        self.calls.append("network")

    def ensure_mariadb(self, version, pw, log):
        self.calls.append(f"mariadb:{version}")

    def ensure_bench_containers(self, bench, log):
        if bench["web_port"] in self.busy_ports:
            raise PortInUse("port is already allocated")
        self.calls.append(f"containers:{bench['name']}:{bench['web_port']}")
        self.containers[plans.bench_container(bench["name"])] = "running"

    def start_existing_containers(self, bench, log):
        self.calls.append(f"start:{bench}")

    def stop_bench_containers(self, bench, log):
        self.calls.append(f"stop:{bench}")
        self.containers[plans.bench_container(bench)] = "exited"

    def remove_bench(self, bench, log):
        self.calls.append(f"remove:{bench}")

    def exec_stream(self, container, script, user, log, env=None, pidfile=None):
        self.scripts.append((container, user, script, env))
        block_on = getattr(self, "block_on", None)
        if block_on and block_on in script:
            import threading as _t
            self.cancel_event = getattr(self, "cancel_event", None) or _t.Event()
            self.started_event.set()
            if self.cancel_event.wait(5):
                log("Terminated")
                self.block_on = None
                return 143
        log(f"ran {script.splitlines()[-1][:60]}")
        log("secret-pw-123 should be masked")
        if self.fail_on and self.fail_on in script:
            self.fail_on = None
            return 1
        return 0

    def bench_stats(self, bench):
        return {"running": True, "cpu": 12.5, "mem": 1_500_000_000, "uptime": 120,
                "processes": {"web": True, "socketio": True, "worker": False, "schedule": True, "watch": True}}

    def volume_sizes(self, max_age=120):
        return {plans.bench_volume(n[len("benchdesk-"):]): 4_000_000_000
                for n, st in self.containers.items() if n.startswith("benchdesk-")}

    def cancel_exec(self, container, pidfile):
        self.cancelled_pidfile = pidfile
        if getattr(self, "cancel_event", None):
            self.cancel_event.set()

    def put_tar(self, container, dest, tar_path, log):
        import tarfile as _tf
        with _tf.open(tar_path) as tf:
            self.put = {"container": container, "dest": dest, "names": tf.getnames()}
        log("Copied")

    def stream_file(self, container, path):
        if not path.endswith("-database.sql.gz"):
            raise FileNotFoundError(path)
        data = b"x" * 3000
        return len(data), iter([data[:1000], data[1000:]])

    def exec_output(self, container, script, user="frappe"):
        self.outputs = getattr(self, "outputs", []) + [script]
        if "private/backups" in script and "os.listdir" in script:
            import json as _j
            files = getattr(self, "backup_files", [
                {"name": "20261203_101500-a_localhost-database.sql.gz", "size": 1000, "mtime": 2},
                {"name": "20261203_101500-a_localhost-files.tar", "size": 500, "mtime": 2},
                {"name": "20261203_101500-a_localhost-private-files.tar", "size": 300, "mtime": 2},
                {"name": "20261203_101500-a_localhost-site_config_backup.json", "size": 10, "mtime": 2},
                {"name": "20261201_090000-a_localhost-database.sql.gz", "size": 900, "mtime": 1},
                {"name": "notes.txt", "size": 1, "mtime": 1}])
            return 0, "BENCHDESK_JSON " + _j.dumps(files)
        if "site_state" in script and "BENCHDESK_SID" not in script:
            return 0, 'ok:["frappe", "erpnext", "hrms"]\n'

        if "BENCHDESK_JSON" in script:
            import json as _j
            vals = getattr(self, "site_values", {"developer_mode": True, "server_script_enabled": False,
                                                  "maintenance_mode": False, "mute_emails": False,
                                                  "allow_tests": False, "scheduler": True})
            return 0, "noise\nBENCHDESK_JSON " + _j.dumps(vals) + "\n"
        if "BENCHDESK_SID" in script:
            return 0, "warning: x\nBENCHDESK_SID abc123sid\n"
        return 0, "line1\nline2\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    from benchdesk import gitrepo, validation
    monkeypatch.setattr(validation, "check_repo",
                        lambda repo, branch, token=None, timeout=25: {"ok": True, "message": "ok"})
    monkeypatch.setattr(gitrepo, "compat_problem", lambda *a, **k: None)  # no network in tests
    store = Store(tmp_path)
    store.setting("db_root_password", lambda: "secret-pw-123")
    backend = FakeBackend()
    app = create_app(store=store, backend=backend)
    with TestClient(app, base_url="http://localhost:8800") as client:
        yield client, store, backend


def wait_job(client, job_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


# --------------------------------------------------------------------------- catalog

def test_order_apps_puts_dependencies_first():
    apps = [catalog.resolve_app(n, "version-16") for n in ["india_compliance", "hrms", "erpnext"]]
    assert [a["name"] for a in catalog.order_apps(apps)][0] == "erpnext"


def test_missing_dependency_is_rejected():
    with pytest.raises(catalog.CatalogError, match="needs erpnext"):
        catalog.order_apps([catalog.resolve_app("hrms", "version-15")])


def test_branch_follows_frappe_version():
    assert catalog.resolve_app("erpnext", "version-15")["branch"] == "version-15"
    assert catalog.resolve_app("erpnext", "version-16")["branch"] == "version-16"


def test_custom_app_needs_repo():
    with pytest.raises(catalog.CatalogError):
        catalog.resolve_app({"name": "jewellery_erpnext"}, "version-16")
    app = catalog.resolve_app({"name": "jewellery_erpnext", "repo": "https://github.com/me/jewellery_erpnext",
                               "branch": "develop", "requires": ["erpnext"]}, "version-16")
    assert app["branch"] == "develop" and app["requires"] == ["erpnext"]


# --------------------------------------------------------------------------- plans

def test_create_plan_shape():
    bench = {"name": "demo", "frappe_version": "version-16", "web_port": 8001, "socketio_port": 9001}
    apps = catalog.order_apps([catalog.resolve_app(n, "version-16") for n in ["erpnext", "hrms"]])
    steps = plans.create_bench_plan(bench, apps, [{"name": "a.localhost", "apps": ["erpnext", "hrms"]}], "pw")
    names = [s.name for s in steps]
    assert names[:3] == ["Create Docker network", "Start MariaDB 11.8", "Create bench containers"]
    assert "bench init (version-16)" in names
    assert names.index("Get app erpnext (version-16)") < names.index("Get app hrms (version-16)")
    assert names.index("Create site a.localhost") < names.index("Install erpnext on a.localhost")
    init = next(s for s in steps if s.name.startswith("bench init"))
    assert "--skip-redis-config-generation" in init.script
    site = next(s for s in steps if s.name == "Create site a.localhost")
    assert "--mariadb-user-host-login-scope=%" in site.script
    conf = next(s for s in steps if s.name.startswith("Point bench"))
    assert "benchdesk-mariadb-11-8" in conf.script and "benchdesk-demo-redis" in conf.script
    assert "sed -i '/redis/d' Procfile" in conf.script


def test_private_repo_token_is_injected_and_removed():
    app = {"name": "x", "repo": "https://github.com/me/x", "branch": "main", "private": True}
    step = plans.get_app_step(app, "tok")
    assert "x-access-token:tok@github.com" in step.script
    assert "remote set-url upstream https://github.com/me/x" in step.script


def test_scripts_are_valid_bash(tmp_path):
    import subprocess
    bench = {"name": "demo", "frappe_version": "version-15", "web_port": 8001, "socketio_port": 9001}
    apps = [catalog.resolve_app("erpnext", "version-15")]
    steps = plans.create_bench_plan(bench, apps, [{"name": "a.localhost", "apps": ["erpnext"]}], "p'w")
    steps += plans.start_plan(bench) + plans.delete_bench_plan({**bench, "sites": [{"name": "a.localhost"}]}, "pw")
    for s in steps:
        if s.kind == "exec":
            r = subprocess.run(["bash", "-n"], input=s.script, text=True, capture_output=True)
            assert r.returncode == 0, (s.name, r.stderr)


# --------------------------------------------------------------------------- API

def test_create_bench_end_to_end(env):
    client, store, backend = env
    r = client.post("/api/benches", json={
        "name": "gepl", "frappe_version": "version-16",
        "apps": [{"name": "erpnext"}, {"name": "india_compliance"}],
        "sites": [{"name": "gepl", "apps": ["india_compliance", "erpnext"]}],
    })
    assert r.status_code == 201, r.text
    job = wait_job(client, r.json()["job"]["id"])
    assert job["status"] == "done", job
    bench = client.get("/api/benches/gepl").json()
    assert bench["status"] == "running"
    assert bench["sites"][0]["name"] == "gepl.localhost"
    assert bench["sites"][0]["apps"] == ["erpnext", "india_compliance"]
    assert bench["sites"][0]["url"] == "http://gepl.localhost:8001"
    assert bench["vscode_uri"].startswith("vscode://vscode-remote/attached-container+")
    # exec steps get the ports at run time
    assert backend.scripts[0][3]["BENCHDESK_WEB_PORT"] == "8001"
    # secrets never reach the log
    log = "\n".join(client.get(f"/api/jobs/{job['id']}").json() and
                    store.log_path(job["id"]).read_text().splitlines())
    assert "secret-pw-123" not in log and "******" in log


def test_failed_step_then_retry_resumes(env):
    client, store, backend = env
    backend.fail_on = "bench get-app"
    r = client.post("/api/benches", json={"name": "retry", "frappe_version": "version-15",
                                         "apps": [{"name": "erpnext"}]})
    job = wait_job(client, r.json()["job"]["id"])
    assert job["status"] == "failed" and "Get app erpnext" in job["error"]
    assert client.get("/api/benches/retry").json()["status"] == "error"
    ran_before = len(backend.scripts)
    client.post(f"/api/jobs/{job['id']}/retry")
    job = wait_job(client, job["id"])
    assert job["status"] == "done"
    # resumed: bench init was not run again
    rerun = [s[2] for s in backend.scripts[ran_before:]]
    assert not any("bench init" in s for s in rerun)


def test_port_clash_moves_to_next_port(env):
    client, store, backend = env
    backend.busy_ports = {8001}
    r = client.post("/api/benches", json={"name": "ports", "frappe_version": "version-16"})
    wait_job(client, r.json()["job"]["id"])
    b = client.get("/api/benches/ports").json()
    assert b["web_port"] == 8002 and b["socketio_port"] == 9002


def test_validation(env):
    client, *_ = env
    assert client.post("/api/benches", json={"name": "Bad Name", "frappe_version": "version-16"}).status_code == 422
    assert client.post("/api/benches", json={"name": "ok", "frappe_version": "version-9"}).status_code == 422
    r = client.post("/api/benches", json={"name": "ok2", "frappe_version": "version-16",
                                          "apps": [{"name": "hrms"}]})
    assert r.status_code == 422 and "needs erpnext" in r.json()["detail"]
    r = client.post("/api/benches", json={"name": "ok3", "frappe_version": "version-16",
                                          "sites": [{"name": "s", "apps": ["erpnext"]}]})
    assert r.status_code == 422


def test_add_site_install_app_and_command(env):
    client, store, backend = env
    r = client.post("/api/benches", json={"name": "b1", "frappe_version": "version-16",
                                         "apps": [{"name": "erpnext"}, {"name": "crm"}]})
    wait_job(client, r.json()["job"]["id"])
    j = client.post("/api/benches/b1/sites", json={"name": "one", "apps": ["erpnext"]}).json()
    wait_job(client, j["id"])
    j = client.post("/api/benches/b1/sites/one.localhost/install-app", json={"app": "crm"}).json()
    wait_job(client, j["id"])
    assert client.get("/api/benches/b1").json()["sites"][0]["apps"] == ["erpnext", "crm"]
    assert client.post("/api/benches/b1/command", json={"command": "rm -rf /"}).status_code == 422
    j = client.post("/api/benches/b1/command", json={"command": "bench version"}).json()
    assert wait_job(client, j["id"])["status"] == "done"
    j = client.post("/api/benches/b1/sites/one.localhost/migrate").json()
    assert wait_job(client, j["id"])["status"] == "done"


def test_stop_and_delete(env):
    client, store, backend = env
    r = client.post("/api/benches", json={"name": "gone", "frappe_version": "version-16"})
    wait_job(client, r.json()["job"]["id"])
    wait_job(client, client.post("/api/benches/gone/stop").json()["id"])
    assert client.get("/api/benches/gone").json()["status"] == "stopped"
    wait_job(client, client.delete("/api/benches/gone").json()["id"])
    assert client.get("/api/benches/gone").status_code == 404
    assert "remove:gone" in backend.calls


def test_websocket_streams_backlog(env):
    client, store, backend = env
    r = client.post("/api/benches", json={"name": "ws", "frappe_version": "version-16"})
    job = wait_job(client, r.json()["job"]["id"])
    with client.websocket_connect(f"ws://localhost:8800/api/jobs/{job['id']}/stream") as ws:
        first = ws.receive_json()
        assert first["type"] == "job"
        backlog = ws.receive_json()
        assert backlog["type"] == "backlog" and any("Done" in l for l in backlog["lines"])


def test_restart_marks_interrupted_job_and_stopped_bench(tmp_path):
    store = Store(tmp_path)
    store.save_bench({"name": "half", "frappe_version": "version-16", "web_port": 8001,
                      "socketio_port": 9001, "status": "creating", "apps": [], "sites": []})
    store.save_bench({"name": "was-up", "frappe_version": "version-16", "web_port": 8002,
                      "socketio_port": 9002, "status": "running", "apps": [], "sites": []})
    store.save_job({"id": "j1", "bench": "half", "kind": "create", "status": "running",
                    "created": time.time(), "current": 5, "steps": [{"name": "x", "status": "running"}]})
    backend = FakeBackend()  # no containers running, as after a reboot
    with TestClient(create_app(store=store, backend=backend), base_url="http://localhost:8800") as client:
        job = client.get("/api/jobs/j1").json()
        assert job["status"] == "failed" and "Retry" in job["error"]
        assert client.get("/api/benches/half").json()["status"] == "error"
        assert client.get("/api/benches/was-up").json()["status"] == "stopped"


def test_partial_downloads_and_sites_are_redone():
    app = catalog.resolve_app("erpnext", "version-16")
    s = plans.get_app_step(app).script
    assert "sites/apps.txt" in s and "rm -rf apps/erpnext" in s
    s = plans.new_site_step("a.localhost", "pw").script
    assert "site_state" in s and "$FORCE" in s and "list-apps" not in s


def test_configure_removes_old_procfile_first():
    bench = {"name": "d", "frappe_version": "version-15", "web_port": 8001, "socketio_port": 9001}
    s = plans.configure_step(bench, "db").script
    assert s.index("rm -f Procfile") < s.index("bench setup procfile")


def test_retry_uses_fixed_script_for_old_job(env):
    client, store, backend = env
    backend.fail_on = "bench setup procfile"
    r = client.post("/api/benches", json={"name": "old", "frappe_version": "version-15"})
    job = wait_job(client, r.json()["job"]["id"])
    assert job["status"] == "failed"
    # simulate a job saved by the previous agent version: no plan, old script
    raw = store.get_job(job["id"])
    raw["plan"] = None
    for st in raw["steps"]:
        st["script"] = st.get("script", "").replace("rm -f Procfile\n", "")
    store.save_job(raw)
    client.post(f"/api/jobs/{job['id']}/retry")
    assert wait_job(client, job["id"])["status"] == "done"
    configure_runs = [s[2] for s in backend.scripts if "bench setup procfile" in s[2]]
    assert "rm -f Procfile" in configure_runs[-1]


def test_db_client_tls_disabled_where_sql_cli_runs():
    bench = {"name": "d", "frappe_version": "version-15", "web_port": 8001, "socketio_port": 9001}
    for step in (plans.configure_step(bench, "db"), plans.new_site_step("a.localhost", "pw"),
                 plans.ensure_toolchain_step({"python": "3.11", "node": "20"})):
        assert "skip-ssl" in step.script and ".my.cnf" in step.script


def test_error_line_is_extracted():
    from benchdesk.jobs import find_error_line
    lines = ["Traceback (most recent call last):", '  File "x.py"',
             "ERROR 2026 (HY000): TLS/SSL error: SSL is required, but the server does not support it",
             "frappe.exceptions.CommandFailedError: Command failed"]
    assert find_error_line(lines).startswith("ERROR 2026")
    assert find_error_line(["boom", "ModuleNotFoundError: No module named 'x'"]).startswith("ModuleNotFoundError")


def test_site_state_detects_broken_and_finished_sites(tmp_path):
    """Run the real site_state bash function against a fake `mariadb` client."""
    import json as _json
    import os
    import subprocess
    bench = tmp_path / "bench"
    (bench / "sites" / "s.localhost").mkdir(parents=True)
    (bench / "sites" / "common_site_config.json").write_text(_json.dumps({"db_host": "db"}))
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    mariadb = fakebin / "mariadb"
    mariadb.write_text('#!/bin/bash\ncase "$FAKE_DB" in\n  empty) echo "ERROR 1146 (42S02): Table doesn\'t exist" >&2; exit 1 ;;\n'
                       '  frappe) echo \'["frappe"]\' ;;\n  erpnext) echo \'["frappe", "erpnext"]\' ;;\nesac\n')
    mariadb.chmod(0o755)

    def state(fake_db, with_config=True):
        cfg = bench / "sites" / "s.localhost" / "site_config.json"
        if with_config:
            cfg.write_text(_json.dumps({"db_name": "_abc", "db_password": "p w"}))
        elif cfg.exists():
            cfg.unlink()
        script = plans.SITE_STATE_FN + "\nsite_state s.localhost\n"
        env = dict(os.environ, PATH=f"{fakebin}:{os.environ['PATH']}", FAKE_DB=fake_db)
        return subprocess.run(["bash", "-c", script], cwd=bench, env=env, capture_output=True,
                              text=True).stdout.strip()

    assert state("frappe", with_config=False) == "missing"
    assert state("empty") == "broken"
    assert state("frappe").startswith("ok:")
    assert '"erpnext"' in state("erpnext")


def test_install_step_repairs_half_created_site():
    s = plans.install_app_step("a.localhost", "erpnext", "pw").script
    assert "new-site a.localhost --force" in s
    assert s.index("site_state") < s.index("install-app erpnext")
    s = plans.install_app_step("a.localhost", "erpnext").script
    assert "new-site a.localhost --force" not in s and "exit 1" in s


def test_retry_rebuilds_steps_for_first_version_create_job(env):
    client, store, backend = env
    backend.fail_on = "install-app erpnext"
    r = client.post("/api/benches", json={"name": "v1job", "frappe_version": "version-15",
                                         "apps": [{"name": "erpnext"}],
                                         "sites": [{"name": "v1job", "apps": ["erpnext"]}]})
    job = wait_job(client, r.json()["job"]["id"])
    assert job["status"] == "failed" and "Install erpnext" in job["error"]
    # make it look like a job from the first agent version: no plan, old install script
    raw = store.get_job(job["id"])
    raw.pop("plan", None)
    for st in raw["steps"]:
        if st["name"].startswith("Install erpnext"):
            st["script"] = "bench --site v1job.localhost install-app erpnext"
    store.save_job(raw)
    client.post(f"/api/jobs/{job['id']}/retry")
    assert wait_job(client, job["id"])["status"] == "done"
    install_runs = [s[2] for s in backend.scripts if "install-app erpnext" in s[2]]
    assert "site_state" in install_runs[-1] and "new-site v1job.localhost --force" in install_runs[-1]
    assert "latest step definitions" in store.log_path(job["id"]).read_text()


def test_site_settings_read_and_toggle(env):
    client, store, backend = env
    r = client.post("/api/benches", json={"name": "st", "frappe_version": "version-15",
                                         "apps": [{"name": "erpnext"}], "sites": [{"name": "st", "apps": ["erpnext"]}]})
    wait_job(client, r.json()["job"]["id"])
    got = client.get("/api/benches/st/sites/st.localhost/settings").json()
    assert got["values"]["developer_mode"] is True
    assert {x["key"] for x in got["settings"]} >= {"developer_mode", "server_script_enabled", "scheduler",
                                                   "maintenance_mode"}
    r = client.post("/api/benches/st/sites/st.localhost/settings", json={"key": "server_script_enabled", "value": True})
    assert r.status_code == 200
    assert "set-config -p server_script_enabled 1" in backend.outputs[-2]
    client.post("/api/benches/st/sites/st.localhost/settings", json={"key": "maintenance_mode", "value": True})
    assert "set-maintenance-mode on" in backend.outputs[-2]
    client.post("/api/benches/st/sites/st.localhost/settings", json={"key": "scheduler", "value": False})
    assert "disable-scheduler" in backend.outputs[-2]
    assert client.post("/api/benches/st/sites/st.localhost/settings", json={"key": "rm", "value": True}).status_code == 422
    assert client.post("/api/benches/st/sites/st.localhost/admin-password", json={"password": "N3w-pass"}).status_code == 200
    assert "set-admin-password N3w-pass" in backend.outputs[-1]
    # stopped bench -> clear message
    wait_job(client, client.post("/api/benches/st/stop").json()["id"])
    assert client.get("/api/benches/st/sites/st.localhost/settings").status_code == 409


def test_settings_scripts_are_valid():
    import subprocess
    from benchdesk import site_settings
    scripts = [site_settings.read_script("a.localhost"), site_settings.admin_password_script("a.localhost", "x y")]
    scripts += [site_settings.set_script("a.localhost", k, v) for k in site_settings.SETTINGS for v in (True, False)]
    for sc in scripts:
        r = subprocess.run(["bash", "-n"], input=sc, text=True, capture_output=True)
        assert r.returncode == 0, r.stderr
    compile(site_settings._READ_PY, "read", "exec")


def test_running_check_does_not_match_itself():
    """`pgrep -f "honcho start"` inside `bash -c` matched its own bash process."""
    import subprocess
    script = plans.start_bench_step().script
    assert 'pgrep -f "[h]oncho start"' in script
    r = subprocess.run(["bash", "-c", 'pgrep -f "[h]oncho start" >/dev/null'])
    assert r.returncode == 1  # nothing running here, and the check must not see itself


def test_open_site_returns_auto_login_url(env):
    client, store, backend = env
    r = client.post("/api/benches", json={"name": "op", "frappe_version": "version-15",
                                         "sites": [{"name": "op", "apps": []}]})
    wait_job(client, r.json()["job"]["id"])
    res = client.post("/api/benches/op/sites/op.localhost/open", json={"to": "/app"}).json()
    assert res["url"] == "http://op.localhost:8001/assets/benchdesk-open.html#to=/app&sid=abc123sid"
    assert res["auto_login"] is True
    res = client.post("/api/benches/op/sites/op.localhost/open", json={"to": "//evil.com"}).json()
    assert "#to=/app" in res["url"]


def test_open_site_script_is_valid():
    import subprocess
    from benchdesk import site_settings
    sc = site_settings.open_site_script("a.localhost")
    assert subprocess.run(["bash", "-n"], input=sc, text=True).returncode == 0
    compile(site_settings._LOGIN_PY, "login", "exec")
    assert site_settings.parse_sid("x\nBENCHDESK_SID Guest") is None
    assert site_settings.parse_sid("BENCHDESK_SID 9f8e") == "9f8e"


# --------------------------------------------------------------------------- security

def test_security_rules():
    from benchdesk import security
    assert security.check("GET", "localhost:8800", None) is None
    assert security.check("GET", "127.0.0.1:8800", None) is None
    assert security.check("GET", "[::1]:8800", None) is None
    assert security.check("GET", "evil.example.com", None) == "Host not allowed"       # DNS rebinding
    assert security.check("POST", "localhost:8800", "http://localhost:8800") is None
    assert security.check("POST", "localhost:8800", "http://localhost:5173") is None   # vite dev
    assert security.check("POST", "localhost:8800", "https://evil.example.com")        # CSRF
    assert security.check("POST", "localhost:8800", "null")
    assert security.check("GET", "localhost:8800", "https://evil.example.com") is None  # reads are harmless
    assert security.check("GET", "localhost:8800", "https://evil.example.com", websocket=True)


def test_api_refuses_rebinding_and_cross_site(env):
    client, store, backend = env
    assert client.get("/api/health", headers={"host": "attacker.test"}).status_code == 403
    r = client.post("/api/benches", headers={"origin": "https://evil.example.com"},
                    json={"name": "x1", "frappe_version": "version-16"})
    assert r.status_code == 403 and store.get_bench("x1") is None
    r = client.post("/api/benches", headers={"origin": "http://localhost:8800"},
                    json={"name": "x2", "frappe_version": "version-16"})
    assert r.status_code == 201


def test_websocket_refused_from_other_site(env):
    client, store, backend = env
    r = client.post("/api/benches", json={"name": "wsx", "frappe_version": "version-16"})
    job = wait_job(client, r.json()["job"]["id"])
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"ws://localhost:8800/api/jobs/{job['id']}/stream",
                                      headers={"origin": "https://evil.example.com"}) as ws:
            ws.receive_json()


def test_github_token_removed_after_success(env):
    client, store, backend = env
    r = client.post("/api/benches", json={
        "name": "priv", "frappe_version": "version-16", "github_token": "ghp_SECRET123",
        "apps": [{"name": "my_app", "repo": "https://github.com/me/my_app", "branch": "main", "private": True}]})
    job = wait_job(client, r.json()["job"]["id"])
    assert job["status"] == "done"
    assert any("ghp_SECRET123" in s[2] for s in backend.scripts)  # it was used to clone
    import json as _j
    saved = _j.dumps(store.get_job(job["id"]))
    assert "ghp_SECRET123" not in saved
    assert "ghp_SECRET123" not in store.log_path(job["id"]).read_text()


# --------------------------------------------------------------------------- validation

def test_bench_name_rules():
    from benchdesk.validation import bench_name_problem as p
    assert p("gepl-dev", []) is None
    assert p("a", []) and p("Bad", []) and p("1abc", []) and p("dev-", []) and p("a--b", [])
    assert "reserved" in p("agent", []) and "reserved" in p("mariadb-10-6", []) and "reserved" in p("x-redis", [])
    assert "already exists" in p("dup", ["dup"])


def test_site_name_rules():
    from benchdesk.validation import normalise_site, site_name_problem as p
    assert normalise_site("GEPL") == "gepl.localhost" and normalise_site("a.localhost") == "a.localhost"
    assert p("gepl.localhost", {}) is None
    assert p("crm.gepl.localhost", {}) is None
    assert p("-bad.localhost", {}) and p("bad-.localhost", {}) and p("ba_d.localhost", {}) and p("a..b.localhost", {})
    assert p(("x" * 60) + ".localhost", {})
    assert "already used by bench 'other'" in p("gepl.localhost", {"gepl.localhost": "other"})


def test_site_names_unique_across_benches(env):
    client, store, backend = env
    r = client.post("/api/benches", json={"name": "b-one", "frappe_version": "version-16",
                                         "sites": [{"name": "shared", "apps": []}]})
    wait_job(client, r.json()["job"]["id"])
    r = client.post("/api/benches", json={"name": "b-two", "frappe_version": "version-16",
                                         "sites": [{"name": "shared", "apps": []}]})
    assert r.status_code == 422 and "already used by bench 'b-one'" in r.json()["detail"]
    r = client.post("/api/benches", json={"name": "b-three", "frappe_version": "version-16",
                                         "sites": [{"name": "dup", "apps": []}, {"name": "DUP", "apps": []}]})
    assert r.status_code == 422
    assert client.get("/api/validate/names", params={"site": "shared"}).json()["site"]
    assert client.get("/api/validate/names", params={"bench": "agent"}).json()["bench"]


def test_preflight_blocks_create_unless_forced(env):
    client, store, backend = env
    backend.info = {"ok": True, "mem_total": 2 * 1024 ** 3, "cpus": 4, "images": {}}
    checks = client.get("/api/preflight", params={"frappe_version": "version-16"}).json()["checks"]
    assert next(c for c in checks if c["id"] == "memory")["status"] == "fail"
    r = client.post("/api/benches", json={"name": "lowmem", "frappe_version": "version-16"})
    assert r.status_code == 422 and "3 GB" in r.json()["detail"]
    r = client.post("/api/benches", json={"name": "lowmem", "frappe_version": "version-16", "force": True})
    assert r.status_code == 201
    backend.info = {"ok": False}
    checks = client.get("/api/preflight").json()["checks"]
    assert checks[0]["status"] == "fail" and "Docker" in checks[0]["message"]


def test_preflight_levels():
    from benchdesk.validation import GB, preflight
    ok = preflight({"ok": True, "mem_total": 8 * GB, "cpus": 4, "images": {"frappe/bench": True, "mariadb:11.8": True}},
                   50 * GB, 0, {"mariadb": "11.8"})
    assert all(c["status"] == "ok" for c in ok)
    low = {c["id"]: c["status"] for c in preflight({"ok": True, "mem_total": 5 * GB, "cpus": 1, "images": {}},
                                                   8 * GB, 3, {"mariadb": "10.6"})}
    assert low == {"docker": "ok", "memory": "warn", "running": "warn", "disk": "warn", "cpu": "warn",
                   "images": "info"}
    assert {c["id"]: c["status"] for c in preflight({"ok": True}, 3 * GB, 0, None)}["disk"] == "fail"


def test_custom_app_repo_is_checked(env, monkeypatch):
    client, store, backend = env
    from benchdesk import validation
    monkeypatch.setattr(validation, "check_repo",
                        lambda repo, branch, token=None, timeout=25: {"ok": False, "message": "Branch 'nope' not found"})
    r = client.post("/api/benches", json={"name": "badapp", "frappe_version": "version-16",
                                         "apps": [{"name": "my_app", "repo": "https://github.com/me/my_app",
                                                   "branch": "nope"}]})
    assert r.status_code == 422 and "my_app: Branch 'nope' not found" in r.json()["detail"]
    assert store.get_bench("badapp") is None
    assert client.post("/api/validate/repo", json={"repo": "https://github.com/me/x", "branch": "nope"}).json()["ok"] is False


# --------------------------------------------------------------------------- cancel / stuck

def test_cancel_running_step_then_retry(env):
    import threading
    client, store, backend = env
    backend.block_on = "bench get-app"
    backend.started_event = threading.Event()
    r = client.post("/api/benches", json={"name": "cx", "frappe_version": "version-16",
                                         "apps": [{"name": "erpnext"}]})
    job_id = r.json()["job"]["id"]
    assert backend.started_event.wait(5)
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
    job = wait_job_any(client, job_id, ("cancelled",))
    assert job["status"] == "cancelled" and "Retry" in job["error"]
    assert job["steps"][job["current"]]["status"] == "cancelled"
    assert backend.cancelled_pidfile == f"/tmp/benchdesk-step-{job_id}.pid"
    assert client.get("/api/benches/cx").json()["status"] == "error"
    assert client.get("/api/benches/cx").json()["busy"] is False
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 409
    client.post(f"/api/jobs/{job_id}/retry")
    assert wait_job(client, job_id)["status"] == "done"


def test_stalled_step_warning(env):
    client, store, backend = env
    runner = client.app.state.runner
    r = client.post("/api/benches", json={"name": "st2", "frappe_version": "version-16"})
    job = wait_job(client, r.json()["job"]["id"])
    raw = store.get_job(job["id"]); raw["status"] = "running"; store.save_job(raw)
    runner._last_output[job["id"]] = time.time() - 700
    runner.check_stalled()
    j = client.get(f"/api/jobs/{job['id']}").json()
    assert j["stalled"] is True
    assert "No output for 11 minutes" in store.log_path(job["id"]).read_text()
    runner.check_stalled()  # warns once
    assert store.log_path(job["id"]).read_text().count("No output for") == 1
    runner._last_output.pop(job["id"], None)


def wait_job_any(client, job_id, statuses, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in statuses + ("done", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not reach " + str(statuses))


def test_process_group_kill_stops_children(tmp_path):
    """The real wrapper + cancel commands from docker_backend, run with plain bash."""
    import subprocess
    pidfile = tmp_path / "step.pid"
    marker = tmp_path / "child-alive"
    script = f"set -e\n( while true; do touch {marker}; sleep 0.2; done ) &\nsleep 60\n"
    wrapper = ('if command -v setsid >/dev/null; then exec setsid --wait bash -c "$BENCHDESK_SCRIPT"; '
               'else exec bash -c "$BENCHDESK_SCRIPT"; fi')
    env = dict(os.environ, BENCHDESK_SCRIPT=f"echo $$ > {pidfile}\n{script}")
    proc = subprocess.Popen(["bash", "-c", wrapper], env=env)
    for _ in range(50):
        if pidfile.exists() and marker.exists():
            break
        time.sleep(0.1)
    cancel = (f'pg=$(cat {pidfile} 2>/dev/null) || exit 0; kill -TERM -- -$pg 2>/dev/null; '
              f'for i in 1 2 3 4 5; do kill -0 -- -$pg 2>/dev/null || exit 0; sleep 1; done; '
              f'kill -KILL -- -$pg 2>/dev/null; true')
    subprocess.run(["bash", "-c", cancel], check=True)
    assert proc.wait(10) != 0
    marker.unlink()
    time.sleep(0.6)
    assert not marker.exists(), "background child survived the cancel"


# --------------------------------------------------------------------------- stats

def test_stats_helpers():
    from datetime import datetime, timezone
    from benchdesk import stats
    raw = {"cpu_stats": {"cpu_usage": {"total_usage": 2_000_000_000}, "system_cpu_usage": 20_000_000_000,
                         "online_cpus": 4},
           "precpu_stats": {"cpu_usage": {"total_usage": 1_000_000_000}, "system_cpu_usage": 10_000_000_000},
           "memory_stats": {"usage": 1_000_000_000, "stats": {"inactive_file": 200_000_000}}}
    assert stats.cpu_percent(raw) == 40.0
    assert stats.memory_used(raw) == 800_000_000
    assert stats.cpu_percent({}) == 0.0
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
    assert stats.uptime_seconds("2026-12-03T11:58:00.000000001Z", now) == 120
    assert stats.uptime_seconds("0001-01-01T00:00:00Z", now) is None
    ps = """bash -c ps -eo args
/workspace/frappe-bench/env/bin/python -m frappe.utils.bench_helper frappe serve --port 8001
node apps/frappe/socketio.js
/workspace/frappe-bench/env/bin/python -m frappe.utils.bench_helper frappe worker --queue short,default
/workspace/frappe-bench/env/bin/python -m frappe.utils.bench_helper frappe schedule
"""
    assert stats.parse_processes(ps) == {"web": True, "socketio": True, "worker": True, "schedule": True,
                                         "watch": False}
    assert stats.parse_processes("") == {k: False for k in stats.process_labels()}


def test_stats_endpoint_and_stop_all(env):
    client, store, backend = env
    for n in ("s-one", "s-two"):
        wait_job(client, client.post("/api/benches", json={"name": n, "frappe_version": "version-16"}).json()["job"]["id"])
    data = client.get("/api/stats").json()
    assert data["benches"]["s-one"]["running"] is True and data["benches"]["s-one"]["cpu"] == 12.5
    assert data["benches"]["s-one"]["disk"] == 4_000_000_000
    assert data["benches"]["s-one"]["processes"]["worker"] is False
    assert data["totals"]["running"] == 2 and data["totals"]["mem"] == 3_000_000_000
    assert data["process_labels"]["web"] == "Web server"
    jobs = client.post("/api/benches/stop-all").json()["jobs"]
    assert len(jobs) == 2
    for j in jobs:
        wait_job(client, j["id"])
    assert all(client.get(f"/api/benches/{n}").json()["status"] == "stopped" for n in ("s-one", "s-two"))
    assert client.get("/api/stats").json()["totals"]["running"] == 0


# --------------------------------------------------------------------------- shared cache

def test_env_uses_shared_cache_only_when_mounted(tmp_path):
    import subprocess
    version = {"python": "3.11", "node": "20"}
    cache = tmp_path / "cache"
    c = plans.CACHE
    env_text = plans.env_file(version).replace(
        f"[ -d {c} ] && [ -w {c} ]; then BD_SHARED={c};",
        f"[ -d {cache} ] && [ -w {cache} ]; then BD_SHARED={cache};")

    def resolved():
        script = env_text + 'echo "$BD_SHARED|$UV_PYTHON_INSTALL_DIR|$NVM_DIR|$PIP_CACHE_DIR"'
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True).stdout.strip().split("|")

    shared, py, nvm, pip = resolved()          # no /cache: older bench keeps its own tools
    assert shared == plans.TOOLS and py == f"{plans.TOOLS}/python" and nvm == f"{plans.TOOLS}/nvm"
    cache.mkdir()
    shared, py, nvm, pip = resolved()          # new bench: shared cache
    assert shared == str(cache) and py == f"{cache}/python" and pip == f"{cache}/cache/pip"


def test_toolchain_takes_lock_and_prepare_chowns_cache():
    s = plans.toolchain_step({"python": "3.14", "node": "24"}).script
    assert 'flock 9' in s and s.index("flock 9") < s.index("uv python install")
    assert "nvm alias default" not in s  # shared nvm: don't change other benches' default
    assert "chown frappe:frappe /cache" in plans.prepare_workspace_step().script


# --------------------------------------------------------------------------- backups

def test_backup_grouping():
    from benchdesk import backups
    assert backups.kind_of("x-private-files.tar") == ("private", "x")   # not mistaken for public
    assert backups.kind_of("x-files.tar") == ("public", "x")
    assert backups.kind_of("x-database.sql.gz") == ("database", "x")
    assert backups.kind_of("notes.txt") is None
    groups = backups.group([
        {"name": "b-database.sql.gz", "size": 10, "mtime": 5},
        {"name": "b-files.tar", "size": 5, "mtime": 5},
        {"name": "a-database.sql.gz", "size": 7, "mtime": 1},
        {"name": "c-files.tar", "size": 1, "mtime": 9},           # no database: not a restorable set
    ])
    assert [g["id"] for g in groups] == ["b", "a"]
    assert groups[0]["size"] == 15 and set(groups[0]["files"]) == {"database", "public"}


def _bench_with_site(client, name="bk", site="a"):
    r = client.post("/api/benches", json={"name": name, "frappe_version": "version-16",
                                         "apps": [{"name": "erpnext"}], "sites": [{"name": site, "apps": ["erpnext"]}]})
    wait_job(client, r.json()["job"]["id"])
    return f"{site}.localhost"


def test_list_download_and_restore_existing_backup(env):
    client, store, backend = env
    site = _bench_with_site(client)
    res = client.get(f"/api/benches/bk/sites/{site}/backups").json()
    assert [b["id"] for b in res["backups"]] == ["20261203_101500-a_localhost", "20261201_090000-a_localhost"]
    assert set(res["backups"][0]["files"]) == {"database", "public", "private", "config"}
    r = client.get(f"/api/benches/bk/sites/{site}/backups/20261203_101500-a_localhost-database.sql.gz")
    assert r.status_code == 200 and len(r.content) == 3000 and "attachment" in r.headers["content-disposition"]
    assert client.get(f"/api/benches/bk/sites/{site}/backups/..%2Fsecret.sql").status_code in (404, 422)
    job = client.post(f"/api/benches/bk/sites/{site}/restore", json={
        "backup_id": "20261203_101500-a_localhost", "admin_password": "S3cret!"}).json()
    job = wait_job(client, job["id"])
    assert job["status"] == "done", job
    names = [s["name"] for s in job["steps"]]
    assert "Restore database and files into a.localhost" in names
    assert names.index("Check apps on a.localhost") < names.index("Migrate a.localhost to this bench's app versions")
    restore_script = next(s[2] for s in backend.scripts if " restore " in s[2])
    assert "--with-public-files" in restore_script and "--with-private-files" in restore_script
    assert "--force" in restore_script
    safety = next(s[2] for s in backend.scripts if "mute_emails 1" in s[2])
    assert "disable-scheduler" in safety and "set-admin-password" in safety
    log = store.log_path(job["id"]).read_text()
    assert "S3cret!" not in log and "secret-pw-123" not in log
    # apps recorded from the restored database
    assert client.get("/api/benches/bk").json()["sites"][0]["apps"] == ["erpnext", "hrms"]


def test_restore_upload_into_new_site(env):
    client, store, backend = env
    _bench_with_site(client, "up", "a2")
    files = {"database": ("20261203-prod_example_com-database.sql.gz", b"SQLDATA", "application/gzip"),
             "public_files": ("20261203-prod-files.tar", b"TARDATA", "application/x-tar")}
    r = client.post("/api/benches/up/restore-upload", files=files,
                    data={"site": "prodcopy", "new_site": "true", "mute_emails": "true",
                          "disable_scheduler": "true", "migrate": "true", "admin_password": "admin"})
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json()["id"])
    assert job["status"] == "done", job
    assert backend.put["names"] == ["20261203-prod_example_com-database.sql.gz", "20261203-prod-files.tar"]
    assert backend.put["dest"].startswith("/workspace/restore/")
    names = [s["name"] for s in job["steps"]]
    assert names.index("Create site prodcopy.localhost") < names.index("Restore database and files into prodcopy.localhost")
    assert not list((store.data_dir / "uploads").glob("*.tar"))   # cleaned up
    sites = {s["name"]: s["apps"] for s in client.get("/api/benches/up").json()["sites"]}
    assert sites["prodcopy.localhost"] == ["erpnext", "hrms"]


def test_restore_upload_validation(env):
    client, store, backend = env
    _bench_with_site(client, "up2", "a3")
    bad = client.post("/api/benches/up2/restore-upload", files={"database": ("dump.zip", b"x", "application/zip")},
                      data={"site": "x1", "new_site": "true"})
    assert bad.status_code == 422 and ".sql.gz" in bad.json()["detail"]
    taken = client.post("/api/benches/up2/restore-upload", files={"database": ("d.sql.gz", b"x", "application/gzip")},
                        data={"site": "a3", "new_site": "true"})
    assert taken.status_code == 422 and "already used" in taken.json()["detail"]
    missing = client.post("/api/benches/up2/restore-upload", files={"database": ("d.sql.gz", b"x", "application/gzip")},
                          data={"site": "nope", "new_site": "false"})
    assert missing.status_code == 404


def test_backup_scripts_are_valid_bash():
    import subprocess
    from benchdesk import backups
    opts = backups.RestoreOptions(admin_password="p w", encryption_key="k")
    bench = {"name": "d", "frappe_version": "version-15", "web_port": 8001, "socketio_port": 9001}
    steps = backups.restore_upload_plan(bench, "s.localhost", True, "abc", {"database": "d.sql.gz", "public": "f.tar"},
                                        "pw", opts)
    steps += [backups.drop_missing_apps_step("s.localhost")]
    scripts = [st.script for st in steps if st.kind == "exec"] + [backups.list_script("s.localhost")]
    for sc in scripts:
        r = subprocess.run(["bash", "-n"], input=sc, text=True, capture_output=True)
        assert r.returncode == 0, (sc[:200], r.stderr)


def test_drop_missing_apps_script_really_removes_them(tmp_path):
    """Run the generated script with a fake `mariadb` (returns the backup's apps)
    and a fake `bench` that records what it is asked to do."""
    import json as _json
    import subprocess
    from benchdesk import backups
    bench = tmp_path / "frappe-bench"
    (bench / "sites" / "s.localhost").mkdir(parents=True)
    (bench / "sites" / "apps.txt").write_text("frappe\nerpnext\n")
    (bench / "sites" / "common_site_config.json").write_text(_json.dumps({"db_host": "db"}))
    (bench / "sites" / "s.localhost" / "site_config.json").write_text(_json.dumps({"db_name": "_x", "db_password": "p"}))
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "mariadb").write_text('#!/bin/bash\necho \'["frappe", "erpnext", "hrms", "jewellery_erpnext"]\'\n')
    (fakebin / "bench").write_text(f'#!/bin/bash\necho "$@" >> {tmp_path}/bench-calls\n')
    for f in fakebin.iterdir():
        f.chmod(0o755)
    script = backups.drop_missing_apps_step("s.localhost").script
    script = script.replace(f"source {plans.ENV_FILE}", "true").replace(f"cd {plans.BENCH_DIR}", f"cd {bench}")
    env = dict(os.environ, PATH=f"{fakebin}:{os.environ['PATH']}", HOME=str(tmp_path))
    r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = (tmp_path / "bench-calls").read_text().splitlines()
    assert calls == ["--site s.localhost remove-from-installed-apps hrms",
                     "--site s.localhost remove-from-installed-apps jewellery_erpnext"]


def test_demo_backend_loads_and_answers():
    from benchdesk.demo_backend import DemoBackend
    d = DemoBackend(speed=0)
    assert d.ping()["ok"] and d.system_info()["ok"]
    code, out = d.exec_output("benchdesk-x", "cd /workspace/frappe-bench\nsite_state a.localhost")
    assert out.startswith("ok:")


def test_every_set_config_value_is_readable_by_frappe():
    """`bench set-config -p` parses the value with Python's ast.literal_eval, which
    rejects JSON-style true/false (a real v15 run failed on exactly that)."""
    import ast
    import re
    from benchdesk import backups, site_settings
    texts = [c for v in site_settings.SETTINGS.values() for c in v["on"] + v["off"]]
    texts += [st.script for st in backups.after_restore_steps("s.localhost", backups.RestoreOptions())]
    texts += [st.script for st in plans.create_bench_plan(
        {"name": "d", "frappe_version": "version-15", "web_port": 8001, "socketio_port": 9001},
        [], [{"name": "s.localhost", "apps": []}], "pw")]
    found = 0
    for text in texts:
        for value in re.findall(r"set-config -p \S+ (\S+)", text):
            found += 1
            ast.literal_eval(value)  # raises ValueError for `true`
    assert found >= 8


def test_retry_after_reboot_starts_bench_container_first(env):
    """Real report: laptop shut down during `bench init`; after restart the bench
    container stayed stopped and Retry failed with 409 'container is not running'."""
    client, store, backend = env
    backend.fail_on = "bench init"
    r = client.post("/api/benches", json={"name": "reboot", "frappe_version": "version-16"})
    job = wait_job(client, r.json()["job"]["id"])
    assert job["status"] == "failed" and job["error"].startswith("bench init")
    # the computer restarts: bench container is stopped
    backend.containers[plans.bench_container("reboot")] = "exited"
    calls_before = len(backend.calls)
    client.post(f"/api/jobs/{job['id']}/retry")
    job = wait_job(client, job["id"])
    assert job["status"] == "done", job
    restarted = backend.calls[calls_before:]
    assert restarted[:3] == ["network", "mariadb:11.8", "containers:reboot:8001"]
    assert "Bench container isn't running" in store.log_path(job["id"]).read_text()
    # when the container is running, nothing extra happens
    n = len(backend.calls)
    wait_job(client, client.post("/api/benches/reboot/command", json={"command": "bench version"}).json()["id"])
    assert "containers:reboot:8001" not in backend.calls[n + 3:]  # only the plan's own infra steps


def test_delete_does_not_recreate_missing_containers(env):
    client, store, backend = env
    wait_job(client, client.post("/api/benches", json={"name": "gonec", "frappe_version": "version-16",
                                                     "sites": [{"name": "gonec", "apps": []}]}).json()["job"]["id"])
    backend.containers.pop(plans.bench_container("gonec"))  # removed outside BenchDesk
    n = len(backend.calls)
    job = wait_job(client, client.delete("/api/benches/gonec").json()["id"])
    assert job["status"] == "done"
    assert not any(c.startswith("containers:") for c in backend.calls[n:])


def test_init_step_handles_interrupted_bench_init(tmp_path):
    """Run the real init script against fake half-made benches; a fake `bench`
    records what it is asked to do."""
    import subprocess
    script = plans.init_step("version-16").script.replace(f"source {plans.ENV_FILE}", "true") \
                                                 .replace(f"cd {plans.WORKSPACE}", f"cd {tmp_path}")
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "bench").write_text(f'#!/bin/bash\necho "$@" >> {tmp_path}/calls\n')
    (fakebin / "bench").chmod(0o755)
    b = tmp_path / "frappe-bench"

    def run():
        (tmp_path / "calls").unlink(missing_ok=True)
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                           env=dict(os.environ, PATH=f"{fakebin}:{os.environ['PATH']}"))
        calls = (tmp_path / "calls").read_text().split() if (tmp_path / "calls").exists() else []
        return r.stdout, calls

    def make(frappe_importable: bool, apps_txt: bool, assets: bool):
        import shutil
        shutil.rmtree(b, ignore_errors=True)
        (b / "apps" / "frappe").mkdir(parents=True)
        (b / "env" / "bin").mkdir(parents=True)
        py = b / "env" / "bin" / "python"
        py.write_text("#!/bin/bash\nexit 0\n" if frappe_importable else "#!/bin/bash\nexit 1\n")
        py.chmod(0o755)
        (b / "sites").mkdir()
        if apps_txt:
            (b / "sites" / "apps.txt").write_text("frappe\n")
        if assets:
            (b / "sites" / "assets" / "frappe" / "dist").mkdir(parents=True)

    make(True, True, True)                      # complete
    out, calls = run()
    assert "skipping" in out and calls == []
    make(True, True, False)                     # shut down during asset build (the reported case)
    out, calls = run()
    assert "weren't built" in out and calls == ["build", "--app", "frappe"] and b.exists()
    make(False, False, False)                   # shut down earlier: frappe not installed
    out, calls = run()
    assert "incomplete bench" in out and calls[0] == "init" and not b.exists()


# --------------------------------------------------------------------------- sqlcut

DUMP = b"""-- MariaDB dump 10.19  Distrib 10.11.6-MariaDB
/*!40101 SET NAMES utf8mb4 */;
/*!40014 SET @OLD_UNIQUE_CHECKS=@@UNIQUE_CHECKS, UNIQUE_CHECKS=0 */;

--
-- Table structure for table `tabVersion`
--

DROP TABLE IF EXISTS `tabVersion`;
CREATE TABLE `tabVersion` (
  `name` varchar(140) NOT NULL,
  `data` longtext DEFAULT NULL,
  PRIMARY KEY (`name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

LOCK TABLES `tabVersion` WRITE;
/*!40000 ALTER TABLE `tabVersion` DISABLE KEYS */;
INSERT INTO `tabVersion` VALUES ('v1','{\\"changed\\": [[\\"status\\", \\"Draft\\", \\"Submitted\\"]]}'),('v2','x;y'),('v3','INSERT INTO `tabItem` VALUES (1);');
INSERT INTO `tabVersion` VALUES ('v4','line one
line two;'),('v5','z');
/*!40000 ALTER TABLE `tabVersion` ENABLE KEYS */;
UNLOCK TABLES;

DROP TABLE IF EXISTS `tabItem`;
CREATE TABLE `tabItem` (
  `name` varchar(140) NOT NULL,
  `description` text,
  PRIMARY KEY (`name`)
) ENGINE=InnoDB;
LOCK TABLES `tabItem` WRITE;
INSERT INTO `tabItem` VALUES ('ITEM-1','mentions INSERT INTO `tabVersion` VALUES (1);'),('ITEM-2','b');
INSERT INTO `tabItem` (`name`, `description`) VALUES ('ITEM-3','c');
UNLOCK TABLES;

DROP TABLE IF EXISTS `__global_search`;
CREATE TABLE `__global_search` (`doctype` varchar(100), `content` text) ENGINE=InnoDB;
INSERT INTO `__global_search` VALUES ('Item','gold ring');
DROP TABLE IF EXISTS `tabComment`;
CREATE TABLE `tabComment` (`name` varchar(140)) ENGINE=InnoDB;
INSERT INTO `tabComment` VALUES ('c1');
"""


def _write_gz(path, data):
    import gzip as _gz
    with _gz.open(path, "wb") as f:
        f.write(data)


def test_sqlcut_drops_rows_keeps_structure(tmp_path):
    import gzip as _gz
    from benchdesk import sqlcut
    src, dst = tmp_path / "in.sql.gz", tmp_path / "out.sql.gz"
    _write_gz(src, DUMP)
    res = sqlcut.cut(str(src), str(dst), set(sqlcut.PRESETS["recommended"]))
    out = _gz.open(dst).read()
    assert b"CREATE TABLE `tabVersion`" in out and b"CREATE TABLE `__global_search`" in out  # structure kept
    lines = out.splitlines()
    assert not any(ln.startswith(b"INSERT INTO `tabVersion`") for ln in lines)          # all rows dropped
    assert b"('v5','z')" not in out and b"line two" not in out                          # incl. multi-line statement
    assert not any(ln.startswith(b"INSERT INTO `__global_search`") for ln in lines)
    assert b"('ITEM-1','mentions INSERT INTO `tabVersion` VALUES (1);')" in out           # text inside values untouched
    assert b"INSERT INTO `tabItem` (`name`, `description`) VALUES ('ITEM-3','c');" in out
    assert b"INSERT INTO `tabComment` VALUES ('c1');" in out                              # optional table kept by default
    assert b"UNLOCK TABLES;" in out and b"ENABLE KEYS" in out
    assert res["tables"]["tabVersion"]["rows"] == 5 and res["tables"]["tabVersion"]["skipped"]
    assert res["tables"]["tabItem"]["rows"] == 3 and not res["tables"]["tabItem"]["skipped"]
    assert set(res["skipped"]) == {"tabVersion", "__global_search"}
    assert "tabError Log" in res["not_in_backup"]
    # the output is exactly the input minus the dropped INSERT lines
    dropped = [ln for ln in DUMP.splitlines(keepends=True)
               if ln.startswith((b"INSERT INTO `tabVersion`", b"line two", b"INSERT INTO `__global_search`"))]
    assert len(out) == len(DUMP) - sum(map(len, dropped))


def test_sqlcut_cli_plain_sql_skip_keep_and_analyze(tmp_path, capsys):
    from benchdesk import sqlcut
    src, dst = tmp_path / "in.sql", tmp_path / "out.sql"
    src.write_bytes(DUMP)
    assert sqlcut.main([str(src), str(dst), "--skip", "Comment", "--keep", "Version", "--json"]) == 0
    out = dst.read_bytes().splitlines()
    assert not any(ln.startswith(b"INSERT INTO `tabComment`") for ln in out)
    assert any(ln.startswith(b"INSERT INTO `tabVersion`") for ln in out)
    printed = capsys.readouterr().out
    assert "SQLCUT_SUMMARY" in printed and "dropped" in printed
    assert sqlcut.main([str(src), "--analyze"]) == 0
    assert "tabVersion" in capsys.readouterr().out
    assert sqlcut.table_name("Deleted Document") == "tabDeleted Document"
    assert sqlcut.table_name("__global_search") == "__global_search"


def test_sqlcut_speed_on_large_dump(tmp_path):
    """~60 MB of SQL: must stream at well over 50 MB/s here (100 GB in well under an hour)."""
    import gzip as _gz
    from benchdesk import sqlcut
    src = tmp_path / "big.sql.gz"
    row = b"('" + b"x" * 200 + b"')"
    version_line = b"INSERT INTO `tabVersion` VALUES " + b",".join([row] * 4000) + b";\n"
    item_line = b"INSERT INTO `tabItem` VALUES " + b",".join([row] * 4000) + b";\n"
    with _gz.open(src, "wb", compresslevel=1) as f:
        f.write(b"CREATE TABLE `tabVersion` (`a` text);\nCREATE TABLE `tabItem` (`a` text);\n")
        for _ in range(35):
            f.write(version_line)
            f.write(item_line)
    t = time.time()
    res = sqlcut.cut(str(src), str(tmp_path / "out.sql.gz"), {"tabVersion"})
    rate = res["bytes_in"] / (time.time() - t) / 1e6
    assert res["bytes_out"] < res["bytes_in"] / 1.9
    assert rate > 50, f"{rate:.0f} MB/s"


def test_restore_script_really_slims_then_restores(tmp_path):
    """Run the generated restore step: real bash, real python3 + sqlcut, fake `bench`."""
    import gzip as _gz
    import subprocess
    from benchdesk import backups
    ws = tmp_path / "ws"
    (ws / "frappe-bench").mkdir(parents=True)
    src = tmp_path / "db.sql.gz"
    _write_gz(src, DUMP)
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    # fake bench: remember the args and copy the file it is asked to restore
    (fakebin / "bench").write_text(
        f'#!/bin/bash\necho "$@" > {tmp_path}/args\ncp "$4" {tmp_path}/restored.sql.gz\n')
    (fakebin / "bench").chmod(0o755)
    opts = backups.RestoreOptions(skip_tables=("tabVersion", "__global_search"))
    script = backups.restore_step("a.localhost", str(src), None, None, "pw", opts).script
    script = script.replace(f"source {plans.ENV_FILE}", "true").replace("/workspace", str(ws))
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                       env=dict(os.environ, PATH=f"{fakebin}:{os.environ['PATH']}", HOME=str(tmp_path)))
    assert r.returncode == 0, r.stdout + r.stderr
    args = (tmp_path / "args").read_text().split()
    assert args[:3] == ["--site", "a.localhost", "restore"] and "slim-" in args[3]
    restored = _gz.open(tmp_path / "restored.sql.gz").read().splitlines()
    assert not any(ln.startswith(b"INSERT INTO `tabVersion`") for ln in restored)
    assert any(ln.startswith(b"INSERT INTO `tabItem`") for ln in restored)
    assert not list((ws / "restore").glob("slim-*")), "slim copy must be removed afterwards"


def test_slim_restore_api(env):
    client, store, backend = env
    site = _bench_with_site(client, "slim", "a")
    tables = client.get("/api/slim-tables").json()["tables"]
    rec = [t["table"] for t in tables if t["recommended"]]
    assert "tabVersion" in rec and "tabComment" not in rec
    job = client.post(f"/api/benches/slim/sites/{site}/restore", json={
        "backup_id": "20261203_101500-a_localhost", "skip_tables": ["Version", "tabDeleted Document"]}).json()
    assert wait_job(client, job["id"])["status"] == "done"
    script = next(s[2] for s in backend.scripts if " restore " in s[2])
    assert "--skip tabVersion" in script and "--skip 'tabDeleted Document'" in script and "sqlcut.py" in script
    bad = client.post(f"/api/benches/slim/sites/{site}/restore", json={
        "backup_id": "20261203_101500-a_localhost", "skip_tables": ["x; rm -rf /"]})
    assert bad.status_code == 422
    enc = client.post(f"/api/benches/slim/sites/{site}/restore", json={
        "backup_id": "20261203_101500-a_localhost", "skip_tables": ["Version"], "encryption_key": "k"})
    assert enc.status_code == 422 and "encrypted" in enc.json()["detail"]
    core = client.post(f"/api/benches/slim/sites/{site}/restore", json={
        "backup_id": "20261203_101500-a_localhost", "skip_tables": ["Version", "User"]})
    assert core.status_code == 422 and "tabUser" in core.json()["detail"]
    up = client.post("/api/benches/slim/restore-upload",
                     files={"database": ("p-database.sql.gz", b"x", "application/gzip")},
                     data={"site": "prodslim", "new_site": "true", "skip_tables": '["Version", "Error Log"]'})
    assert up.status_code == 200, up.text
    assert wait_job(client, up.json()["id"])["status"] == "done"
    script = [s[2] for s in backend.scripts if " restore " in s[2]][-1]
    assert "--skip 'tabError Log'" in script
    assert client.post("/api/benches/slim/restore-upload",
                       files={"database": ("p-database.sql.gz", b"x", "application/gzip")},
                       data={"site": "prodslim2", "new_site": "true", "skip_tables": "not json"}).status_code == 422


def test_restore_without_slim_is_unchanged():
    from benchdesk import backups
    sc = backups.restore_step("a.localhost", "/x/db.sql.gz", None, None, "pw", backups.RestoreOptions()).script
    assert "sqlcut" not in sc and "restore /x/db.sql.gz" in sc


def test_restore_step_handles_partial_backups():
    from benchdesk import backups
    st = backups.restore_step("s.localhost", "/workspace/restore/x.sql.gz", "/workspace/restore/p.tar", None,
                              "pw", backups.RestoreOptions(encryption_key="k"))
    s = st.script
    assert "Partial Backup" in s and "partial-restore" in s
    assert "--with-public-files" in s and "--strip 2" in s
    assert "--encryption-key" in s
    import subprocess
    assert subprocess.run(["bash", "-n"], input=s, text=True).returncode == 0


def test_slim_copy_refuses_core_tables_and_accepts_custom_ones():
    from benchdesk import sqlcut
    assert sqlcut.protected(["User", "tabVersion", "tabDefaultValue"]) == ["tabDefaultValue", "tabUser"]
    assert sqlcut.protected(["Sync Log", "tabAPI Request Log"]) == []
    import pytest as _pt
    with _pt.raises(SystemExit):
        sqlcut.main(["a.sql.gz", "b.sql.gz", "--skip", "DocType"])


def test_app_operations_api_and_guards(env):
    client, store, backend = env
    site = _bench_with_site(client, "ap", "a")
    job = client.post("/api/benches/ap/apps/update", json={"apps": ["erpnext"], "local_changes": "stash",
                                                           "github_token": "ghp_secret123"}).json()
    job = wait_job(client, job["id"])
    names = [s["name"] for s in job["steps"]]
    assert "Update erpnext" in names and "Migrate sites that use them" in names and names[-1] == "Summary"
    script = next(s[2] for s in backend.scripts if "Fetching" in s[2])
    assert "git stash push" in script and "--ff-only" in script and "extraheader" in script
    log = "\n".join(client.get(f"/api/jobs/{job['id']}/log").json()["lines"])
    assert "ghp_secret123" not in log
    import base64 as _b64
    import json as _json
    saved = _json.dumps(store.get_job(job["id"]))
    assert "ghp_secret123" not in saved and _b64.b64encode(b"x-access-token:ghp_secret123").decode() not in saved
    all_apps = client.post("/api/benches/ap/apps/update", json={}).json()
    assert wait_job(client, all_apps["id"])["title"] == "Update 2 apps"
    assert client.post("/api/benches/ap/apps/update", json={"apps": ["nope"]}).status_code == 404
    assert client.post("/api/benches/ap/apps/update", json={"local_changes": "reset"}).status_code == 422
    for bad in ["x; rm -rf /", "../evil", "-f", "a..b"]:
        r = client.post("/api/benches/ap/apps/erpnext/switch-branch", json={"branch": bad})
        assert r.status_code == 422, bad
    sw = client.post("/api/benches/ap/apps/erpnext/switch-branch", json={"branch": "develop"}).json()
    assert wait_job(client, sw["id"])["status"] == "done"
    assert store.get_bench("ap")["apps"][0]["branch"] == "develop"
    # remove/uninstall guards
    assert client.delete("/api/benches/ap/apps/frappe").status_code == 422
    r = client.delete("/api/benches/ap/apps/erpnext")
    assert r.status_code == 409 and "uninstall it there first" in r.json()["detail"]
    assert client.post(f"/api/benches/ap/sites/{site}/uninstall-app/frappe", json={}).status_code == 422
    un = client.post(f"/api/benches/ap/sites/{site}/uninstall-app/erpnext", json={"backup": True}).json()
    assert wait_job(client, un["id"])["status"] == "done"
    assert store.get_bench("ap")["sites"][0]["apps"] == []
    rm = client.delete("/api/benches/ap/apps/erpnext").json()
    assert wait_job(client, rm["id"])["status"] == "done"
    assert store.get_bench("ap")["apps"] == []


def test_ui_page_is_never_stale_after_an_update(tmp_path, monkeypatch):
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text('<script src="/assets/index-abc.js"></script>')
    (ui / "assets" / "index-abc.js").write_text("console.log(1)")
    monkeypatch.setenv("BENCHDESK_UI", str(ui))
    app = create_app(store=Store(tmp_path / "data"), backend=FakeBackend())
    with TestClient(app, base_url="http://localhost:8800") as client:
        page = client.get("/")
        assert page.status_code == 200 and page.headers["cache-control"] == "no-cache"
        asset = client.get("/assets/index-abc.js")
        assert asset.status_code == 200 and "immutable" in asset.headers["cache-control"]


def test_saved_custom_apps_are_kept_and_remember_branches(env):
    client, store, backend = env
    assert client.get("/api/custom-apps").json() == {"apps": []}
    spec = {"name": "jewel", "title": "Jewel", "repo": "https://github.com/acme/jewel", "private": True,
            "requires": ["erpnext"]}
    r = client.post("/api/custom-apps", json={**spec, "frappe_version": "version-15", "branch": "v15"})
    assert r.status_code == 200 and r.json()["branches"] == {"version-15": "v15"}
    # refused: bad name, a standard app's name, not a link, bad branch
    for bad in ({**spec, "name": "Bad Name"}, {**spec, "name": "erpnext"}, {**spec, "repo": "ftp://x"},
                {**spec, "branch": "a..b", "frappe_version": "version-15"}):
        assert client.post("/api/custom-apps", json=bad).status_code in (409, 422), bad
    # saving again keeps the branches of other versions
    client.post("/api/custom-apps", json={**spec, "title": "Jewel ERP", "frappe_version": "version-16", "branch": "develop"})
    saved = client.get("/api/custom-apps").json()["apps"]
    assert len(saved) == 1 and saved[0]["title"] == "Jewel ERP"
    assert saved[0]["branches"] == {"version-15": "v15", "version-16": "develop"}
    # a bench made with it on another branch: that branch is remembered for the version
    store.set_setting("github_token", "ghp_x")
    r = client.post("/api/benches", json={"name": "sv", "frappe_version": "version-15", "apps": [
        {"name": "erpnext"}, {"name": "jewel", "repo": spec["repo"], "branch": "v15-hotfix", "private": True,
                              "requires": ["erpnext"]}]})
    assert r.status_code == 201, r.text[:300]
    assert client.get("/api/custom-apps").json()["apps"][0]["branches"]["version-15"] == "v15-hotfix"
    assert "ghp_x" not in str(store.custom_apps())  # tokens are never saved with the app
    assert client.delete("/api/custom-apps/jewel").json() == {"ok": True}
    assert client.get("/api/custom-apps").json()["apps"] == []
    assert client.delete("/api/custom-apps/jewel").status_code == 404


def _fake_bench(tmp_path, hooks: dict | None = None):
    """apps/<app>/<app>/... with DocTypes and fixtures, like a real bench."""
    import json as _j
    bench = tmp_path / "bench"
    (bench / "sites").mkdir(parents=True)

    def doctype(app, name, fields=()):
        folder = name.lower().replace(" ", "_").replace("-", "_")
        p = bench / "apps" / app / app / "module" / "doctype" / folder
        p.mkdir(parents=True, exist_ok=True)
        (p / f"{folder}.json").write_text(_j.dumps({"doctype": "DocType", "name": name, "fields": [
            {"fieldname": f[0], "fieldtype": f[1], "options": f[2]} for f in fields]}))

    def fixture(app, fname, docs):
        p = bench / "apps" / app / app / "fixtures"
        p.mkdir(parents=True, exist_ok=True)
        (p / fname).write_text(_j.dumps(docs))

    for app in ("frappe", "base", "jewel", "gke", "lonely"):
        (bench / "apps" / app / app).mkdir(parents=True, exist_ok=True)
        (bench / "apps" / app / app / "hooks.py").write_text((hooks or {}).get(app, ""))
    doctype("frappe", "User")
    doctype("base", "Item", [("owner_user", "Link", "User")])
    doctype("jewel", "Sketch Order", [("age_group", "Table MultiSelect", "Design Attribute"),
                                      ("item", "Link", "Item"), ("loan", "Link", "Loan")])
    doctype("jewel", "Sketch Row")
    doctype("gke", "Design Attribute")
    doctype("gke", "Order Form", [("rows", "Table", "Sketch Row")])
    fixture("jewel", "custom_field.json", [{"doctype": "Custom Field", "dt": "Item", "fieldname": "x",
                                             "fieldtype": "Data"}])
    fixture("gke", "custom_field.json", [{"doctype": "Custom Field", "dt": "Sketch Order", "fieldname": "y",
                                           "fieldtype": "Data"},
                                          {"doctype": "Custom Field", "dt": "HD Ticket", "fieldname": "z",
                                           "fieldtype": "Data"}])
    (bench / "apps" / "gke" / "gke" / "api.py").write_text("from jewel.utils import thing\n")
    (bench / "sites" / "apps.txt").write_text("frappe\njewel\ngke\nbase\nlonely\n")
    return bench


def test_depscan_finds_needs_and_orders_installs(tmp_path):
    from benchdesk import depscan
    bench = _fake_bench(tmp_path, {"lonely": 'required_apps = ["frappe/base"]\n'})
    apps = depscan.bench_apps(str(bench))
    scanned = depscan.scan(str(bench), apps)
    needs = scanned["apps"]
    assert needs["jewel"]["needs"]["gke"]["levels"] == {"table": 1}
    assert needs["jewel"]["needs"]["base"]["levels"] == {"link": 1, "customizes": 1}
    assert needs["gke"]["needs"]["jewel"]["levels"] == {"table": 1, "customizes": 1, "code": 1}
    assert needs["lonely"]["needs"]["base"]["levels"] == {"declared": 1}
    # a Link to a DocType no app has is an optional integration; a customization isn't
    assert "Loan" not in needs["jewel"]["unknown"] and "HD Ticket" in needs["gke"]["unknown"]
    plan = depscan.order(apps, scanned)
    o = plan["order"]
    assert o.index("base") < o.index("jewel") and o.index("base") < o.index("lonely")
    # cycle: jewel needs gke's child table and gke needs jewel's; the cheaper break wins
    assert len(plan["broken"]) == 1 and {plan["broken"][0]["app"], plan["broken"][0]["needs"]} == {"jewel", "gke"}
    text = "\n".join(depscan.report(apps, scanned, plan))
    assert 'required_apps = ["base", "gke"]' in text and "Cycle" in text and "HD Ticket" in text
    assert "lonely" not in text  # declares what it needs: nothing to tell
    assert depscan.closure(["jewel"], apps, scanned) == ["jewel", "gke", "base"]
    assert depscan.closure(["lonely"], apps, scanned) == ["base", "lonely"]


def test_depscan_install_runs_needed_apps_first_and_recovers_a_cycle(tmp_path):
    from benchdesk import depscan
    bench = _fake_bench(tmp_path)
    ran: list[list[str]] = []
    fail_once = {"first": None}

    def run(cmd):
        ran.append(cmd)
        if cmd[3] == "install-app" and len(cmd) == 5 and cmd[4] in ("jewel", "gke") and fail_once["first"] is None:
            fail_once["first"] = cmd[4]  # the first app of the cycle stops, as Frappe does
            return 1
        return 0

    code = depscan.install("s.localhost", ["jewel"], 'ok:["frappe"]', str(bench), run)
    assert code == 0
    installs = [c[4] for c in ran if c[3] == "install-app"]
    first = fail_once["first"]
    assert installs[0] == "base" and first in ("jewel", "gke")
    assert ["bench", "--site", "s.localhost", "install-app", first, "--force"] in ran
    assert ran[-1] == ["bench", "--site", "s.localhost", "migrate"]
    # already there: nothing runs
    ran.clear()
    assert depscan.install("s.localhost", ["jewel"], 'ok:["frappe","base","jewel","gke"]', str(bench), run) == 0
    assert ran == []
    # an app that fails for its own reasons stops the step
    assert depscan.install("s.localhost", ["lonely"], 'ok:["frappe"]', str(bench),
                           lambda cmd: 1 if cmd[-1] == "lonely" else 0) == 1


def test_install_step_runs_depscan_and_is_valid_bash():
    import subprocess
    s = plans.install_app_step("a.localhost", "erpnext", "pw").script
    assert "install-app erpnext <<'BENCHDESK_DEPSCAN'" in s and "def install(" in s
    assert subprocess.run(["bash", "-n"], input=s, text=True).returncode == 0


def test_retry_after_failed_fetch_runs_the_update_again(env):
    """A fetch hit a network error: the optional update step was skipped and the job failed at
    the Summary. Retry must fetch again, not only show the same Summary."""
    client, store, backend = env
    _bench_with_site(client, "rf", "a")
    real = backend.exec_stream
    state = {"fetch_fails": True}

    def exec_stream(container, script, user, log, env=None, pidfile=None):
        real(container, script, user, log, env, pidfile)
        if "Fetching" in script:
            failed, state["fetch_fails"] = state["fetch_fails"], False
            return 1 if failed else 0
        if "Result per app" in script:
            return 1 if not state["fetch_fails"] and len([s for s in backend.scripts if "Fetching" in s[2]]) < 2 else 0
        return 0
    backend.exec_stream = exec_stream
    job = wait_job(client, client.post("/api/benches/rf/apps/update", json={"apps": ["erpnext"]}).json()["id"])
    assert job["status"] == "failed" and job["error"].startswith("Summary")
    assert store.get_job(job["id"])["plan"]["fn"] == "appops.update_plan"
    ran = len(backend.scripts)
    client.post(f"/api/jobs/{job['id']}/retry")
    job = wait_job(client, job["id"])
    assert job["status"] == "done"
    rerun = [s[2] for s in backend.scripts[ran:]]
    assert any("Fetching" in s for s in rerun) and any("bench --site" in s for s in rerun)
    assert "git_retry" in rerun[0] and "http.version=HTTP/1.1" in rerun[0]


def test_update_step_is_valid_bash_and_branch_rules():
    import subprocess
    from benchdesk import appops
    for mode in ("skip", "stash"):
        s = appops.update_app_step("erpnext", mode, "tok").script
        assert subprocess.run(["bash", "-n"], input=s, text=True).returncode == 0
    for st in appops.switch_branch_plan({"frappe_version": "version-15", "name": "b", "sites": [
            {"name": "s.localhost", "apps": ["erpnext"]}]}, "erpnext", "version-15"):
        if st.kind == "exec":
            assert subprocess.run(["bash", "-n"], input=st.script, text=True).returncode == 0, st.name
    assert appops.branch_problem("version-15") is None and appops.branch_problem("feat/x-1") is None
    assert appops.branch_problem("a b") and appops.branch_problem("x.lock")


# --------------------------------------------------------------------------- ready-made benches

def _apps(version, *names, **override):
    apps = [catalog.resolve_app(n, version) for n in names]
    for a in apps:
        a.update(override.get(a["name"], {}))
    return apps


def test_prebuilt_picks_fullest_stack_that_fits(monkeypatch):
    monkeypatch.delenv("BENCHDESK_PREBUILT", raising=False)
    monkeypatch.delenv("BENCHDESK_PREBUILT_REPO", raising=False)
    repo = catalog.load_catalog()["prebuilt"]["repository"]
    pick = catalog.prebuilt_image
    assert pick("version-16", []) == f"{repo}:v16"
    assert pick("version-16", _apps("version-16", "erpnext", "hrms")) == f"{repo}:v16-erpnext"
    assert pick("version-15", _apps("version-15", "erpnext")) == f"{repo}:v15-erpnext"
    # the baked ERPNext is the catalog's: a fork, another branch or a private copy can't reuse it
    assert pick("version-16", _apps("version-16", "erpnext", erpnext={"branch": "develop"})) == f"{repo}:v16"
    assert pick("version-16", _apps("version-16", "erpnext",
                                    erpnext={"repo": "https://github.com/me/erpnext"})) == f"{repo}:v16"
    assert pick("version-16", _apps("version-16", "erpnext", erpnext={"private": True})) == f"{repo}:v16"
    monkeypatch.setenv("BENCHDESK_PREBUILT_REPO", "registry.local/bd")
    assert pick("version-16", []) == "registry.local/bd:v16"
    monkeypatch.setenv("BENCHDESK_PREBUILT", "0")
    assert pick("version-16", _apps("version-16", "erpnext")) is None


def test_create_bench_records_ready_made_image(env, monkeypatch):
    client, store, backend = env
    monkeypatch.delenv("BENCHDESK_PREBUILT", raising=False)
    monkeypatch.delenv("BENCHDESK_PREBUILT_REPO", raising=False)
    r = client.post("/api/benches", json={"name": "quick", "frappe_version": "version-16",
                                         "apps": [{"name": "erpnext"}, {"name": "crm"}]})
    wait_job(client, r.json()["job"]["id"])
    assert store.get_bench("quick")["image"].endswith(":v16-erpnext")
    # the same steps still run: they skip what the image already has, and crm is fetched
    names = [s["name"] for s in client.get(f"/api/jobs/{r.json()['job']['id']}").json()["steps"]]
    assert any(n.startswith("bench init") for n in names) and "Get app crm" in [n.split(" (")[0] for n in names]
    assert "prebuilt" in client.get("/api/catalog").json()
    monkeypatch.setenv("BENCHDESK_PREBUILT", "0")
    assert "prebuilt" not in client.get("/api/catalog").json()
    r = client.post("/api/benches", json={"name": "slow", "frappe_version": "version-16"})
    wait_job(client, r.json()["job"]["id"])
    assert store.get_bench("slow")["image"] is None


def test_prebuild_script_runs_the_bench_steps():
    import subprocess
    from benchdesk import prebuild
    s = prebuild.build_script("v15-erpnext")
    assert s.index("uv python install 3.11") < s.index("bench init") < s.index("bench get-app")
    assert "--frappe-branch version-15" in s and "--branch version-15" in s
    assert "/workspace/.benchdesk-image" in s and "rm -rf /workspace/.tools/cache" in s
    assert "bench get-app" not in prebuild.build_script("v16")
    assert subprocess.run(["bash", "-n"], input=s, text=True).returncode == 0
    with pytest.raises(catalog.CatalogError):
        prebuild.build_script("v99")
    for st in catalog.prebuilt_stacks():  # every stack names a real version and catalog apps
        prebuild.build_script(st["tag"])


def test_toolchain_reuses_installed_node():
    s = plans.toolchain_step({"python": "3.11", "node": "20"}).script
    assert "nvm use 20 >/dev/null 2>&1 || nvm install 20" in s


@pytest.mark.skipif(os.name == "nt", reason="runs the env file with Linux paths")
def test_env_keeps_ready_made_runtimes_in_bench_volume(tmp_path):
    import subprocess
    tools, cache = tmp_path / "tools", tmp_path / "cache"
    c = plans.CACHE  # swap only the mount check: "$BD_SHARED/cache/pip" must stay as it is
    text = (plans.env_file({"python": "3.11", "node": "20"})
            .replace(f"[ -d {c} ] && [ -w {c} ]; then BD_SHARED={c};",
                     f"[ -d {cache} ] && [ -w {cache} ]; then BD_SHARED={cache};")
            .replace(plans.TOOLS, str(tools)))

    def resolved():
        script = text + 'echo "$UV_PYTHON_INSTALL_DIR|$NVM_DIR|$PIP_CACHE_DIR"'
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True).stdout.strip().split("|")

    cache.mkdir()
    assert resolved() == [f"{cache}/python", f"{cache}/nvm", f"{cache}/cache/pip"]  # new bench
    (tools / "nvm").mkdir(parents=True)
    (tools / "nvm" / "nvm.sh").write_text("# nvm\n")
    # ready-made: Python and Node stay in the bench, downloads still go to the shared cache
    assert resolved() == [f"{tools}/python", f"{tools}/nvm", f"{cache}/cache/pip"]


class _FakeDockerErrors:
    class ImageNotFound(Exception):
        pass

    class NotFound(Exception):
        pass


def _docker_backend(local_images, pull_ok, volume_exists=False):
    from types import SimpleNamespace
    from benchdesk import docker_backend

    be = object.__new__(docker_backend.DockerBackend)
    be._docker = SimpleNamespace(errors=_FakeDockerErrors)
    pulled = []

    def get_image(ref):
        if ref not in local_images:
            raise _FakeDockerErrors.ImageNotFound(ref)

    def get_volume(name):
        if not volume_exists:
            raise _FakeDockerErrors.NotFound(name)

    def pull(ref, stream, decode):
        pulled.append(ref)
        if not pull_ok(ref):
            yield {"error": "manifest unknown"}
            return
        local_images.add(ref)
        yield {"status": "Pull complete"}

    be.client = SimpleNamespace(images=SimpleNamespace(get=get_image), volumes=SimpleNamespace(get=get_volume))
    be.api = SimpleNamespace(pull=pull)
    return be, pulled


def test_bench_image_falls_back_to_plain_bench():
    from benchdesk.docker_backend import BENCH_IMAGE
    ready = "ghcr.io/x/benchdesk-bench:v16"
    bench = {"name": "b", "image": ready}
    logs = []

    be, pulled = _docker_backend(set(), pull_ok=lambda ref: True)
    assert be._bench_image(bench, logs.append) == ready and pulled == [ready]
    assert any("copying it into the bench's volume" in line for line in logs)

    be, pulled = _docker_backend({ready}, pull_ok=lambda ref: True)   # always checks for a newer build
    assert be._bench_image(bench, logs.append) == ready and pulled == [ready]

    be, pulled = _docker_backend({ready}, pull_ok=lambda ref: ref != ready)  # offline: local copy
    assert be._bench_image(bench, logs.append) == ready

    be, pulled = _docker_backend(set(), pull_ok=lambda ref: ref != ready)   # no image: from scratch
    assert be._bench_image(bench, logs.append) == BENCH_IMAGE and pulled == [ready, BENCH_IMAGE]
    assert any("setting it up from scratch" in line for line in logs)

    be, pulled = _docker_backend({BENCH_IMAGE}, pull_ok=lambda ref: True)  # older bench: no image
    assert be._bench_image({"name": "old"}, logs.append) == BENCH_IMAGE and pulled == []


def test_bench_container_is_created_with_long_timeout():
    """Docker copies a ready-made bench (GBs) into the new volume before answering
    the create call; the SDK's 60 s default timed out on a real laptop."""
    from types import SimpleNamespace
    from benchdesk import docker_backend
    ready = "ghcr.io/x/benchdesk-bench:v16-erpnext"
    be, _ = _docker_backend({ready, docker_backend.REDIS_IMAGE}, pull_ok=lambda ref: True)
    runs = {"client": [], "slow": []}

    def no_container(name):
        raise _FakeDockerErrors.NotFound(name)

    be.client.containers = SimpleNamespace(get=no_container,
                                           run=lambda image, *a, **k: runs["client"].append(image))
    be.slow_client = SimpleNamespace(containers=SimpleNamespace(
        run=lambda image, *a, **k: runs["slow"].append(image)))
    be.ensure_bench_containers({"name": "b", "image": ready, "web_port": 8001, "socketio_port": 9001},
                               lambda line: None)
    assert runs == {"client": [docker_backend.REDIS_IMAGE], "slow": [ready]}
    assert docker_backend.CREATE_TIMEOUT >= 600


@pytest.mark.skipif(os.name == "nt", reason="runs the check in bash with Linux paths")
def test_toolchain_check_skips_when_everything_answers(tmp_path):
    import subprocess
    script = plans.ensure_toolchain_step({"python": "3.14", "node": "24"}).script
    check = script.split("\nbash -c ")[0] + "\necho FULL\n"  # stand-in for the full install
    envf, bin_ = tmp_path / "env", tmp_path / "bin"
    bin_.mkdir()

    def tool(name, out):
        (bin_ / name).write_text(f"#!/bin/sh\necho {out}\n")
        (bin_ / name).chmod(0o755)

    def run():
        return subprocess.run(["bash", "-c", check.replace(plans.ENV_FILE, str(envf))], capture_output=True,
                              text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}).stdout

    assert "FULL" in run()                                       # no env file yet
    tool("bench", "5.31.1"); tool("node", "v24.24.0"); tool("python3.14", "Python 3.14")
    envf.write_text(f'export PATH={bin_}:$PATH\nexport BENCHDESK_PYTHON={bin_}/python3.14\n')
    assert "Toolchain present" in run() and "FULL" not in run()  # bench CLI anywhere on PATH
    tool("node", "v20.19.0")
    assert "FULL" in run()                                       # wrong Node version
    tool("node", "v24.24.0"); (bin_ / "bench").unlink()
    assert "FULL" in run()                                       # no bench CLI


# --------------------------------------------------------------------------- apps from GitHub, GitHub account, new app

def test_repo_links_are_normalised():
    from benchdesk.gitrepo import RepoError, normalise
    for text in ("https://github.com/acme/my-app", "github.com/acme/my-app", "https://github.com/acme/my-app.git",
                 "https://github.com/acme/my-app/", "git@github.com:acme/my-app.git", "  https://www.github.com/acme/my-app "):
        n = normalise(text)
        assert n["repo"] == "https://github.com/acme/my-app" and n["github"] and n["owner"] == "acme", text
    assert normalise("https://github.com/acme/my-app/tree/feature/x-1")["ref_hint"] == "feature/x-1"
    other = normalise("https://gitlab.com/acme/tools/my_app.git")
    assert other["github"] is False and other["name"] == "my_app"
    for bad in ("", "my_app", "ftp://x/y", "https://github.com/acme"):
        with pytest.raises(RepoError):
            normalise(bad)


def test_app_files_are_read():
    from benchdesk import gitrepo
    py = gitrepo.parse_pyproject('[project]\nname = "india_compliance"\n\n[tool.bench.frappe-dependencies]\n'
                                 'frappe = ">=16.0.0-dev,<17.0.0"\nerpnext = ">=16.0.0"\n')
    assert py == {"name": "india_compliance", "frappe": ">=16.0.0-dev,<17.0.0"}
    assert gitrepo.parse_setup_py('setup(\n    name="hrms",\n    version=v)') == "hrms"
    hooks = gitrepo.parse_hooks('app_name = "x"\napp_title = "Gurukrupa Tools"\n'
                                'required_apps = ["frappe/erpnext", "hrms", "frappe"]\n')
    assert hooks == {"title": "Gurukrupa Tools", "requires": ["erpnext", "hrms"]}
    assert gitrepo.python_name("India-Compliance") == "india_compliance"


def test_frappe_version_compatibility():
    from benchdesk.gitrepo import branch_major, compat, spec_allows_major as ok, suggest_branch
    assert ok(">=16.0.0-dev,<17.0.0", 16) and not ok(">=16.0.0-dev,<17.0.0", 15)
    assert ok(">=15.40.0,<16", 15) and not ok(">=15.40.0,<16", 16)
    assert ok("~=15.0", 15) and not ok("~=15.0", 16) and ok("^16.2.0", 16) and ok("==16.*", 16)
    assert ok(">=14", 16) and not ok("<15", 15)
    assert branch_major("version-15") == 15 and branch_major("version-16-hotfix") == 16
    assert branch_major("v15") == 15 and branch_major("feature/v16-x") == 16
    assert branch_major("develop") is None and branch_major("main") is None
    assert compat("main", "version-16", ">=16.0.0,<17")["status"] == "ok"
    assert compat("main", "version-16", ">=15.0.0,<16")["status"] == "fail"
    assert compat("version-15", "version-16", None)["status"] == "fail"
    assert compat("version-16", "version-16", None)["status"] == "ok"
    assert compat("develop", "version-16", None)["status"] == "unknown"
    br = ["develop", "main", "version-15", "version-15-hotfix", "version-16", "version-16-beta"]
    assert suggest_branch(br, "version-16", "develop") == "version-16"
    assert suggest_branch(["develop", "version-16-hotfix"], "version-16", "develop") == "version-16-hotfix"
    assert suggest_branch(["develop", "main"], "version-16", "main") == "main"
    assert suggest_branch(["main", "feature/x"], "version-16", "main", hint="feature/x/apps/hooks.py") == "feature/x"


def _fake_github(monkeypatch, private=False, token="ghp_good", files=None):
    """ls_remote and fetch_file without the network."""
    from benchdesk import gitrepo
    files = files if files is not None else {
        "pyproject.toml": '[project]\nname = "gk_tools"\n[tool.bench.frappe-dependencies]\nfrappe = ">=16.0.0,<17.0.0"\n',
        "gk_tools/hooks.py": 'app_title = "GK Tools"\nrequired_apps = ["erpnext"]\n'}
    seen = {"fetch_tokens": set()}

    def ls(repo, tok=None, timeout=25):
        if private and tok != token:
            return {"ok": False, "branches": [], "default": None, "auth": True, "message": "could not read Username"}
        return {"ok": True, "branches": ["develop", "version-15", "version-16"], "default": "develop",
                "auth": False, "message": ""}

    def fetch(owner, name, ref, path, tok):
        seen["fetch_tokens"].add(tok)
        return files.get(path)

    monkeypatch.setattr(gitrepo, "ls_remote", ls)
    monkeypatch.setattr(gitrepo, "fetch_file", fetch)
    return seen


def test_inspect_public_repo(monkeypatch):
    from benchdesk import gitrepo
    seen = _fake_github(monkeypatch)
    r = gitrepo.inspect("github.com/acme/gk-tools.git", "version-16")
    assert r["ok"] and r["repo"] == "https://github.com/acme/gk-tools" and r["private"] is False
    assert r["branch"] == "version-16" and r["app_name"] == "gk_tools" and r["title"] == "GK Tools"
    assert r["requires"] == ["erpnext"] and r["frappe_app"] and r["compat"]["status"] == "ok"
    assert [b["name"] for b in r["branches"]][0] == "version-16" and r["branches"][0]["matches"]
    assert seen["fetch_tokens"] == {None}  # public: no token sent
    r = gitrepo.inspect("https://github.com/acme/gk-tools", "version-15", branch="version-15")
    assert r["compat"]["status"] == "fail" and "needs frappe" in r["compat"]["message"]
    r = gitrepo.inspect("https://github.com/acme/gk-tools", "version-16", branch="nope")
    assert not r["ok"] and "isn't in the repository" in r["message"]


def test_inspect_private_repo(monkeypatch):
    from benchdesk import gitrepo
    seen = _fake_github(monkeypatch, private=True)
    r = gitrepo.inspect("https://github.com/acme/gk-tools", "version-16")
    assert not r["ok"] and r["private"] and r["needs_token"]
    r = gitrepo.inspect("https://github.com/acme/gk-tools", "version-16", token="ghp_wrong")
    assert not r["ok"] and r["needs_token"] and "can't read it" in r["message"]
    r = gitrepo.inspect("https://github.com/acme/gk-tools", "version-16", token="ghp_good")
    assert r["ok"] and r["private"] and r["app_name"] == "gk_tools" and seen["fetch_tokens"] == {"ghp_good"}


def test_inspect_without_frappe_files(monkeypatch):
    from benchdesk import gitrepo
    _fake_github(monkeypatch, files={})
    r = gitrepo.inspect("https://github.com/acme/Some-App", "version-16", branch="develop")
    assert r["ok"] and r["app_name"] == "some_app" and r["frappe_app"] is False
    assert r["compat"]["status"] == "unknown" and "hooks.py" in r["message"]


def test_github_account_api_and_saved_token(env, monkeypatch):
    client, store, backend = env
    from benchdesk import gitrepo
    assert client.get("/api/github").json() == {"connected": False}

    def account(token):
        if token != "ghp_good_token":
            raise gitrepo.RepoError("GitHub didn't accept this token.")
        return {"login": "dev1", "name": "Dev One", "email": "dev1@example.com", "avatar_url": None,
                "owners": ["dev1", "acme"], "scopes": ["repo"]}
    monkeypatch.setattr(gitrepo, "github_account", account)
    r = client.post("/api/github", json={"token": "ghp_bad_token"})
    assert r.status_code == 422 and "didn't accept" in r.json()["detail"]
    r = client.post("/api/github", json={"token": "ghp_good_token"}).json()
    assert r["connected"] and r["login"] == "dev1" and r["owners"] == ["dev1", "acme"]
    assert "ghp_good_token" not in client.get("/api/github").text  # never sent back

    # The saved token is used for a private app when the form gives none
    _fake_github(monkeypatch, private=True, token="ghp_good_token")
    r = client.post("/api/repo/inspect", json={"repo": "https://github.com/acme/gk-tools",
                                               "frappe_version": "version-16"}).json()
    assert r["ok"] and r["private"] and r["app_name"] == "gk_tools"
    assert client.post("/api/repo/inspect", json={"repo": "not a link", "frappe_version": "version-16"}).status_code == 422
    r = client.post("/api/benches", json={
        "name": "acc", "frappe_version": "version-16",
        "apps": [{"name": "erpnext"},
                 {"name": "gk_tools", "repo": "https://github.com/acme/gk-tools", "branch": "version-16",
                  "private": True, "requires": ["erpnext"]}]})
    assert r.status_code == 201, r.text
    job = wait_job(client, r.json()["job"]["id"])
    assert job["status"] == "done"
    assert any("ghp_good_token" in s[2] for s in backend.scripts)
    import json as _j
    assert "ghp_good_token" not in _j.dumps(store.get_job(job["id"]))
    assert store.get_bench("acc")["apps"][1] == {"name": "gk_tools", "repo": "https://github.com/acme/gk-tools",
                                                 "branch": "version-16", "private": True}

    assert client.delete("/api/github").json() == {"connected": False}
    r = client.post("/api/benches/acc/apps", json={"app": {"name": "other", "repo": "https://github.com/acme/other",
                                                           "branch": "main", "private": True}})
    assert r.status_code == 422 and "GitHub token" in r.json()["detail"]


def test_incompatible_branch_is_refused(env, monkeypatch):
    client, store, backend = env
    from benchdesk import gitrepo
    monkeypatch.setattr(gitrepo, "compat_problem",
                        lambda *a, **k: "The branch is made for Frappe v15, but the bench runs Frappe v16.")
    r = client.post("/api/benches", json={"name": "old", "frappe_version": "version-16",
                                         "apps": [{"name": "gk", "repo": "https://github.com/a/gk", "branch": "version-15"}]})
    assert r.status_code == 422 and "made for Frappe v15" in r.json()["detail"]


def test_new_app_answers_bench_prompts(tmp_path):
    """The sitecustomize answers click prompts by their text, so bench new-app runs
    without a keyboard; unknown prompts get their default; a refused answer stops."""
    import json as _j
    import subprocess
    import sys
    from benchdesk import newapp
    (tmp_path / "sitecustomize.py").write_text(newapp.SITECUSTOMIZE)
    spec = {"name": "gk_tools", "title": "GK Tools", "description": "", "publisher": "Acme",
            "email": "dev@acme.com", "license": "mit", "branch": "develop"}
    (tmp_path / "answers.json").write_text(_j.dumps(newapp.answers(spec)))
    code = ("import click\n"
            "print('R', click.prompt('App Title', default=lambda: 'x'))\n"
            "print('R', click.prompt('App Email'))\n"
            "print('R', click.confirm('Create GitHub Workflow action for unittests', default=True))\n"
            "print('R', click.prompt('Branch Name', default='main'))\n"
            "print('R', click.prompt('Something new', default='dflt'))\n")
    env = dict(os.environ, PYTHONPATH=str(tmp_path), BENCHDESK_NEWAPP_ANSWERS=str(tmp_path / "answers.json"))
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
    got = [line[2:] for line in r.stdout.splitlines() if line.startswith("R ")]
    assert got == ["GK Tools", "dev@acme.com", "False", "develop", "dflt"], r.stdout + r.stderr
    loop = "import click\nwhile True: click.prompt('App Email')\n"
    r = subprocess.run([sys.executable, "-c", loop], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 3 and "not accepted" in r.stderr


def test_new_app_rules():
    from benchdesk.newapp import spec_problem
    good = {"name": "gk_tools", "title": "GK Tools", "description": "", "publisher": "Acme",
            "email": "dev@acme.com", "license": "mit", "branch": "develop"}
    assert spec_problem(good) is None
    for patch in ({"name": "GK-Tools"}, {"name": "class"}, {"name": "erpnext"}, {"email": "nope"},
                  {"publisher": ""}, {"license": "wtfpl"}, {"branch": "a b"}, {"title": "x\ny"},
                  {"title": "GK-Tools"}, {"title": "1 Tools"}):
        assert spec_problem({**good, **patch}), patch


def test_new_app_api_with_github(env, monkeypatch):
    client, store, backend = env
    from benchdesk import gitrepo
    site = _bench_with_site(client, "na", "a")
    body = {"name": "gk_tools", "title": "GK Tools", "publisher": "Acme", "email": "dev@acme.com",
            "install_on": [site], "github": {"owner": "acme", "private": True}}
    r = client.post("/api/benches/na/new-app", json=body)
    assert r.status_code == 422 and "Connect your GitHub account" in r.json()["detail"]
    assert client.post("/api/benches/na/new-app", json={**body, "name": "erpnext", "github": None}).status_code in (409, 422)
    assert client.post("/api/benches/na/new-app", json={**body, "install_on": ["x.localhost"], "github": None}).status_code == 422

    store.set_setting("github_token", "ghp_saved_123456")
    store.set_setting("github_account", '{"login": "dev1", "owners": ["dev1", "acme"]}')
    created = []
    monkeypatch.setattr(gitrepo, "create_repo", lambda token, owner, login, name, private, description="": (
        created.append((token, owner, login, name, private)) or {"created": True, "url": "u", "message": "Created"}))
    job = client.post("/api/benches/na/new-app", json=body).json()
    job = wait_job(client, job["id"])
    assert job["status"] == "done", job
    names = [s["name"] for s in job["steps"]]
    assert names[names.index("Create app gk_tools"):] == [
        "Create app gk_tools", "Record app gk_tools", "Create GitHub repository acme/gk_tools",
        "Push gk_tools to GitHub", "Record gk_tools on GitHub", f"Install gk_tools on {site}",
        f"Record gk_tools on {site}", "Restart bench processes"]
    assert created == [("ghp_saved_123456", "acme", "dev1", "gk_tools", True)]
    script = next(s[2] for s in backend.scripts if "bench new-app gk_tools" in s[2])
    assert "BENCHDESK_NEWAPP_ANSWERS" in script and '"app publisher": "Acme"' in script
    push = next(s[2] for s in backend.scripts if "push -u origin" in s[2])
    assert "https://github.com/acme/gk_tools.git" in push and "extraheader" in push
    b = store.get_bench("na")
    assert {"name": "gk_tools", "repo": "https://github.com/acme/gk_tools", "branch": "develop",
            "private": True} in b["apps"]
    assert "gk_tools" in b["sites"][0]["apps"]
    import json as _j
    assert "ghp_saved_123456" not in _j.dumps(store.get_job(job["id"]))
    assert client.post("/api/benches/na/new-app", json=body).status_code == 409  # already on the bench


def test_new_app_scripts_are_valid_bash():
    import subprocess
    from benchdesk import newapp
    bench = {"name": "b", "frappe_version": "version-15", "web_port": 8001, "socketio_port": 9001, "sites": []}
    spec = {"name": "gk_tools", "title": "GK Tools", "description": "It's \"GK\" $(x)", "publisher": "O'Brien & Co",
            "email": "dev@acme.com", "license": "mit", "branch": "feature/start"}
    for st in newapp.new_app_plan(bench=bench, spec=spec, install_on=["a.localhost"], db_root_password="pw",
                                  github={"owner": "acme", "private": True}, token="tok"):
        if st.kind == "exec":
            r = subprocess.run(["bash", "-n"], input=st.script, text=True, capture_output=True)
            assert r.returncode == 0, (st.name, r.stderr)
