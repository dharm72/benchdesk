"""Which apps on a bench need which, read from their code, and the order to install them in.

Frappe installs apps in the order it is told. It only knows about `required_apps` in
hooks.py, and custom apps often leave it out. Then an install fails half way, e.g. with
"Unknown column 'workflow_state'" when a fixture touches a DocType whose fields use a
DocType of an app that is not installed yet.

So before installing, BenchDesk reads every app in the bench. What app A can need from
app B, strongest first:
- declared:   B is in A's `required_apps` (hooks.py).
- table:      a Table / Table MultiSelect field of A uses a child DocType of B. Saving a
              custom field validates the whole DocType and loads every child DocType, so
              `install-app A` stops with "DocType ... not found" when B isn't installed.
- customizes: A ships Custom Fields, Property Setters, Workflows, Client Scripts, Reports,
              Print Formats or Notifications for B's DocTypes. Without B, Frappe skips that
              whole fixture file (it prints "Skipping fixture syncing"); `bench migrate`
              imports it once B is there.
- link:       Link fields to B's DocTypes. Not checked while installing, often an optional
              integration (hrms -> Loan).
- code:       Python that imports B, or dotted paths to B in hooks.py. Needed when that
              code runs.
Apps are installed so that declared, table and customizes needs come first. When apps
need each other (a cycle), the order whose unmet needs are the weakest is used (a skipped
fixture file can be repaired by a migrate; a stopped install can't), and the developer is
told how to fix the apps.

This file runs inside the bench container (`python3 - <<PY`), so it uses the standard
library only. `main()` prints one line: DEPSCAN_JSON {...}.
"""
from __future__ import annotations

import json
import os
import re
import sys

BENCH = "/workspace/frappe-bench"
LEVELS = {"declared": 4, "table": 3, "customizes": 2, "link": 1, "code": 1}
ORDERING = 2  # needs at this level or stronger decide the install order
TABLE_TYPES = ("Table", "Table MultiSelect")
# record doctype -> the key naming the DocType it customizes
CUSTOMIZATIONS = {"Custom Field": "dt", "Property Setter": "doc_type", "Workflow": "document_type",
                  "Client Script": "dt", "Server Script": "reference_doctype", "Report": "ref_doctype",
                  "Print Format": "doc_type", "Notification": "document_type"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", "dist", ".github", "tests", "test", "test_records"}
MAX_FILE = 8 * 1024 * 1024
MAX_EXAMPLES = 3


def _files(root: str, exts: tuple[str, ...]):
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
        for f in sorted(files):
            if f.endswith(exts) and not f.startswith("test_"):
                p = os.path.join(d, f)
                try:
                    if os.path.getsize(p) <= MAX_FILE:
                        yield p
                except OSError:
                    pass


def _load(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _walk(obj, fn, parent: str | None = None):
    """Call fn(dict, name of the DocType it belongs to) for every dict in a JSON value."""
    if isinstance(obj, list):
        for x in obj:
            _walk(x, fn, parent)
    elif isinstance(obj, dict):
        own = obj.get("name") if obj.get("doctype") == "DocType" else parent
        fn(obj, own)
        for v in obj.values():
            if isinstance(v, (list, dict)):
                _walk(v, fn, own)


def _text(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def required_apps(hooks_text: str) -> list[str]:
    m = re.search(r"^required_apps\s*=\s*\[(.*?)\]", hooks_text or "", re.M | re.S)
    out: list[str] = []
    for item in re.findall(r'["\']([^"\']+)["\']', m.group(1) if m else ""):
        dep = item.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git").replace("-", "_")
        if dep and dep not in out:
            out.append(dep)
    return out


def _customized(d: dict) -> tuple[str, str] | None:
    """(kind, DocType) when the record d customizes a DocType."""
    kind = d.get("doctype")
    key = CUSTOMIZATIONS.get(kind) if isinstance(kind, str) else None
    if key is None:  # entries of a module's custom/*.json carry no "doctype"
        if isinstance(d.get("dt"), str) and "fieldname" in d:
            kind, key = "Custom Field", "dt"
        elif isinstance(d.get("doc_type"), str) and "property" in d:
            kind, key = "Property Setter", "doc_type"
    v = _text(d.get(key)) if key else ""
    return (kind, v) if v else None


def scan(bench_dir: str, apps: list[str]) -> dict:
    """Read the apps' code. Returns, per app, what it needs from the others."""
    owner: dict[str, str] = {}
    json_docs: dict[str, list[tuple[str, object]]] = {}
    for app in apps:
        root = os.path.join(bench_dir, "apps", app)
        docs = []
        for p in _files(root, (".json",)):
            data = _load(p)
            if data is None:
                continue
            docs.append((os.path.relpath(p, root), data))

            def own(d, _parent, app=app):
                if d.get("doctype") == "DocType" and _text(d.get("name")):
                    owner.setdefault(d["name"].strip(), app)
            _walk(data, own)
        json_docs[app] = docs

    result: dict[str, dict] = {}
    for app in apps:
        root = os.path.join(bench_dir, "apps", app)
        needs: dict[str, dict] = {}
        unknown: dict[str, dict] = {}

        def need(dep: str, level: str, why: str):
            if dep in (app, "frappe"):
                return
            n = needs.setdefault(dep, {"levels": {}, "examples": {}})
            n["levels"][level] = n["levels"].get(level, 0) + 1
            ex = n["examples"].setdefault(level, [])
            if len(ex) < MAX_EXAMPLES and why not in ex:
                ex.append(why)

        def ref(doctype: str, level: str, why: str):
            dep = owner.get(doctype)
            if dep is not None:
                need(dep, level, why)
            elif LEVELS[level] >= ORDERING:  # an unknown Link target is usually an optional app
                u = unknown.setdefault(doctype, {"level": level, "count": 0, "examples": []})
                u["count"] += 1
                if LEVELS[level] > LEVELS[u["level"]]:
                    u["level"] = level
                if len(u["examples"]) < MAX_EXAMPLES:
                    u["examples"].append(why)

        for rel, data in json_docs[app]:
            def visit(d, parent, rel=rel):
                ft, opt = d.get("fieldtype"), _text(d.get("options"))
                if isinstance(ft, str) and ft in (*TABLE_TYPES, "Link") and opt and "\n" not in opt:
                    where = _text(d.get("dt")) or parent or "?"
                    ref(opt, "table" if ft in TABLE_TYPES else "link",
                        f"{where}.{d.get('fieldname', '?')} is a {ft} of {opt} ({rel})")
                c = _customized(d)
                if c:
                    label = _text(d.get("fieldname")) or _text(d.get("property")) or _text(d.get("name"))
                    ref(c[1], "customizes", f"{c[0]} {label} for {c[1]} ({rel})".replace("  ", " "))
            _walk(data, visit)

        hooks_path = os.path.join(root, app, "hooks.py")
        try:
            with open(hooks_path, encoding="utf-8") as f:
                hooks = f.read()
        except OSError:
            hooks = ""
        declared = [d for d in required_apps(hooks) if d != "frappe"]
        for dep in declared:
            need(dep, "declared", "required_apps in hooks.py")

        names = "|".join(re.escape(a) for a in apps if a not in (app, "frappe"))
        if names:
            imp = re.compile(rf"^\s*(?:from|import)\s+({names})\b", re.M)
            dotted = re.compile(rf"""["']({names})\.[\w.]+["']""")
            for p in _files(os.path.join(root, app), (".py",)):
                try:
                    with open(p, encoding="utf-8") as f:
                        text = f.read()
                except (OSError, UnicodeDecodeError):
                    continue
                rel = os.path.relpath(p, root)
                for m in imp.finditer(text):
                    need(m.group(1), "code", f"{rel}:{text.count(chr(10), 0, m.start()) + 1} imports {m.group(1)}")
                if p == hooks_path:
                    for m in dotted.finditer(text):
                        need(m.group(1), "code", f"hooks.py:{text.count(chr(10), 0, m.start()) + 1} calls {m.group(1)}")

        result[app] = {"declared": declared, "needs": needs, "unknown": dict(sorted(unknown.items()))}
    return {"apps": result, "doctypes": len(owner)}


def strength(n: dict) -> int:
    return max(LEVELS[x] for x in n["levels"])


def top_level(n: dict) -> str:
    return max(n["levels"], key=lambda x: LEVELS[x])


def _ordering_needs(app: str, apps: list[str], scanned: dict) -> dict[str, dict]:
    return {d: n for d, n in scanned["apps"].get(app, {}).get("needs", {}).items()
            if d in apps and strength(n) >= ORDERING}


def order(apps: list[str], scanned: dict) -> dict:
    """Install order: declared, table and customizes needs first. A cycle is broken where
    the unmet needs are weakest (then fewest), and each unmet need is reported."""
    hard = {a: _ordering_needs(a, apps, scanned) for a in apps}
    soft = {a: {d for d in scanned["apps"].get(a, {}).get("needs", {}) if d in apps} for a in apps}
    left, done, broken = list(apps), [], []
    while left:
        ready = [a for a in left if all(d in done for d in hard[a])]
        if ready:  # among the ready ones, prefer an app whose code and link needs are met too
            pick = next((a for a in ready if soft[a] <= set(done)), ready[0])
        else:
            def cost(a):
                unmet = [n for d, n in hard[a].items() if d not in done]
                top = max(strength(n) for n in unmet)
                return (top, sum(c for n in unmet for lv, c in n["levels"].items() if LEVELS[lv] == top),
                        len(unmet), left.index(a))
            pick = min(left, key=cost)
            for d, n in hard[pick].items():
                if d not in done:
                    lv = top_level(n)
                    broken.append({"app": pick, "needs": d, "level": lv, "count": n["levels"][lv]})
        done.append(pick)
        left.remove(pick)
    return {"order": done, "broken": broken}


def missing_apps(apps: list[str], scanned: dict) -> dict[str, list[str]]:
    """Apps an app needs (declared, table or customizes) that are not in `apps`."""
    out: dict[str, list[str]] = {}
    for a in apps:
        for d, n in scanned["apps"].get(a, {}).get("needs", {}).items():
            if d not in apps and strength(n) >= ORDERING:
                out.setdefault(a, []).append(d)
    return out


def missing_report(todo: list[str], apps: list[str], scanned: dict) -> dict:
    """Per app about to be installed: the apps it needs that aren't on the bench, and the
    DocTypes it needs (Table fields, customizations) that no app on the bench has.
    {app: {"apps": [...], "doctypes": {doctype: level}}}; apps that lack nothing are left out."""
    missing = missing_apps(apps, scanned)
    out: dict[str, dict] = {}
    for a in todo:
        unknown = scanned["apps"].get(a, {}).get("unknown", {})
        doctypes = {dt: u["level"] for dt, u in unknown.items() if LEVELS[u["level"]] >= ORDERING}
        if missing.get(a) or doctypes:
            out[a] = {"apps": sorted(missing.get(a, [])), "doctypes": doctypes}
    return out


def closure(targets: list[str], bench_apps: list[str], scanned: dict) -> list[str]:
    """`targets` plus the bench apps they need to install (recursively), in bench order."""
    out, todo = set(), list(targets)
    while todo:
        a = todo.pop(0)
        if a in out or a not in bench_apps:
            continue
        out.add(a)
        todo += list(_ordering_needs(a, bench_apps, scanned))
    return [a for a in bench_apps if a in out]


KIND = {"declared": "declared in required_apps",
        "table": "uses its child DocTypes in Table fields",
        "customizes": "customizes its DocTypes",
        "link": "links to its DocTypes",
        "code": "uses its code"}


def report(apps: list[str], scanned: dict, plan: dict | None = None) -> list[str]:
    """What the developer should know, in plain lines."""
    lines: list[str] = []
    info = scanned["apps"]
    plan = plan or order(apps, scanned)
    for a in apps:
        app = info.get(a, {})
        needs = app.get("needs", {})
        undeclared = sorted(d for d, n in needs.items() if "declared" not in n["levels"] and strength(n) >= ORDERING)
        unknown = app.get("unknown", {})
        if a == "frappe" or not (undeclared or unknown):
            continue
        lines.append(f"{a}:")
        for d in undeclared:
            n = needs[d]
            parts = [f"{KIND[lv]} ({c})" for lv, c in sorted(n["levels"].items(), key=lambda x: -LEVELS[x[0]])
                     if LEVELS[lv] >= ORDERING]
            lines.append(f"  needs {d}: {', '.join(parts)}")
            ex = n["examples"].get(top_level(n), [])
            if ex:
                lines.append(f"      e.g. {ex[0]}")
        for dt, u in unknown.items():
            effect = ("install-app will stop" if u["level"] == "table"
                      else "Frappe skips the fixture file it is in")
            lines.append(f"  ! needs DocType '{dt}', which no app on this bench has ({effect})")
            lines.append(f"      e.g. {u['examples'][0]}")
        if undeclared:
            lines.append(f"  -> add to {a}/hooks.py: required_apps = "
                         f"{json.dumps(sorted(set(app.get('declared', []) + undeclared)))}")
    for b in plan["broken"]:
        effect = ("install-app stops ('DocType ... not found')" if b["level"] == "table"
                  else "its fixtures for those DocTypes are skipped, then a migrate imports them")
        lines.append(f"! Cycle: {b['app']} needs {b['needs']} and {b['needs']} needs it too (directly or "
                     f"through other apps). {b['app']} goes first, so {b['needs']} isn't there yet: "
                     f"{effect}; {b['count']} place(s).")
    if plan["broken"]:
        lines.append("  -> fix the apps: move the DocTypes they share into one of them (or into a small "
                     "base app that both require), so that only one needs the other.")
    return lines


def bench_apps(bench_dir: str) -> list[str]:
    try:
        with open(os.path.join(bench_dir, "sites", "apps.txt")) as f:
            apps = [x.strip() for x in f if x.strip()]
    except OSError:
        apps = []
    return [a for a in apps if os.path.isdir(os.path.join(bench_dir, "apps", a))]


def summary(bench_dir: str = BENCH) -> dict:
    apps = bench_apps(bench_dir)
    scanned = scan(bench_dir, apps)
    plan = order(apps, scanned)
    return {"apps": apps, "order": plan["order"], "broken": plan["broken"],
            "missing": missing_apps(apps, scanned), "report": report(apps, scanned, plan),
            "needs": {a: {d: n["levels"] for d, n in info["needs"].items()}
                      for a, info in scanned["apps"].items()}}


def _say(line: str = "") -> None:
    print(line, flush=True)


def install(site: str, targets: list[str], state: str, bench_dir: str = BENCH, run=None) -> int:
    """Install `targets` on `site`, and before them every bench app they need, in an order
    read from the code. `state` is site_state's output ("ok:[installed apps json]").
    Returns the exit code."""
    import subprocess

    run = run or (lambda cmd: subprocess.call(cmd, cwd=bench_dir))
    apps = bench_apps(bench_dir)
    absent = [t for t in targets if t not in apps]
    if absent:
        _say(f"{', '.join(absent)} is not on this bench (sites/apps.txt): add it to the bench first.")
        return 1
    try:
        installed = json.loads(state[3:]) if state.startswith("ok:") else []
    except ValueError:
        installed = []
    scanned = scan(bench_dir, apps)
    want = closure(targets, apps, scanned)
    todo = [a for a in want if a not in installed and a != "frappe"]
    if not todo:
        _say(f"{', '.join(targets)} already installed on {site}, skipping")
        return 0
    plan = order(want, scanned)
    seq = [a for a in plan["order"] if a in todo]
    broken = [b for b in plan["broken"] if b["needs"] not in installed]

    _say(f"Install order, read from the apps' code: {' -> '.join(seq)}")
    for a in seq:
        if a not in targets:
            by = [t for t in want if a in _ordering_needs(t, want, scanned) and t in todo]
            _say(f"  {a} is installed too: {', '.join(by) or ', '.join(targets)} need(s) it")
    lines = report(want, scanned, {"order": plan["order"], "broken": broken})
    if lines:
        _say("\nWhat the developers of these apps should know:")
        for line in lines:
            _say("  " + line)
    for a, deps in missing_apps(want, scanned).items():
        if a in todo:
            _say(f"\n! {a} needs {', '.join(deps)}, which isn't on this bench. Add it to the bench, "
                 "or the install may stop.")
    lacking = missing_report(todo, want, scanned)
    if lacking:
        # Read by the agent when the job fails, to offer "Add <app> and retry".
        _say("DEPSCAN_MISSING " + json.dumps(lacking, sort_keys=True))
    _say()

    in_cycle = {b["app"] for b in broken}
    deferred: list[str] = []
    for a in seq:
        _say(f"--- bench --site {site} install-app {a}")
        if run(["bench", "--site", site, "install-app", a]) == 0:
            continue
        waits_for = sorted(d for d in _ordering_needs(a, want, scanned) if d not in installed and
                           (d in deferred or seq.index(d) > seq.index(a)))
        if a in in_cycle or waits_for:
            _say(f"\n{a} stopped because it needs {', '.join(waits_for) or 'an app'} that isn't installed yet "
                 "(the apps need each other). Its DocTypes are in place, so the next apps can install; "
                 f"{a} is finished after them.\n")
            deferred.append(a)
            continue
        return 1
    for a in deferred:
        _say(f"--- bench --site {site} install-app {a} --force   (finish {a} now that the apps it needs are there)")
        if run(["bench", "--site", site, "install-app", a, "--force"]) != 0:
            _say(f"\n{a} still can't be installed. See the error above, and the notes for the developers.")
            return 1
    if broken:
        _say(f"--- bench --site {site} migrate   (import the fixtures Frappe skipped while the apps were missing)")
        if run(["bench", "--site", site, "migrate"]) != 0:
            return 1
    return 0


def main(argv: list[str]) -> int:
    """`<site> install-app <app>...` installs (site state in $BENCHDESK_SITE_STATE);
    no arguments prints DEPSCAN_JSON with the bench's summary."""
    if len(argv) >= 3 and argv[1] == "install-app":
        return install(argv[0], argv[2:], os.environ.get("BENCHDESK_SITE_STATE", ""))
    print("DEPSCAN_JSON " + json.dumps(summary(argv[0] if argv else BENCH)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
