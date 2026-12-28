"""'Add <app> and retry': a job that stopped because an app needs one the bench doesn't have."""

import json
import time

from benchdesk import depscan, fixes
from test_agent import _fake_bench, env, wait_job  # noqa: F401  (pytest fixture)

BENCH = {"name": "b", "frappe_version": "version-15", "apps": [{"name": "my_app"}]}


def test_depscan_prints_what_is_missing(tmp_path, capsys):
    bench = _fake_bench(tmp_path, {"lonely": 'required_apps = ["frappe/base", "hrms"]\n'})
    apps = depscan.bench_apps(str(bench))
    scanned = depscan.scan(str(bench), apps)
    report = depscan.missing_report(["lonely", "gke", "jewel"], apps, scanned)
    assert report["lonely"] == {"apps": ["hrms"], "doctypes": {}}
    assert report["gke"] == {"apps": [], "doctypes": {"HD Ticket": "customizes"}}
    assert "jewel" not in report  # lacks nothing
    depscan.install("s.localhost", ["lonely"], 'ok:["frappe"]', str(bench), lambda cmd: 1)
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("DEPSCAN_MISSING "))
    assert json.loads(line[len("DEPSCAN_MISSING "):])["lonely"]["apps"] == ["hrms"]


def test_log_names_the_apps_to_add():
    lines = [
        'DEPSCAN_MISSING {"old_app": {"apps": ["crm"], "doctypes": {}}}',
        "=== Retrying from step 9 ===",  # what failed before the last Retry no longer counts
        'DEPSCAN_MISSING {"my_app": {"apps": ["hrms"], "doctypes": {"HD Ticket": "customizes", '
        '"Widget Thing": "table"}}}',
        "frappe.exceptions.DoesNotExistError: DocType Sales Invoice Item not found",
    ]
    out = fixes.missing_apps(lines, BENCH, [])
    by = {a["name"]: a for a in out["apps"]}
    assert set(by) == {"hrms", "erpnext", "helpdesk"}  # crm was before the retry
    assert [a["name"] for a in out["apps"]].index("erpnext") < [a["name"] for a in out["apps"]].index("hrms")
    assert by["hrms"]["why"] == ["my_app declares it in required_apps"]
    assert by["helpdesk"]["why"] == ["my_app customizes its DocType HD Ticket"]
    assert any("Sales Invoice Item" in w for w in by["erpnext"]["why"])
    assert all(a["add"] == {"name": a["name"]} for a in out["apps"])
    assert out["doctypes"] == [{"doctype": "Widget Thing", "why": ["my_app uses its DocType Widget Thing in a Table field"]}]


def test_saved_and_unknown_apps():
    lines = ['DEPSCAN_MISSING {"my_app": {"apps": ["gold_base", "erpnext", "mystery"], "doctypes": {}}}']
    saved = [{"name": "gold_base", "repo": "https://github.com/me/gold_base", "private": True,
              "branches": {"version-15": "v15"}, "requires": ["erpnext"]}]
    out = fixes.missing_apps(lines, {**BENCH, "apps": [{"name": "my_app"}]}, saved)
    names = [a["name"] for a in out["apps"]]
    assert names == ["erpnext", "gold_base", "mystery"]  # needs first; the one it can't add last
    gold = out["apps"][1]
    assert gold["add"] == {"name": "gold_base", "repo": "https://github.com/me/gold_base", "branch": "v15",
                           "private": True, "requires": ["erpnext"]}
    assert out["apps"][2]["add"] is None and "Apps tab" in out["apps"][2]["how"]
    # already on the bench: nothing to say
    assert fixes.missing_apps(lines, {**BENCH, "apps": [{"name": "my_app"}, {"name": "erpnext"},
                                                         {"name": "gold_base"}, {"name": "mystery"}]},
                              saved) == {"apps": [], "doctypes": []}


def test_add_missing_then_retry_finishes_the_bench(env):
    client, store, backend = env
    backend.fail_on = "install-app my_app"
    r = client.post("/api/benches", json={
        "name": "mb", "frappe_version": "version-15",
        "apps": [{"name": "my_app", "repo": "https://github.com/me/my_app", "branch": "main"}],
        "sites": [{"name": "ms", "apps": ["my_app"]}]})
    assert r.status_code == 201, r.text
    job = wait_job(client, r.json()["job"]["id"])
    assert job["status"] == "failed" and "Install my_app" in job["error"]
    assert client.get(f"/api/jobs/{job['id']}/missing-apps").json() == {"apps": [], "doctypes": []}
    client.app.state.runner._append(store.get_job(job["id"]),
                                    'DEPSCAN_MISSING {"my_app": {"apps": [], "doctypes": {"Sales Invoice Item": "table"}}}')

    found = client.get(f"/api/jobs/{job['id']}/missing-apps").json()
    assert [a["name"] for a in found["apps"]] == ["erpnext"]
    bad = client.post(f"/api/jobs/{job['id']}/add-missing", json={"apps": ["hrms"]})
    assert bad.status_code == 422

    fix = client.post(f"/api/jobs/{job['id']}/add-missing", json={"apps": []})
    assert fix.status_code == 200, fix.text
    assert fix.json()["title"] == "Add erpnext and retry" and fix.json()["retries"] == job["id"]
    assert wait_job(client, fix.json()["id"])["status"] == "done"
    for _ in range(200):  # the retry starts once the fix job has let go of the bench
        retried = client.get(f"/api/jobs/{job['id']}").json()
        if retried["status"] == "done" or (retried["status"] == "failed" and retried["error"] != job["error"]):
            break
        time.sleep(0.05)
    assert retried["status"] == "done", retried
    bench = client.get("/api/benches/mb").json()
    assert {a["name"] for a in bench["apps"]} == {"my_app", "erpnext"}
    assert bench["status"] == "running"
    get_app = [s[2] for s in backend.scripts if "bench get-app" in s[2] and "erpnext" in s[2]]
    assert get_app and "--branch version-15" in get_app[0]
    # a job that finished has nothing to fix
    assert client.post(f"/api/jobs/{job['id']}/add-missing", json={}).status_code == 409
