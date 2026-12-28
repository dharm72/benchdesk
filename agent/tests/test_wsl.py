"""Import from WSL: the scanner that runs inside WSL, the import plan and the API."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from benchdesk import gitrepo, wsl
from test_agent import env, wait_job  # noqa: F401  (pytest fixture)

SCAN = Path(wsl.SCAN_SRC)
HAS_GIT = shutil.which("git") is not None


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


def make_repo(path, remote=None, branch="main", files=None):
    path.mkdir(parents=True, exist_ok=True)
    for rel, text in (files or {}).items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text)
    git(path, "init", "-q", "-b", branch)
    git(path, "add", "-A")
    git(path, "commit", "-qm", "init", "--allow-empty")
    if remote:
        git(path, "remote", "add", "upstream", remote)


def fake_bench(root: Path) -> Path:
    bench = root / "u" / "work" / "frappe-bench"
    (bench / "sites").mkdir(parents=True)
    (bench / "sites" / "apps.txt").write_text("frappe\nerpnext\nmy_app\nlocal_app\n")
    make_repo(bench / "apps" / "frappe", "https://github.com/frappe/frappe", "version-15",
              {"frappe/__init__.py": '__version__ = "15.45.2"\n'})
    make_repo(bench / "apps" / "erpnext", "https://user:ghp_SECRET@github.com/frappe/erpnext", "version-15",
              {"erpnext/hooks.py": 'app_title = "ERPNext"\n'})
    make_repo(bench / "apps" / "my_app", "git@github.com:acme/my_app.git", "develop",
              {"my_app/hooks.py": 'app_title = "My App"\nrequired_apps = [\n  "frappe/erpnext",\n]\n'})
    (bench / "apps" / "my_app" / "my_app" / "new_doctype.py").write_text("x = 1\n")  # not committed
    make_repo(bench / "apps" / "local_app", None, "main", {"local_app/hooks.py": ""})
    site = bench / "sites" / "site1.local"
    site.mkdir()
    (site / "site_config.json").write_text(json.dumps({"db_name": "x", "encryption_key": "KEEPME"}))
    (bench / "sites" / "assets").mkdir()
    (root / "u" / "node_modules" / "deep").mkdir(parents=True)  # skipped while walking
    return bench


def run_scan(root):
    r = subprocess.run([sys.executable, str(SCAN), "scan"], capture_output=True, text=True,
                       env={**os.environ, "BENCHDESK_SCAN_ROOTS": str(root)})
    assert r.returncode == 0, r.stderr
    found = [json.loads(line[len("BENCHDESK_WSL "):]) for line in r.stdout.splitlines()
             if line.startswith("BENCHDESK_WSL {")]
    assert r.stdout.strip().splitlines()[-1] == f"BENCHDESK_WSL_DONE {len(found)}"
    return found, r.stdout


# --------------------------------------------------------------------------- scanner (runs in WSL)

def test_helper_scripts_are_ascii():
    # piped to wsl.exe by Windows PowerShell, whose default pipe encoding is ASCII
    SCAN.read_text(encoding="ascii")
    Path(wsl.HELPER_SRC).read_text(encoding="ascii")


@pytest.mark.skipif(not HAS_GIT, reason="needs git")
def test_scan_finds_bench_and_reads_apps(tmp_path):
    bench = fake_bench(tmp_path)
    found, raw = run_scan(tmp_path)
    assert len(found) == 1
    b = found[0]
    assert Path(b["path"]) == Path(os.path.realpath(bench))
    assert b["frappe"] == "15.45.2"
    apps = {a["name"]: a for a in b["apps"]}
    assert list(apps) == ["frappe", "erpnext", "my_app", "local_app"]
    assert apps["erpnext"]["remote"] == "https://github.com/frappe/erpnext"  # token removed
    assert "SECRET" not in raw and "KEEPME" not in raw
    assert apps["erpnext"]["branch"] == "version-15"
    assert apps["my_app"]["requires"] == ["frappe/erpnext"] and apps["my_app"]["title"] == "My App"
    assert apps["my_app"]["changed"] == 1
    assert apps["local_app"]["git"] and apps["local_app"]["remote"] is None
    assert b["sites"] == [{"name": "site1.local", "db_type": "mariadb", "encrypted": True}]


@pytest.mark.skipif(os.name == "nt", reason="the fake bench python is a symlink")
def test_backup_reports_files_and_key(tmp_path):
    bench = tmp_path / "frappe-bench"
    (bench / "apps" / "frappe").mkdir(parents=True)
    (bench / "sites" / "s1.local").mkdir(parents=True)
    (bench / "sites" / "apps.txt").write_text("frappe\n")
    (bench / "sites" / "s1.local" / "site_config.json").write_text(json.dumps({"encryption_key": "K3y"}))
    (bench / "env" / "bin").mkdir(parents=True)
    os.symlink(sys.executable, bench / "env" / "bin" / "python")
    # `python -m frappe.utils.bench_helper` runs from sites/: a stand-in that writes backups
    helper = bench / "sites" / "frappe" / "utils"
    helper.mkdir(parents=True)
    (bench / "sites" / "frappe" / "__init__.py").write_text("")
    (helper / "__init__.py").write_text("")
    (helper / "bench_helper.py").write_text(
        "import sys, os\nout = sys.argv[sys.argv.index('--backup-path') + 1]\n"
        "assert sys.argv[1:5] == ['frappe', '--site', 's1.local', 'backup']\n"
        "for n in ('x-database.sql.gz', 'x-files.tar', 'x-private-files.tar'):\n"
        "    open(os.path.join(out, n), 'w').write('d')\nprint('Backup done')\n")
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, str(SCAN), "backup", str(bench), "s1.local", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = r.stdout.splitlines()
    assert "BENCHDESK_FILE database x-database.sql.gz" in lines
    assert "BENCHDESK_FILE public x-files.tar" in lines
    assert "BENCHDESK_FILE private x-private-files.tar" in lines
    assert "BENCHDESK_KEY K3y" in lines

    # the database being down is told apart (exit 3: the helper starts MariaDB and retries)
    (helper / "bench_helper.py").write_text("print(\"pymysql.err.OperationalError: (2003, \\\"Can't connect\\\")\")\n"
                                            "raise SystemExit(1)\n")
    r = subprocess.run([sys.executable, str(SCAN), "backup", str(bench), "s1.local", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 3


# --------------------------------------------------------------------------- plan

def found_bench(**over):
    b = {"distro": "Ubuntu", "path": "/home/u/frappe-bench", "display_path": "~/frappe-bench",
         "frappe": "15.45.2",
         "apps": [
             {"name": "frappe", "present": True, "git": True, "remote": "https://github.com/frappe/frappe",
              "branch": "version-15", "changed": 0, "pushed": True},
             {"name": "erpnext", "present": True, "git": True, "remote": "https://github.com/frappe/erpnext",
              "branch": "version-15", "changed": 0, "pushed": True, "access": "public", "branch_on_remote": True},
             {"name": "my_app", "present": True, "git": True, "remote": "git@github.com:acme/my_app.git",
              "branch": "develop", "changed": 2, "pushed": False, "requires": ["frappe/erpnext"],
              "access": "public", "branch_on_remote": True},
         ],
         "sites": [{"name": "site1.local", "db_type": "mariadb"}]}
    b.update(over)
    return b


def test_plan_maps_apps_sites_and_names():
    p = wsl.plan(found_bench(), ["frappe-bench"], {"site1.localhost": "other"}, None, has_token=False)
    assert p["problem"] is None and p["frappe_version"] == "version-15"
    assert p["bench_name"] == "frappe-bench-2"
    apps = {a["name"]: a for a in p["apps"]}
    assert apps["erpnext"] == {"name": "erpnext", "branch": "version-15", "private": False}  # catalog app
    assert apps["my_app"]["repo"] == "https://github.com/acme/my_app"  # SSH address made clonable
    assert apps["my_app"]["requires"] == ["erpnext"] and apps["my_app"]["branch"] == "develop"
    assert p["sites"] == [{"from": "site1.local", "to": "site1-wsl.localhost"}]  # site1.localhost is taken
    assert any("2 changed file" in n for n in p["notes"]) and any("not pushed" in n for n in p["notes"])
    assert p["skipped"] == []


def test_plan_skips_what_cannot_be_cloned():
    b = found_bench()
    b["apps"] += [
        {"name": "local_app", "present": True, "git": True, "remote": None},
        {"name": "secret_app", "present": True, "git": True, "remote": "https://github.com/acme/secret_app",
         "branch": "main", "access": "private", "requires": []},
        {"name": "needs_local", "present": True, "git": True, "remote": "https://github.com/acme/needs_local",
         "branch": "main", "access": "public", "requires": ["local_app"]},
        {"name": "gone", "present": False},
    ]
    p = wsl.plan(b, [], {}, None, has_token=False)
    why = {s["app"]: s["why"] for s in p["skipped"]}
    assert set(why) == {"local_app", "secret_app", "needs_local", "gone"}
    assert "only on this computer" in why["local_app"] and "connect your GitHub" in why["secret_app"]
    assert "needs local_app" in why["needs_local"]
    assert [a["name"] for a in p["apps"]] == ["erpnext", "my_app"]

    with_token = wsl.plan(b, [], {}, None, has_token=True)
    secret = next(a for a in with_token["apps"] if a["name"] == "secret_app")
    assert secret["private"] is True and with_token["needs_github"]


def test_plan_branch_fallbacks_and_added_dependency():
    b = found_bench(apps=[
        {"name": "frappe", "present": True, "git": True, "remote": "https://github.com/me/frappe", "branch": "develop"},
        {"name": "hrms", "present": True, "git": True, "remote": "https://github.com/frappe/hrms",
         "branch": "my-local-fix", "access": "public", "branch_on_remote": False},
    ])
    p = wsl.plan(b, [], {}, None, has_token=False)
    assert [a["name"] for a in p["apps"]] == ["erpnext", "hrms"]  # hrms needs erpnext: added
    assert next(a for a in p["apps"] if a["name"] == "hrms")["branch"] == "version-15"
    text = " ".join(p["notes"])
    assert "only on this computer" in text and "official frappe" in text and "needs erpnext" in text


def test_plan_refuses_unsupported_version_and_names_postgres():
    assert "Frappe 14.2.0" in wsl.plan(found_bench(frappe="14.2.0"), [], {}, None, False)["problem"]
    p = wsl.plan(found_bench(sites=[{"name": "pg.local", "db_type": "postgres"}]), [], {}, None, False)
    assert p["sites"] == [] and any("PostgreSQL" in n for n in p["notes"])


def test_suggested_names():
    assert wsl.suggest_bench_name("/home/u/Frappe_Bench", []) == "frappe-bench"
    assert wsl.suggest_bench_name("/home/u/15", []) == "wsl-15"
    assert wsl.suggest_bench_name("/home/u/agent", []) == "wsl-agent"
    assert wsl.suggest_site_name("erp.example.com", {}) == "erp.example.com.localhost"
    assert wsl.suggest_site_name("My_Site.localhost", {"my-site.localhost": "b"}) == "my-site-wsl.localhost"


# --------------------------------------------------------------------------- API

def fake_ls_remote(repo, token=None, timeout=25):
    if "secret" in repo and not token:
        return {"ok": False, "auth": True, "branches": [], "default": None, "message": "not found"}
    return {"ok": True, "auth": False, "branches": ["develop", "main", "version-15"], "default": "main", "message": ""}


def test_found_import_and_resume(env, monkeypatch):
    client, store, backend = env
    monkeypatch.setattr(gitrepo, "ls_remote", fake_ls_remote)
    scan = found_bench()
    for a in scan["apps"]:
        a.pop("access", None)
        a.pop("branch_on_remote", None)
    view = client.post("/api/wsl/found", json={"distros": ["Ubuntu"], "benches": [scan]}).json()
    p = view["benches"][0]
    assert p["key"] == "Ubuntu:/home/u/frappe-bench" and p["bench_name"] == "frappe-bench"
    assert client.get("/api/wsl").json()["benches"][0]["sites"] == [{"from": "site1.local", "to": "site1.localhost"}]

    r = client.post("/api/wsl/import", json={"key": p["key"]})
    assert r.status_code == 201 or r.status_code == 200, r.text
    res = r.json()
    assert res["resumed"] is False and res["sites"] == p["sites"]
    assert wait_job(client, res["job"]["id"])["status"] == "done"
    bench = client.get("/api/benches/frappe-bench").json()
    assert [a["name"] for a in bench["apps"]] == ["erpnext", "my_app"]
    assert next(a for a in bench["apps"] if a["name"] == "my_app")["repo"] == "https://github.com/acme/my_app"
    assert store.get_bench("frappe-bench")["imported_from"] == {"distro": "Ubuntu", "path": "/home/u/frappe-bench"}

    # Run again: the same bench and site names, nothing created twice
    again = client.post("/api/wsl/import", json={"key": p["key"]}).json()
    assert again["resumed"] is True and again["bench"]["name"] == "frappe-bench"
    assert again["sites"] == p["sites"] and again["job"]["id"] == res["job"]["id"]
    assert client.get("/api/wsl").json()["benches"][0]["imported"]["bench"] == "frappe-bench"

    assert client.delete("/api/wsl").json()["benches"] == []
    assert client.post("/api/wsl/import", json={"key": p["key"]}).status_code == 404


def test_import_with_skipped_apps_needs_consent(env, monkeypatch):
    client, store, backend = env
    monkeypatch.setattr(gitrepo, "ls_remote", fake_ls_remote)
    scan = found_bench(path="/home/u/b2")
    scan["apps"].append({"name": "local_app", "present": True, "git": True, "remote": None})
    client.post("/api/wsl/found", json={"distros": ["Ubuntu"], "benches": [scan, found_bench(frappe="13.0.0", path="/x")]})
    refused = client.post("/api/wsl/import", json={"key": "Ubuntu:/home/u/b2"})
    assert refused.status_code == 409 and "local_app" in refused.json()["detail"]
    ok = client.post("/api/wsl/import", json={"key": "Ubuntu:/home/u/b2", "allow_skipped": True})
    assert ok.status_code in (200, 201), ok.text
    assert client.post("/api/wsl/import", json={"key": "Ubuntu:/x"}).status_code == 422


def test_scripts_are_served(env):
    client, _, _ = env
    assert "def scan" in client.get("/api/wsl/scan.py").text
    assert "function Import-WslBenches" in client.get("/api/wsl/import.ps1").text


def test_restore_upload_keeps_site_encryption_key(env):
    from test_agent import _bench_with_site
    client, store, backend = env
    _bench_with_site(client, "ek", "ek1")
    files = {"database": ("x-database.sql.gz", b"SQL", "application/gzip")}
    bad = client.post("/api/benches/ek/restore-upload", files=files,
                      data={"site": "copy1", "new_site": "true", "site_encryption_key": "bad key;rm"})
    assert bad.status_code == 422
    key = "Zm9vYmFyYmF6cXV4cXV1eGNvcmdlZ3JhdWx0Z2FycGx5PQ=="
    r = client.post("/api/benches/ek/restore-upload", files=files,
                    data={"site": "copy1", "new_site": "true", "site_encryption_key": key})
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json()["id"])
    assert job["status"] == "done", job
    names = [s["name"] for s in job["steps"]]
    assert names.index("Keep copy1.localhost's encryption key") < names.index("Check apps on copy1.localhost")
    assert key[:12] not in store.log_path(job["id"]).read_text()


def test_secret_cut_off_at_line_end_is_masked(env):
    client, store, backend = env
    runner = client.app.state.runner
    job = {"secrets": ["Zm9vYmFyYmF6cXV4cXV1eA=="]}
    assert runner._mask(job, "$ bench set-config encryption_key Zm9vYmFyYmF6") == \
        "$ bench set-config encryption_key ******"
    assert runner._mask(job, "plain line ending in Zm9") == "plain line ending in Zm9"  # too short to tell


@pytest.mark.skipif(not (shutil.which("pwsh") or shutil.which("powershell")), reason="needs PowerShell")
def test_powershell_scripts_parse():
    shell = shutil.which("pwsh") or shutil.which("powershell")
    root = Path(__file__).resolve().parents[2]
    for path in (Path(wsl.HELPER_SRC), root / "install.ps1"):
        cmd = ("$e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
               f"'{path}', [ref]$null, [ref]$e); if ($e) {{ $e | % {{ $_.ToString() }}; exit 1 }}")
        r = subprocess.run([shell, "-NoProfile", "-Command", cmd], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
