"""Why a job failed because an app was missing, and what to add: "Add erpnext and retry".

An install stops when an app needs another app that isn't on the bench (declared in
required_apps, or by using its DocTypes without declaring it). depscan prints what each
app lacks (a DEPSCAN_MISSING line) before installing, and Frappe's error names the
DocType it couldn't find. This module reads both from a failed job's log, finds the app
that has each DocType (doctype_index.json, built from the catalog apps by
scripts/doctype_index.py) and says which apps BenchDesk can add by itself: catalog apps,
and custom apps saved once with their repository.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from . import catalog

INDEX_PATH = Path(__file__).with_name("doctype_index.json")
MISSING_RE = re.compile(r"^DEPSCAN_MISSING (\{.*\})\s*$")
NOT_FOUND_RE = re.compile(r"DocType ['\"]?([A-Z][\w &()./'-]{1,139}?)['\"]? not found")
WHY = {"declared": "declares it in required_apps", "table": "uses its DocType {dt} in a Table field",
       "customizes": "customizes its DocType {dt}", "error": "stopped at 'DocType {dt} not found'"}


@lru_cache
def doctype_owner() -> dict[str, str]:
    data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    return {dt: app for app, names in data["apps"].items() for dt in names}


def missing_from_log(lines: list[str]) -> tuple[dict[str, list[str]], dict[str, list[tuple[str, str]]]]:
    """({needed_app: [why, ...]}, {doctype: [(app_that_needs_it or "", level)]}) from a job log.
    Only the run after the last Retry counts: what was missing before may be fixed."""
    start = max((i for i, line in enumerate(lines) if line.startswith("=== Retrying")), default=0)
    apps: dict[str, list[str]] = {}
    doctypes: dict[str, list[tuple[str, str]]] = {}
    for line in lines[start:]:
        m = MISSING_RE.match(line.strip())
        if m:
            try:
                data = json.loads(m.group(1))
            except ValueError:
                continue
            for app, info in data.items():
                for dep in info.get("apps", []):
                    apps.setdefault(dep, []).append(f"{app} {WHY['declared']}")
                for dt, level in (info.get("doctypes") or {}).items():
                    doctypes.setdefault(dt, []).append((app, level))
            continue
        for dt in NOT_FOUND_RE.findall(line):
            doctypes.setdefault(dt.strip(), []).append(("", "error"))
    return apps, doctypes


def missing_apps(lines: list[str], bench: dict, saved: list[dict]) -> dict:
    """What a failed job lacked. {"apps": [{name, why, needed_by, add: spec | None, how}],
    "doctypes": [{doctype, why}]} (DocTypes no known app has)."""
    on_bench = {"frappe"} | {a["name"] for a in bench.get("apps", [])}
    version = bench["frappe_version"]
    needed, doctypes = missing_from_log(lines)
    owner = doctype_owner()
    unknown = []
    for dt, uses in doctypes.items():
        app = owner.get(dt)
        whys = [(f"{by} " if by else "the install ") + WHY[level].format(dt=dt) for by, level in uses]
        if app is None:
            unknown.append({"doctype": dt, "why": sorted(set(whys))})
        elif app not in on_bench:
            needed.setdefault(app, []).extend(whys)
    # A standard app brings its own requirements (hrms needs erpnext).
    todo = list(needed)
    while todo:
        name = todo.pop()
        for dep in (catalog.catalog_app(name) or {}).get("requires", []):
            if dep not in on_bench and dep not in needed:
                needed[dep] = [f"{name} needs it"]
                todo.append(dep)

    saved_by_name = {a["name"]: a for a in saved}
    out = []
    for name, whys in needed.items():
        if name in on_bench:
            continue
        known, mine = catalog.catalog_app(name), saved_by_name.get(name)
        add, how = None, None
        if known and version in known.get("branches", {}):
            add = {"name": name}
        elif mine:
            add = {"name": name, "repo": mine["repo"], "branch": (mine.get("branches") or {}).get(version, ""),
                   "private": bool(mine.get("private")), "requires": mine.get("requires", [])}
        else:
            how = (f"{name} isn't a standard app or one of your saved apps: open the bench's Apps tab, "
                   f"add {name} from GitHub, then press Retry.")
        out.append({"name": name, "why": sorted(set(whys)), "add": add, "how": how})
    # Requirements first, so each app's needs are on the bench before it is fetched.
    addable = [o for o in out if o["add"]]
    try:
        order = [a["name"] for a in catalog.order_apps(
            [{"name": o["name"], "requires": [r for r in _requires(o) if r in {x["name"] for x in addable}]}
             for o in addable])]
    except catalog.CatalogError:
        order = [o["name"] for o in addable]
    out.sort(key=lambda o: (o["add"] is None, order.index(o["name"]) if o["name"] in order else 0, o["name"]))
    return {"apps": out, "doctypes": sorted(unknown, key=lambda u: u["doctype"])}


def _requires(o: dict) -> list[str]:
    known = catalog.catalog_app(o["name"])
    return list(known.get("requires", [])) if known and "repo" not in o["add"] else list(o["add"].get("requires", []))
