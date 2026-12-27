"""Apps on a bench: git status, safe update, switch branch, uninstall, remove.

The rule everywhere: a developer's own work is never thrown away.
- Local changes (uncommitted) → the app is skipped, or stashed when asked
  (and the stash is kept if it doesn't apply cleanly afterwards).
- Local commits not on the remote → never merged or rebased; the app is skipped.
- Only fast-forward updates are made.
- Removing an app from the bench archives its folder (bench remove-app does that).
"""
from __future__ import annotations

import base64
import json
import re
import shlex

from . import catalog, plans
from .plans import BENCH_DIR, WORKSPACE, Step, _action, _exec

UPDATED_MARK = f"{WORKSPACE}/.benchdesk-updated-apps"
RESULTS = f"{WORKSPACE}/.benchdesk-update-results"
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
APP_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def branch_problem(branch: str) -> str | None:
    if not BRANCH_RE.match(branch or "") or ".." in branch or branch.startswith(("-", "/")) \
            or branch.endswith(("/", ".lock")):
        return f"Invalid branch name {branch!r}"
    return None


def git_auth(token: str | None) -> str:
    """`-c http.extraheader=…` for GitHub tokens: the token is never stored in .git/config."""
    if not token:
        return ""
    b64 = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return "-c " + shlex.quote(f"http.https://github.com/.extraheader=AUTHORIZATION: basic {b64}") + " "


def token_secrets(token: str | None) -> list[str]:
    """Everything that must be masked/scrubbed for this token (it also appears base64-encoded)."""
    if not token:
        return []
    return [token, base64.b64encode(f"x-access-token:{token}".encode()).decode()]


# Shared shell helpers. `remote_of` picks the remote the current branch tracks,
# else `upstream` (what bench get-app creates), else `origin`.
GIT_FNS = r"""
remote_of() {
  local up
  up=$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null) && { echo "${up%%/*}"; return; }
  if git remote | grep -qx upstream; then echo upstream; else git remote | head -n1; fi
}
tracked_branch() {
  local up
  up=$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null) && { echo "${up#*/}"; return; }
  git rev-parse --abbrev-ref HEAD
}
result() {  # app status message
  echo "BENCHDESK_RESULT $1 $2 $3"
  printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> RESULTS_FILE
}
git_retry() {  # git <args> up to 3 times; after a failure use HTTP/1.1 (GitHub's HTTP/2 streams sometimes drop)
  local n H=""
  for n in 1 2 3; do
    if [ "$n" -gt 1 ]; then
      echo "Network problem; trying again in $((n * 5))s ($n/3, over HTTP/1.1) ..."
      sleep $((n * 5)); H="-c http.version=HTTP/1.1"
    fi
    timeout "${GIT_TIMEOUT:-600}" git $H "$@" && return 0
  done
  return 1
}
""".replace("RESULTS_FILE", RESULTS)


# --------------------------------------------------------------------------- status

STATUS_PY = r'''
import json, os, re, subprocess, time
B = "/workspace/frappe-bench"
def g(app, *a):
    try:
        r = subprocess.run(["git", "-C", f"{B}/apps/{app}", *a], capture_output=True, text=True, timeout=20)
        return r.returncode, r.stdout.strip()
    except Exception:
        return 1, ""
try:
    apps = [l.strip() for l in open(f"{B}/sites/apps.txt") if l.strip()]
except OSError:
    apps = []
out = []
for a in apps:
    d = f"{B}/apps/{a}"
    info = {"name": a, "git": os.path.isdir(d + "/.git")}
    if not info["git"]:
        out.append(info); continue
    _, branch = g(a, "rev-parse", "--abbrev-ref", "HEAD")
    _, head = g(a, "log", "-1", "--format=%h%x1f%s%x1f%cI%x1f%an")
    parts = (head.split("\x1f") + ["", "", "", ""])[:4]
    c, up = g(a, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    up = up if c == 0 else ""
    _, remotes = g(a, "remote")
    remotes = remotes.split()
    remote = up.split("/")[0] if up else ("upstream" if "upstream" in remotes else (remotes[0] if remotes else ""))
    _, url = g(a, "remote", "get-url", remote) if remote else (1, "")
    ahead = behind = None
    if up:
        c, ab = g(a, "rev-list", "--left-right", "--count", f"HEAD...{up}")
        if c == 0 and len(ab.split()) == 2:
            ahead, behind = (int(x) for x in ab.split())
    _, st = g(a, "status", "--porcelain")
    changed = [l[3:] for l in st.splitlines() if l.strip()]
    _, stashes = g(a, "stash", "list")
    fh = d + "/.git/FETCH_HEAD"
    info.update(branch=branch, detached=branch == "HEAD", commit=parts[0], subject=parts[1][:200],
                date=parts[2], author=parts[3], upstream=up, remote=remote,
                url=re.sub(r"//[^@/]+@", "//", url), ahead=ahead, behind=behind,
                changed=len(changed), changed_files=changed[:15],
                stashes=len([s for s in stashes.splitlines() if s.strip()]),
                fetched=os.path.getmtime(fh) if os.path.exists(fh) else None,
                shallow=os.path.exists(d + "/.git/shallow"))
    out.append(info)
print("APPS_JSON " + json.dumps(out))
'''


def status_script() -> str:
    return f"python3 - <<'BENCHDESK_PY'\n{STATUS_PY}\nBENCHDESK_PY\n"


def parse_status(out: str) -> list[dict] | None:
    for line in out.splitlines():
        if line.startswith("APPS_JSON "):
            return json.loads(line[len("APPS_JSON "):])
    return None


def branches_script(app: str, token: str | None) -> str:
    return (f"set -e\ncd {BENCH_DIR}/apps/{app}\n{GIT_FNS}\n"
            f'timeout 40 git {git_auth(token)}ls-remote --heads "$(remote_of)" | '
            "sed 's#.*refs/heads/##' | sort\n")


# --------------------------------------------------------------------------- steps

def _toolchain(bench: dict) -> list[Step]:
    version = catalog.version_info(bench["frappe_version"])
    return plans.infra_steps(bench, version) + [plans.ensure_toolchain_step(version)]


def _reset_marks_step() -> Step:
    return _exec("Prepare", f"rm -f {UPDATED_MARK} {RESULTS}\necho ready", cd=False)


def update_app_step(app: str, local_changes: str, token: str | None) -> Step:
    stash = local_changes == "stash"
    body = f"""{GIT_FNS}
cd apps/{app}
NAME={app}
# a Retry runs this again: drop the result of the earlier attempt
[ -f {RESULTS} ] && sed -i "/^$NAME\\t/d" {RESULTS}
BR=$(git rev-parse --abbrev-ref HEAD)
if [ "$BR" = HEAD ]; then
  result $NAME skipped "not on a branch (detached HEAD) - check out a branch first"
  exit 0
fi
R=$(remote_of); TB=$(tracked_branch)
if [ -z "$R" ]; then result $NAME skipped "has no git remote"; exit 0; fi
echo "Fetching $R/$TB ..."
if ! git_retry {git_auth(token)}fetch "$R" "+refs/heads/$TB:refs/remotes/$R/$TB"; then
  result $NAME failed "could not fetch $R/$TB after 3 tries (network problem, or a private repo needs a GitHub token) - press Retry"
  exit 1
fi
UP="$R/$TB"
if ! git merge-base HEAD "$UP" >/dev/null 2>&1; then
  # shallow clone (bench get-app --depth 1): get enough history to find the common commit
  git_retry {git_auth(token)}fetch --deepen=500 "$R" "+refs/heads/$TB:refs/remotes/$R/$TB" >/dev/null 2>&1 || true
fi
BEHIND=$(git rev-list --count "HEAD..$UP" 2>/dev/null || echo 0)
AHEAD=$(git rev-list --count "$UP..HEAD" 2>/dev/null || echo 0)
if [ "$BEHIND" = 0 ]; then
  result $NAME uptodate "already up to date ($BR at $(git log -1 --format=%h))"
  exit 0
fi
if [ "$AHEAD" != 0 ]; then
  result $NAME skipped "has $AHEAD local commit(s) that are not on $UP - BenchDesk never merges your commits; push or rebase them yourself"
  exit 0
fi
STASHED=""
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  N=$(git status --porcelain --untracked-files=no | wc -l)
  if [ "{'stash' if stash else 'skip'}" = stash ]; then
    git stash push -m "BenchDesk: your changes before updating $NAME ($(date '+%Y-%m-%d %H:%M'))"
    STASHED=1
    echo "Saved your $N changed file(s) in git stash"
  else
    result $NAME skipped "has $N changed file(s) - commit them, or choose 'stash my changes'"
    exit 0
  fi
fi
OLD=$(git rev-parse --short HEAD)
if ! git merge --ff-only "$UP"; then
  [ -n "$STASHED" ] && git stash pop >/dev/null 2>&1
  result $NAME failed "could not fast-forward (an untracked file is in the way?) - nothing changed"
  exit 1
fi
NEW=$(git rev-parse --short HEAD)
echo "$NAME" >> {UPDATED_MARK}
NOTE=""
if [ -n "$STASHED" ]; then
  if git stash apply --index >/dev/null 2>&1 || git stash apply >/dev/null 2>&1; then
    git stash drop >/dev/null
    NOTE=", your changes were put back"
  else
    git reset --hard -q HEAD
    NOTE=" - your changes conflict with the update and are kept safe in 'git stash list' (apply with: git stash pop)"
  fi
fi
result $NAME updated "$OLD -> $NEW ($BEHIND new commit(s))$NOTE"
"""
    return Step(name=f"Update {app}", kind="exec", user="frappe", optional=True, retry=True,
                script="\n".join(["set -o pipefail", f"source {plans.ENV_FILE}", f"cd {BENCH_DIR}", body]))


def after_code_change_steps(bench: dict, apps_hint: list[str] | None = None) -> list[Step]:
    """Install requirements, migrate the sites that use a changed app, build, restart.
    Which apps changed is read from UPDATED_MARK (so retries keep working)."""
    site_apps = {s["name"]: ["frappe", *s.get("apps", [])] for s in bench.get("sites", [])}
    sites_json = shlex.quote(json.dumps(site_apps))
    pick_sites = f"""python3 - "$CHANGED" {sites_json} <<'PY'
import json, sys
changed = set(sys.argv[1].split()); sites = json.loads(sys.argv[2])
print(" ".join(s for s, apps in sites.items() if changed & set(apps)))
PY"""
    head = f'[ -s {UPDATED_MARK} ] || {{ echo "No app changed - nothing to do"; exit 0; }}\n' \
           f'CHANGED=$(sort -u {UPDATED_MARK} | tr "\\n" " ")\n'
    reqs = _exec("Install Python and JS requirements of changed apps",
                 head + 'echo "Changed: $CHANGED"\nbench setup requirements $CHANGED')
    migrate = _exec("Migrate sites that use them", head + f"SITES=$({pick_sites})\n"
                    'if [ -z "$SITES" ]; then echo "No site has these apps installed"; exit 0; fi\n'
                    'for s in $SITES; do echo "== migrate $s"; bench --site "$s" migrate; done')
    build = _exec("Build assets", head + 'for a in $CHANGED; do echo "== build $a"; bench build --app "$a"; done')
    return [reqs, migrate, build, restart_processes_step()]


def restart_processes_step() -> Step:
    """Restart `bench start` (if it was running) so web and workers load the new code."""
    start = plans.start_bench_step().script.split(f"cd {BENCH_DIR}\n", 1)[1]
    body = f"""\
PID=$(pgrep -f "[h]oncho start" | head -n1 || true)
if [ -z "$PID" ]; then echo "Bench processes are not running; they'll use the new code when started"; exit 0; fi
echo "Stopping bench processes..."
kill -TERM -- -"$PID" 2>/dev/null || kill -TERM "$PID" || true
for i in $(seq 1 30); do pgrep -f "[h]oncho start" >/dev/null || break; sleep 1; done
pgrep -f "[h]oncho start" >/dev/null && {{ kill -KILL -- -"$PID" 2>/dev/null || true; sleep 2; }}
{start}"""
    return _exec("Restart bench processes", body)


def summary_step() -> Step:
    body = f"""\
if [ ! -s {RESULTS} ]; then echo "No results"; exit 0; fi
echo "Result per app:"
awk -F'\\t' '{{printf "  %-22s %-9s %s\\n", $1, $2, $3}}' {RESULTS}
if grep -q "	failed	" {RESULTS}; then echo; echo "Some apps failed to update (see above). Fix it, then Retry."; exit 1; fi
"""
    return _exec("Summary", body, cd=False)


# --------------------------------------------------------------------------- plans

def update_plan(bench: dict, apps: list[str], local_changes: str = "skip", token: str | None = None) -> list[Step]:
    steps = _toolchain(bench) + [_reset_marks_step()]
    steps += [update_app_step(a, local_changes, token) for a in apps]
    steps += after_code_change_steps(bench)
    steps.append(summary_step())
    return steps


def switch_branch_plan(bench: dict, app: str, branch: str, local_changes: str = "skip",
                       token: str | None = None) -> list[Step]:
    stash = local_changes == "stash"
    b = shlex.quote(branch)
    body = f"""{GIT_FNS}
cd apps/{app}
CUR=$(git rev-parse --abbrev-ref HEAD)
if [ "$CUR" = {b} ]; then echo "{app} is already on {branch}"; exit 0; fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  if [ "{'stash' if stash else 'skip'}" = stash ]; then
    git stash push -m "BenchDesk: your changes on $CUR before switching {app} to {branch} ($(date '+%Y-%m-%d %H:%M'))"
    echo "Your changes on $CUR are saved in git stash. To bring them to {branch}: git stash pop"
  else
    echo "{app} has changed files on $CUR:"; git status --short | head -n 20
    echo "Commit them, or tick 'stash my changes', then try again. Nothing was changed."
    exit 1
  fi
fi
R=$(remote_of)
DEPTH=""; [ -f .git/shallow ] && DEPTH="--depth 1"
git remote set-branches --add "$R" {b} 2>/dev/null || true
echo "Fetching $R/{branch} ..."
GIT_TIMEOUT=900 git_retry {git_auth(token)}fetch $DEPTH "$R" "+refs/heads/{branch}:refs/remotes/$R/{branch}"
if git show-ref --verify --quiet "refs/heads/{branch}"; then
  git checkout {b}
  git merge --ff-only "$R/{branch}" || echo "Your local commits on {branch} were kept (not updated from $R)"
else
  git checkout -b {b} --track "$R/{branch}"
fi
echo "{app}" >> {UPDATED_MARK}
echo "{app} is now on $(git rev-parse --abbrev-ref HEAD) at $(git log -1 --format='%h %s')"
"""
    steps = _toolchain(bench) + [_reset_marks_step(), _exec(f"Switch {app} to {branch}", body)]
    steps += after_code_change_steps(bench)
    steps.append(_action(f"Record {app} on {branch}", "set_app_branch", app=app, branch=branch))
    return steps


def uninstall_plan(bench: dict, site: str, app: str, backup: bool = True) -> list[Step]:
    s, a = shlex.quote(site), shlex.quote(app)
    body = (f"bench --site {s} uninstall-app {a} --yes" + ("" if backup else " --no-backup") + "\n"
            f"bench --site {s} clear-cache")
    return _toolchain(bench) + [
        _exec(f"Uninstall {app} from {site}", body),
        _action(f"Record {app} removed from {site}", "unrecord_site_app", site=site, app=app),
    ]


def remove_plan(bench: dict, app: str) -> list[Step]:
    a = shlex.quote(app)
    body = f"""\
cd apps/{app} 2>/dev/null && {{
  N=$(git status --porcelain | wc -l)
  [ "$N" != 0 ] && echo "Note: {app} had $N changed file(s); they are kept in the archived copy."
  cd {BENCH_DIR}
}}
bench remove-app {a} --no-backup --force
echo "The app folder was moved to {BENCH_DIR}/archived/apps/ (your code is still there)."
ls -1t archived/apps 2>/dev/null | head -n 3 || true
"""
    return _toolchain(bench) + [_exec(f"Remove {app} from the bench", body), restart_processes_step(),
                                _action(f"Record {app} removed", "unrecord_app", app=app)]


def dependents(bench: dict, app: str) -> list[str]:
    """Apps on this bench that need `app` (from the catalog)."""
    out = []
    for a in bench.get("apps", []):
        try:
            req = catalog.resolve_app({"name": a["name"], "repo": a.get("repo"), "branch": a.get("branch")},
                                      bench["frappe_version"]).get("requires", [])
        except Exception:
            req = []
        if app in req:
            out.append(a["name"])
    return out
