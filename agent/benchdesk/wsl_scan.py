"""Runs INSIDE a WSL Linux (not in the agent): find Frappe benches set up there by hand
and back their sites up, for "Import from WSL".

The Windows helper (wsl_import.ps1) downloads this file from the agent and pipes it to
`wsl.exe -d <distro> -- python3 - <mode> ...`. Standard library only, Python 3.8+ (the
python3 a Linux ships), and it never changes the bench: scan only reads; backup runs
`bench backup`, which writes backup files and nothing else.

    python3 - scan                              one line per bench: BENCHDESK_WSL {json}
    python3 - backup <bench> <site> <outdir>    BENCHDESK_FILE <kind> <name> lines,
                                                BENCHDESK_KEY <key>; exit 3 = no database
"""

import json
import os
import re
import subprocess
import sys

MAX_DEPTH = 4  # ~/frappe-bench is 1 deep, ~/work/clients/x-bench/ is 3
SKIP_DIRS = {"node_modules", "env", "apps", "sites", "logs", "config", "__pycache__", "snap",
             "proc", "sys", "dev", "tmp", "mnt"}
CRED_RE = re.compile(r"^(https?://)[^/@\s]+@")
REQUIRED_RE = re.compile(r"^\s*required_apps\s*=\s*\[(.*?)\]", re.S | re.M)
TITLE_RE = re.compile(r"^\s*app_title\s*=\s*['\"](.+?)['\"]", re.M)
VERSION_RE = re.compile(r"^__version__\s*=\s*['\"]([^'\"]+)['\"]", re.M)
DB_DOWN = ("can't connect", "2002", "2003", "connection refused", "operationalerror: (2")


def roots():
    extra = os.environ.get("BENCHDESK_SCAN_ROOTS")
    if extra:
        return [p for p in extra.split(os.pathsep) if p]
    found = [os.path.expanduser("~")]
    for base in ("/home", "/opt", "/srv"):
        try:
            found += [e.path for e in os.scandir(base) if e.is_dir(follow_symlinks=False)]
        except OSError:
            pass
    out = []
    for p in found:
        p = os.path.realpath(p)
        if p not in out:
            out.append(p)
    return out


def is_bench(path):
    return (os.path.isfile(os.path.join(path, "sites", "apps.txt"))
            and os.path.isdir(os.path.join(path, "apps", "frappe")))


def find_benches():
    seen, out = set(), []

    def walk(path, depth):
        if path in seen:
            return
        seen.add(path)
        if is_bench(path):
            out.append(path)
            return
        if depth >= MAX_DEPTH:
            return
        try:
            entries = list(os.scandir(path))
        except OSError:
            return
        for e in entries:
            if (e.is_dir(follow_symlinks=False) and not e.name.startswith(".")
                    and e.name not in SKIP_DIRS):
                walk(e.path, depth + 1)

    for r in roots():
        walk(r, 0)
    return sorted(out)


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def git(app_dir, *args):
    try:
        r = subprocess.run(["git", "-C", app_dir, *args], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def app_info(bench, name):
    d = os.path.join(bench, "apps", name)
    info = {"name": name, "present": os.path.isdir(d), "git": False, "remote": None,
            "branch": None, "commit": None, "changed": 0, "pushed": None,
            "requires": [], "title": None}
    if not info["present"]:
        return info
    hooks = read(os.path.join(d, name, "hooks.py"))
    m = REQUIRED_RE.search(hooks)
    if m:
        info["requires"] = re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))
    m = TITLE_RE.search(hooks)
    if m:
        info["title"] = m.group(1)
    if git(d, "rev-parse", "--git-dir") is None:
        return info
    info["git"] = True
    remotes = (git(d, "remote") or "").split()
    for r in ("upstream", "origin") + tuple(remotes):
        if r in remotes:
            url = git(d, "remote", "get-url", r)
            if url:
                info["remote"] = CRED_RE.sub(r"\1", url)  # never send a token along
                break
    branch = git(d, "rev-parse", "--abbrev-ref", "HEAD")
    info["branch"] = None if branch in (None, "HEAD") else branch
    info["commit"] = git(d, "rev-parse", "--short", "HEAD")
    status = git(d, "status", "--porcelain")
    info["changed"] = len(status.splitlines()) if status else 0
    if info["remote"]:
        # Is the checked-out commit on any remote branch? Otherwise it exists only here.
        contains = git(d, "branch", "-r", "--contains", "HEAD")
        info["pushed"] = bool(contains) if contains is not None else None
    return info


def site_info(bench, name):
    try:
        conf = json.loads(read(os.path.join(bench, "sites", name, "site_config.json")) or "{}")
    except ValueError:
        conf = {}
    return {"name": name, "db_type": conf.get("db_type") or "mariadb",
            "encrypted": bool(conf.get("encryption_key"))}


def scan_bench(path):
    apps_txt = [a.strip() for a in read(os.path.join(path, "sites", "apps.txt")).splitlines() if a.strip()]
    if "frappe" not in apps_txt:
        apps_txt.insert(0, "frappe")
    m = VERSION_RE.search(read(os.path.join(path, "apps", "frappe", "frappe", "__init__.py")))
    sites = []
    sites_dir = os.path.join(path, "sites")
    for e in sorted(os.scandir(sites_dir), key=lambda e: e.name):
        if e.is_dir() and os.path.isfile(os.path.join(e.path, "site_config.json")):
            sites.append(site_info(path, e.name))
    home = os.path.expanduser("~")
    return {
        "path": path,
        "display_path": "~" + path[len(home):] if path.startswith(home + "/") else path,
        "user": os.environ.get("USER") or "",
        "frappe": m.group(1) if m else None,
        "apps": [app_info(path, a) for a in apps_txt],
        "sites": sites,
    }


def scan():
    benches = find_benches()
    for b in benches:
        try:
            print("BENCHDESK_WSL " + json.dumps(scan_bench(b)), flush=True)
        except Exception as e:  # noqa: BLE001 - report the bench, keep scanning
            print("BENCHDESK_WSL " + json.dumps({"path": b, "error": str(e)}), flush=True)
    print("BENCHDESK_WSL_DONE %d" % len(benches), flush=True)


KINDS = (("private", ("-private-files.tar", "-private-files.tgz")),
         ("public", ("-files.tar", "-files.tgz")),
         ("database", ("-database.sql.gz", "-database.sql")))


def backup(bench, site, outdir):
    if not is_bench(bench) or not os.path.isfile(os.path.join(bench, "sites", site, "site_config.json")):
        print("No site %s in %s" % (site, bench), file=sys.stderr)
        return 2
    os.makedirs(outdir, exist_ok=True)
    python = os.path.join(bench, "env", "bin", "python")
    cmd = [python, "-m", "frappe.utils.bench_helper", "frappe", "--site", site,
           "backup", "--with-files", "--backup-path", outdir]
    p = subprocess.Popen(cmd, cwd=os.path.join(bench, "sites"), stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, universal_newlines=True)
    tail = []
    for line in p.stdout:
        sys.stdout.write("   " + line)
        sys.stdout.flush()
        tail = (tail + [line.lower()])[-40:]
    if p.wait() != 0:
        return 3 if any(s in "".join(tail) for s in DB_DOWN) else 1
    newest = {}
    for e in os.scandir(outdir):
        for kind, suffixes in KINDS:
            if e.name.endswith(suffixes):
                if kind not in newest or e.stat().st_mtime > newest[kind].stat().st_mtime:
                    newest[kind] = e
                break
    if "database" not in newest:
        print("bench backup made no database file", file=sys.stderr)
        return 1
    for kind, e in newest.items():
        print("BENCHDESK_FILE %s %s" % (kind, e.name))
    try:
        key = json.loads(read(os.path.join(bench, "sites", site, "site_config.json"))).get("encryption_key")
    except ValueError:
        key = None
    if key:
        print("BENCHDESK_KEY %s" % key)
    return 0


def main(argv):
    if argv[:1] == ["scan"]:
        scan()
        return 0
    if argv[:1] == ["backup"] and len(argv) == 4:
        return backup(*argv[1:])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
