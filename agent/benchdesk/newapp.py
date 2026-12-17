"""Create a new Frappe app on a bench (bench new-app), optionally with its own
GitHub repository.

`bench new-app` asks its questions (title, publisher, email, license...) on the
keyboard, and the questions differ between Frappe versions. Steps have no
keyboard, so a small `sitecustomize.py` is put on PYTHONPATH for that one command:
it answers each click prompt by its text from a JSON file, falls back to the
prompt's default for questions it doesn't know, and stops instead of looping if
an answer is refused.
"""

from __future__ import annotations

import json
import re
import shlex

from . import appops, catalog, plans
from .plans import BENCH_DIR, Step, _action, _exec

LICENSES = {
    "mit": "MIT",
    "agpl-3.0": "GNU AGPL v3",
    "gpl-3.0": "GNU GPL v3",
    "apache-2.0": "Apache 2.0",
}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# Frappe's own rule for App Title (frappe/utils/boilerplate.py); anything else is refused.
TITLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 _]*$")

SITECUSTOMIZE = r'''
import json, os, sys
_path = os.environ.get("BENCHDESK_NEWAPP_ANSWERS")
if _path:
    try:
        import click
    except Exception:
        click = None
    if click is not None:
        with open(_path) as _f:
            _ANS = {k.lower(): v for k, v in json.load(_f).items()}
        _SEEN = {}

        def _answer(text, default):
            key = " ".join(str(text).lower().split()).rstrip(":? ")
            _SEEN[key] = _SEEN.get(key, 0) + 1
            if _SEEN[key] > 3:
                sys.stderr.write("BenchDesk: the answer to '%s' was not accepted; stopping.\n" % text)
                raise SystemExit(3)
            value = _ANS.get(key)
            if value is None:
                for k in sorted(_ANS, key=len, reverse=True):
                    if k in key:
                        value = _ANS[k]
                        break
            if value is None:
                value = default() if callable(default) else default
            print("%s: %s" % (text, value), flush=True)
            return value

        def _prompt(text, default=None, *args, **kwargs):
            value = _answer(text, default)
            if value is None:
                sys.stderr.write("BenchDesk: no answer for '%s'; stopping.\n" % text)
                raise SystemExit(3)
            return value

        def _confirm(text, default=False, *args, **kwargs):
            value = _answer(text, default)
            if isinstance(value, str):
                return value.strip().lower() in ("y", "yes", "true", "1")
            return bool(value)

        click.prompt = _prompt
        click.confirm = _confirm
        try:
            import click.termui as _termui
            _termui.prompt = _prompt
            _termui.confirm = _confirm
        except Exception:
            pass
'''


def spec_problem(spec: dict) -> str | None:
    """Same rules the UI shows; `spec` keys: name, title, description, publisher,
    email, license, branch."""
    from .gitrepo import app_name_problem

    problem = app_name_problem(spec.get("name", ""))
    if problem:
        return problem
    if catalog.catalog_app(spec["name"]):
        return f"{spec['name']} is the name of a known app; pick another name."
    for key, label, limit in (("title", "App title", 80), ("description", "Description", 300),
                              ("publisher", "Publisher", 100)):
        value = spec.get(key) or ""
        if "\n" in value or len(value) > limit:
            return f"{label}: one line, at most {limit} characters."
    if spec.get("title") and not TITLE_RE.match(spec["title"]):
        return "App title: start with a letter; use only letters, digits, spaces and underscores."
    if not (spec.get("publisher") or "").strip():
        return "Publisher: your name or your company's."
    if not EMAIL_RE.match(spec.get("email") or ""):
        return "Email: give a valid address (it goes into the app's files)."
    if spec.get("license") not in LICENSES:
        return "Pick a license from the list."
    return appops.branch_problem(spec.get("branch") or "")


def answers(spec: dict) -> dict:
    """Prompt text (lower case, as Frappe asks it) -> answer."""
    return {
        "app name": spec["name"],
        "app title": spec.get("title") or spec["name"].replace("_", " ").title(),
        "app description": spec.get("description") or spec.get("title") or spec["name"],
        "app publisher": spec["publisher"],
        "app email": spec["email"],
        "app license": spec["license"],
        "github workflow": False,
        "branch name": spec["branch"],
    }


def create_app_step(spec: dict) -> Step:
    name = spec["name"]
    who = {"GIT_AUTHOR_NAME": spec["publisher"], "GIT_COMMITTER_NAME": spec["publisher"],
           "GIT_AUTHOR_EMAIL": spec["email"], "GIT_COMMITTER_EMAIL": spec["email"]}
    exports = "\n".join(f"export {k}={shlex.quote(v)}" for k, v in who.items())
    body = f"""\
if [ -d apps/{name} ] && grep -qx "{name}" sites/apps.txt 2>/dev/null; then
  echo "{name} is already on the bench, skipping"
  exit 0
fi
if [ -d apps/{name} ]; then
  # Left by an earlier try that stopped half-way? Only a fresh, untouched app is moved aside.
  if [ "$(git -C apps/{name} rev-list --count HEAD 2>/dev/null)" = 1 ] && [ -z "$(git -C apps/{name} status --porcelain 2>/dev/null)" ]; then
    mkdir -p archived/apps
    DEST=archived/apps/{name}-$(date +%Y%m%d-%H%M%S)
    mv apps/{name} "$DEST"
    echo "An unfinished {name} from an earlier try was moved to $DEST"
  else
    echo "apps/{name} already exists and has work in it. Rename or remove that folder, then press Retry."
    exit 1
  fi
fi
D=$(mktemp -d)
trap 'rm -rf "$D"' EXIT
cat > "$D/sitecustomize.py" <<'BENCHDESK_PY'
{SITECUSTOMIZE.strip()}
BENCHDESK_PY
printf '%s' {shlex.quote(json.dumps(answers(spec)))} > "$D/answers.json"
{exports}
export BENCHDESK_NEWAPP_ANSWERS="$D/answers.json"
export PYTHONPATH="$D${{PYTHONPATH:+:$PYTHONPATH}}"
bench new-app {name} < /dev/null
unset PYTHONPATH BENCHDESK_NEWAPP_ANSWERS
if ! grep -qx "{name}" sites/apps.txt; then
  echo "bench new-app did not finish: {name} isn't in sites/apps.txt"
  exit 1
fi
cd apps/{name}
# Frappe v15 doesn't ask for a branch and always starts on develop
BR={shlex.quote(spec["branch"])}
if [ "$(git rev-parse --abbrev-ref HEAD 2>/dev/null)" != "$BR" ] && [ "$(git rev-list --count HEAD 2>/dev/null)" = 1 ]; then
  git branch -m "$BR"
fi
git config user.name {shlex.quote(spec["publisher"])}
git config user.email {shlex.quote(spec["email"])}
echo "Created {name} in {BENCH_DIR}/apps/{name} on branch $(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?')"
"""
    return _exec(f"Create app {name}", body)


def push_step(name: str, owner: str, token: str | None) -> Step:
    url = f"https://github.com/{owner}/{name}.git"
    body = f"""\
cd apps/{name}
if git remote | grep -qx origin; then git remote set-url origin {shlex.quote(url)}; else git remote add origin {shlex.quote(url)}; fi
BR=$(git rev-parse --abbrev-ref HEAD)
timeout 300 git {appops.git_auth(token)}push -u origin "$BR"
echo "Pushed $BR to {url}"
"""
    return _exec(f"Push {name} to GitHub", body)


def new_app_plan(bench: dict, spec: dict, install_on: list[str], db_root_password: str | None = None,
                 github: dict | None = None, token: str | None = None) -> list[Step]:
    """`github`: {"owner", "private"} to create a repository and push, or None."""
    version = catalog.version_info(bench["frappe_version"])
    name = spec["name"]
    steps = plans.infra_steps(bench, version) + [plans.ensure_toolchain_step(version), create_app_step(spec)]
    record = {"name": name, "repo": "", "branch": spec["branch"], "private": False}
    steps.append(_action(f"Record app {name}", "record_app", app=record))
    if github:
        steps.append(_action(f"Create GitHub repository {github['owner']}/{name}", "github_create_repo",
                             owner=github["owner"], repo_name=name, private=bool(github.get("private", True)),
                             description=spec.get("description") or spec.get("title") or ""))
        steps.append(push_step(name, github["owner"], token))
        steps.append(_action(f"Record {name} on GitHub", "record_app",
                             app=dict(record, repo=f"https://github.com/{github['owner']}/{name}",
                                      private=bool(github.get("private", True)))))
    for site in install_on:
        steps.append(plans.install_app_step(site, name, db_root_password))
        steps.append(_action(f"Record {name} on {site}", "record_site_app", site=site, app=name))
    steps.append(appops.restart_processes_step())
    return steps
