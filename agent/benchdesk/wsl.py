"""Import from WSL: benches people set up by hand in a WSL Linux, copied into BenchDesk.

The agent runs in a container and can't see WSL, so the Windows helper (wsl_import.ps1)
does the parts that need it: it runs wsl_scan.py in every WSL Linux, posts what it found
here, and later uploads each site's backup. This module turns a scan into an import
plan: which Frappe version, which apps from which repositories and branches, what the
bench and its sites will be called, and what can't come along (and why).

Code comes from each app's git remote at the branch checked out in WSL; data comes from
a fresh `bench backup` of every site. The WSL bench itself is never changed.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import catalog, gitrepo, validation

SCAN_SRC = Path(__file__).with_name("wsl_scan.py")
HELPER_SRC = Path(__file__).with_name("wsl_import.ps1")


def bench_key(found: dict) -> str:
    return f"{found.get('distro', '')}:{found.get('path', '')}"


def frappe_version_key(version: str | None) -> str | None:
    m = re.match(r"^\s*(\d+)\.", version or "")
    key = f"version-{m.group(1)}" if m else None
    return key if key in catalog.versions() else None


def clean_remote(url: str | None) -> str | None:
    """The https link bench get-app can clone (SSH GitHub addresses become https), or None."""
    if not url:
        return None
    try:
        return gitrepo.normalise(url)["repo"]
    except gitrepo.RepoError:
        return None


# --------------------------------------------------------------------------- names

def suggest_bench_name(path: str, taken: list[str]) -> str:
    base = path.rstrip("/").rsplit("/", 1)[-1].lower()
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
    if not base or not base[0].isalpha():
        base = "wsl-" + base if base else "wsl-bench"
    base = base[:26].rstrip("-")
    if validation.bench_name_problem(base, []) and not validation.bench_name_problem("wsl-" + base[:22], []):
        base = ("wsl-" + base)[:26].rstrip("-")  # reserved names such as "agent"
    name, n = base, 2
    while validation.bench_name_problem(name, taken):
        name = f"{base}-{n}"
        n += 1
    return name


def suggest_site_name(name: str, used: dict[str, str]) -> str:
    """site1.local -> site1.localhost; erp.example.com -> erp.example.com.localhost.
    Taken by another bench: erp-wsl.localhost."""
    base = name.strip().lower().rstrip(".")
    for suffix in (".localhost", ".local", ".test"):
        if base.endswith(suffix) and len(base) > len(suffix):
            base = base[: -len(suffix)]
            break
    base = ".".join(re.sub(r"[^a-z0-9-]+", "-", part).strip("-") or "site" for part in base.split("."))
    base = base[:50]
    candidates = [base] + [f"{base}-wsl"] + [f"{base}-wsl{n}" for n in range(2, 50)]
    for c in candidates:
        full = validation.normalise_site(c)
        if not validation.site_name_problem(full, used):
            return full
    raise ValueError(f"No free site name for {name}")


# --------------------------------------------------------------------------- repositories

def probe_access(found: list[dict], token: str | None) -> None:
    """Ask each app's remote (in parallel) whether BenchDesk can clone it and has its
    branch. Stores app["access"] = public | private | denied | unknown and
    app["remote_branches"]: True/False whether the WSL branch is there, plus the default."""
    apps = [a for b in found for a in b.get("apps", []) if a.get("name") != "frappe" and clean_remote(a.get("remote"))]

    def probe(app: dict) -> None:
        repo = clean_remote(app["remote"])
        res = gitrepo.ls_remote(repo)
        access = "public"
        if res.get("skipped"):
            app["access"] = "unknown"
            return
        if not res["ok"] and res.get("auth"):
            access = "private"
            if token:
                res = gitrepo.ls_remote(repo, token)
            if not token or not res["ok"]:
                app["access"] = "denied" if token else "private"
                return
        elif not res["ok"]:
            app["access"] = "unknown"
            app["access_message"] = res.get("message")
            return
        app["access"] = access
        app["default_branch"] = res.get("default")
        app["branch_on_remote"] = (app.get("branch") in res["branches"]) if app.get("branch") else None

    if apps:
        with ThreadPoolExecutor(max_workers=min(8, len(apps))) as pool:
            list(pool.map(probe, apps))


# --------------------------------------------------------------------------- plan

def plan(found: dict, bench_names: list[str], used_sites: dict[str, str], imported: dict | None,
         has_token: bool) -> dict:
    """What importing `found` (one bench from the scan) will do."""
    out = {"key": bench_key(found), "distro": found.get("distro"), "path": found.get("path"),
           "display_path": found.get("display_path") or found.get("path"), "frappe": found.get("frappe"),
           "frappe_version": None, "bench_name": None, "apps": [], "notes": [], "skipped": [],
           "sites": [], "problem": None, "imported": None}
    if found.get("error"):
        out["problem"] = f"Could not read this bench: {found['error']}"
        return out
    if imported and imported.get("bench") in bench_names:
        out["imported"] = imported
    version = frappe_version_key(found.get("frappe"))
    if not version:
        supported = ", ".join(v.replace("version-", "v") for v in catalog.versions())
        out["problem"] = (f"This bench runs Frappe {found.get('frappe') or '(unknown version)'}; "
                          f"BenchDesk sets up {supported}.")
        return out
    out["frappe_version"] = version
    note = out["notes"].append

    def skip(app: str, why: str) -> None:
        out["skipped"].append({"app": app, "why": why})

    apps_in = found.get("apps", [])
    frappe = next((a for a in apps_in if a["name"] == "frappe"), None)
    if frappe:
        repo = clean_remote(frappe.get("remote"))
        if repo and repo != "https://github.com/frappe/frappe":
            note(f"frappe comes from {repo} here; BenchDesk uses the official frappe ({version}).")
        elif frappe.get("branch") and frappe["branch"] != version:
            note(f"frappe is on branch {frappe['branch']} here; BenchDesk uses {version}.")
        if frappe.get("changed") or frappe.get("pushed") is False:
            note("frappe has changes made on this computer; they are not copied.")

    chosen: list[dict] = []
    for a in apps_in:
        name = a["name"]
        if name == "frappe":
            continue
        if not a.get("present"):
            skip(name, "it's listed in sites/apps.txt but its folder isn't in apps/")
            continue
        if not catalog.APP_NAME_RE.match(name):
            skip(name, "its name isn't a valid Python package name")
            continue
        repo = clean_remote(a.get("remote"))
        if not a.get("git") or not a.get("remote"):
            skip(name, "it exists only on this computer (no git remote). Push it to GitHub, then import again")
            continue
        if not repo:
            skip(name, f"its remote {a['remote']} isn't an https or GitHub address BenchDesk can clone")
            continue
        access = a.get("access", "unknown")
        if access == "private" and not has_token:
            skip(name, f"{repo} is private: connect your GitHub account in BenchDesk (top right), then import again")
            continue
        if access == "denied":
            skip(name, f"your connected GitHub account can't read {repo}")
            continue
        known = catalog.catalog_app(name)
        branch = a.get("branch")
        if branch and a.get("branch_on_remote") is False:
            fallback = (known["branches"].get(version) if known and repo == known["repo"] else None) \
                or a.get("default_branch")
            note(f"{name}: branch {branch} is only on this computer; BenchDesk uses {fallback or 'the default branch'}.")
            branch = fallback
        elif not branch:
            note(f"{name}: no branch is checked out here (detached at {a.get('commit') or '?'}); "
                 "BenchDesk uses " + ("the catalog's branch." if known else "the default branch."))
        if a.get("changed"):
            note(f"{name}: {a['changed']} changed file(s) not committed here won't be copied. Commit and push them first.")
        if a.get("pushed") is False and a.get("branch_on_remote") is not False:
            note(f"{name}: commits not pushed to {repo} won't be copied. Push them first.")
        if known and repo == known["repo"]:
            spec = {"name": name, "branch": branch or "", "private": False}
        else:
            requires = known.get("requires", []) if known else [
                r.rsplit("/", 1)[-1] for r in a.get("requires", []) if r.rsplit("/", 1)[-1] != "frappe"]
            spec = {"name": name, "repo": repo, "branch": branch or "", "private": access == "private",
                    "requires": requires}
        chosen.append(spec)

    # Every app's required apps must come along: a standard app that wasn't on the WSL
    # bench is added; an app whose required app can't be imported is left out too.
    def needs(c: dict) -> list[str]:
        return c["requires"] if "requires" in c else (catalog.catalog_app(c["name"]) or {}).get("requires", [])

    changed = True
    while changed:
        changed = False
        names = {c["name"] for c in chosen}
        skipped = {s["app"] for s in out["skipped"]}
        for c in list(chosen):
            missing = [n for n in needs(c) if n not in names]
            if not missing:
                continue
            if all(catalog.catalog_app(n) and n not in skipped for n in missing):
                for n in missing:
                    chosen.insert(0, {"name": n, "branch": "", "private": False})
                note(f"{c['name']} needs {', '.join(missing)}, which isn't on this bench: BenchDesk adds it.")
            else:
                chosen.remove(c)
                skip(c["name"], f"it needs {', '.join(missing)}, which can't be imported")
            changed = True
            break
    out["apps"] = chosen
    out["needs_github"] = any(c.get("private") for c in chosen)

    if imported and out["imported"]:
        out["bench_name"] = imported["bench"]
        out["sites"] = imported.get("sites", [])
        return out
    out["bench_name"] = suggest_bench_name(found["path"], bench_names)
    used = dict(used_sites)
    for s in found.get("sites", []):
        if s.get("db_type") == "postgres":
            note(f"Site {s['name']} uses PostgreSQL; BenchDesk benches use MariaDB, so it is left out.")
            continue
        to = suggest_site_name(s["name"], used)
        used[to] = out["bench_name"]
        out["sites"].append({"from": s["name"], "to": to})
    if not out["sites"]:
        note("This bench has no sites: BenchDesk sets up the bench and its apps only.")
    return out
