"""Job plans: each user action becomes an ordered list of Steps.

A Step is either
  * "exec"   – a bash script run inside a container, or
  * "action" – a Python handler in the runner (create containers, mark state...).

Every exec script is written so that running it twice is safe. That is what
makes the Retry button work: a failed job resumes at the failed step and the
earlier steps never need to run again.
"""

from __future__ import annotations

import json
import shlex
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import catalog

WORKSPACE = "/workspace"
BENCH_DIR = f"{WORKSPACE}/frappe-bench"
TOOLS = f"{WORKSPACE}/.tools"
ENV_FILE = f"{WORKSPACE}/.benchdesk-env"
START_LOG = f"{WORKSPACE}/bench-start.log"
NETWORK = "benchdesk-net"
NVM_INSTALL_URL = "https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh"
UV_INSTALL_URL = "https://astral.sh/uv/install.sh"


# MariaDB clients >= 11.4 insist on TLS by default and refuse servers without it
# (MariaDB 10.6 for v15). Frappe shells out to the `mariadb` CLI to load SQL, so the
# bench user's client config turns TLS off; everything is on a private Docker network.
DB_CLIENT_CONF = """\
cat > "$HOME/.my.cnf" <<'BENCHDESK_CNF'
[client]
skip-ssl
BENCHDESK_CNF
"""



# Ground truth for "is this site finished?": ask its database. Frappe records installed
# apps in tabDefaultValue (defkey installed_apps). A site whose DB import failed half-way
# has a folder and an empty DB, and `bench list-apps` can still exit 0 for it.
SITE_STATE_FN = r"""
site_state() {
  local cfg="sites/$1/site_config.json" dbn dbu dbp dbh cli out
  [ -f "$cfg" ] || { echo missing; return; }
  read -r dbn dbu dbp < <(python3 -c "import json;c=json.load(open('$cfg'));print(c['db_name'],c.get('db_user',c['db_name']),c['db_password'])" 2>/dev/null) || { echo broken; return; }
  dbh=$(python3 -c "import json;print(json.load(open('sites/common_site_config.json')).get('db_host','localhost'))")
  cli=$(command -v mariadb || command -v mysql)
  out=$("$cli" -h "$dbh" -u "$dbu" -p"$dbp" -N -B -e "SELECT defvalue FROM tabDefaultValue WHERE defkey='installed_apps' AND parent IN ('__global','__default') ORDER BY parent='__global' DESC LIMIT 1" "$dbn" 2>/dev/null) || { echo broken; return; }
  case "$out" in *'"frappe"'*) echo "ok:$out" ;; *) echo broken ;; esac
}
"""


# --------------------------------------------------------------------------- names

def bench_container(bench: str) -> str:
    return f"benchdesk-{bench}"


def redis_container(bench: str) -> str:
    return f"benchdesk-{bench}-redis"


def bench_volume(bench: str) -> str:
    return f"benchdesk-{bench}-data"


def db_container(mariadb_version: str) -> str:
    return "benchdesk-mariadb-" + mariadb_version.replace(".", "-")


def site_url(site: str, web_port: int) -> str:
    return f"http://{site}:{web_port}"


# --------------------------------------------------------------------------- steps

@dataclass
class Step:
    name: str
    kind: str  # "exec" | "action"
    script: str = ""
    user: str = "frappe"
    action: str = ""
    args: dict = field(default_factory=dict)
    optional: bool = False  # failure is logged but the job continues
    retry: bool = False  # if this optional step failed, Retry runs it again (and everything after it)

    def to_dict(self) -> dict:
        return asdict(self)


def _exec(name: str, body: str, user: str = "frappe", env: bool = True, cd: bool = True) -> Step:
    lines = ["set -eo pipefail"]
    if env:
        lines.append(f"source {ENV_FILE}")
    if cd:
        lines.append(f"cd {BENCH_DIR}")
    lines.append(body.strip())
    return Step(name=name, kind="exec", script="\n".join(lines), user=user)


def _action(name: str, action: str, optional: bool = False, **args) -> Step:
    return Step(name=name, kind="action", action=action, args=args, optional=optional)


def authed_repo(repo: str, token: str | None) -> str:
    if token and repo.startswith("https://github.com/"):
        return repo.replace("https://github.com/", f"https://x-access-token:{token}@github.com/", 1)
    return repo


# --------------------------------------------------------------------------- building blocks

CACHE = "/cache"  # benchdesk-cache volume, shared by all benches created since it existed


def env_file(version: dict) -> str:
    """Sourced before every step. Download caches and the Python / Node installs live
    in the shared /cache volume when the container has it (benches created by this
    version); older benches keep everything in their own volume.

    A bench made from a ready-made image already has Python and Node in its own
    volume (the image was built without /cache): those stay where they are, so the
    bench's virtualenv and node_modules keep working, and only downloads use /cache."""
    return f"""\
if [ -d {CACHE} ] && [ -w {CACHE} ]; then BD_SHARED={CACHE}; else BD_SHARED={TOOLS}; fi
if [ -s {TOOLS}/nvm/nvm.sh ]; then BD_RUNTIME={TOOLS}; else BD_RUNTIME=$BD_SHARED; fi
export BD_SHARED BD_RUNTIME
export UV_INSTALL_DIR={TOOLS}/bin
export UV_TOOL_DIR={TOOLS}/uv-tools
export UV_TOOL_BIN_DIR={TOOLS}/bin
export UV_PYTHON_INSTALL_DIR=$BD_RUNTIME/python
export UV_CACHE_DIR=$BD_SHARED/cache/uv
export PIP_CACHE_DIR=$BD_SHARED/cache/pip
export YARN_CACHE_FOLDER=$BD_SHARED/cache/yarn
export npm_config_cache=$BD_SHARED/cache/npm
export UV_NO_MODIFY_PATH=1
export NVM_DIR=$BD_RUNTIME/nvm
export PATH={TOOLS}/bin:$PATH
if [ -s "$NVM_DIR/nvm.sh" ]; then . "$NVM_DIR/nvm.sh"; nvm use --silent {version['node']} >/dev/null 2>&1 || true; fi
export BENCHDESK_PYTHON="$(uv python find {version['python']} 2>/dev/null || true)"
"""


def toolchain_step(version: dict) -> Step:
    """Install uv, the right Python, nvm + Node, yarn and the bench CLI. Python and
    Node go to the shared cache, so the second bench of a version finds them ready."""
    py, node = version["python"], version["node"]
    body = f"""\
mkdir -p {TOOLS}/bin
if [ -f {WORKSPACE}/.benchdesk-image ]; then
  echo ">> Ready-made bench: $(head -n 1 {WORKSPACE}/.benchdesk-image)"
fi
cat > {ENV_FILE} <<'BENCHDESK_ENV'
{env_file(version)}BENCHDESK_ENV
source {ENV_FILE}
mkdir -p "$NVM_DIR" "$UV_CACHE_DIR" "$PIP_CACHE_DIR" "$YARN_CACHE_FOLDER"
echo ">> Using cache at $BD_SHARED"
# Two benches being created at once share the cache: take turns for this step.
exec 9>"$BD_SHARED/.toolchain.lock"
flock 9
if [ ! -x {TOOLS}/bin/uv ]; then
  echo ">> Installing uv"
  curl -LsSf {UV_INSTALL_URL} | sh
fi
echo ">> Python {py}"
uv python install {py}
if [ ! -s "$NVM_DIR/nvm.sh" ]; then
  echo ">> Installing nvm"
  curl -fsSL {NVM_INSTALL_URL} | PROFILE=/dev/null bash
fi
. "$NVM_DIR/nvm.sh"
echo ">> Node {node}"
# Already installed (ready-made image, or a second bench on the shared cache): use it
# without asking the internet for the newest {node}.x.
nvm use {node} >/dev/null 2>&1 || nvm install {node}
nvm use {node} >/dev/null
command -v yarn >/dev/null 2>&1 || npm install -g yarn
if ! command -v bench >/dev/null 2>&1; then
  echo ">> Installing bench CLI"
  uv tool install --python {py} frappe-bench
fi
flock -u 9
source {ENV_FILE}
echo "python: $BENCHDESK_PYTHON"
echo "node:   $(node -v)   yarn: $(yarn -v)"
echo "bench:  $(bench --version)"
"""
    return _exec("Install toolchain (Python, Node, bench CLI)", body, env=False, cd=False)


def prepare_workspace_step() -> Step:
    return _exec("Prepare workspace",
                 f"mkdir -p {WORKSPACE}\nchown frappe:frappe {WORKSPACE}\n"
                 f"if [ -d {CACHE} ]; then chown frappe:frappe {CACHE}; fi",
                 user="root", env=False, cd=False)


def init_step(frappe_version: str) -> Step:
    body = f"""\
cd {WORKSPACE}
# An interrupted `bench init` (laptop shut down, Cancel) can leave apps/frappe and env
# behind without frappe installed or its web assets built. Only skip a complete bench.
if [ -d frappe-bench/apps/frappe ] && frappe-bench/env/bin/python -c "import frappe" >/dev/null 2>&1 \
   && grep -qx frappe frappe-bench/sites/apps.txt 2>/dev/null; then
  if [ -d frappe-bench/sites/assets/frappe/dist ]; then
    echo "Bench already initialised, skipping"
    exit 0
  fi
  echo "Bench was set up but its web assets weren't built (interrupted?). Building them now..."
  cd frappe-bench
  bench build --app frappe
  exit $?
fi
if [ -d frappe-bench ]; then
  echo "Found an incomplete bench from an interrupted run; starting bench init again"
fi
rm -rf frappe-bench
bench init --skip-redis-config-generation --frappe-branch {shlex.quote(frappe_version)} \\
  --python "$BENCHDESK_PYTHON" --verbose frappe-bench
"""
    return _exec(f"bench init ({frappe_version})", body, cd=False)


def configure_step(bench: dict, db_host: str) -> Step:
    redis = redis_container(bench["name"])
    conf = {
        "db_host": db_host,
        "redis_cache": f"redis://{redis}:6379/0",
        "redis_queue": f"redis://{redis}:6379/1",
        "redis_socketio": f"redis://{redis}:6379/1",
        "developer_mode": 1,
        "live_reload": True,
    }
    body = f"""\
python3 - <<'PY'
import json, os, pathlib
p = pathlib.Path("sites/common_site_config.json")
c = json.loads(p.read_text()) if p.exists() else {{}}
c.update(json.loads({json.dumps(json.dumps(conf))}))
# Ports come from the runner at run time, so a port clash re-allocation still works.
c["webserver_port"] = int(os.environ["BENCHDESK_WEB_PORT"])
c["socketio_port"] = int(os.environ["BENCHDESK_SOCKETIO_PORT"])
p.write_text(json.dumps(c, indent=1))
print(json.dumps(c, indent=1))
PY
{DB_CLIENT_CONF}# bench init already wrote a Procfile and `setup procfile` would stop to ask
# "overwrite? [y/N]"; steps have no keyboard, so remove it first.
rm -f Procfile
bench setup procfile
sed -i '/redis/d' Procfile
cat Procfile
"""
    return _exec("Point bench at MariaDB and Redis", body)


def get_app_step(app: dict, token: str | None = None) -> Step:
    branch = f"--branch {shlex.quote(app['branch'])} " if app["branch"] else ""
    url = authed_repo(app["repo"], token if app.get("private") else None)
    # Skip only if the app is fully installed in the bench (listed in sites/apps.txt).
    # A half-finished download (laptop shut mid-clone) is removed and fetched again.
    body = f"""\
if [ -d apps/{app['name']} ] && grep -qx "{app['name']}" sites/apps.txt 2>/dev/null; then
  echo "{app['name']} already downloaded, skipping"
  exit 0
fi
if [ -d apps/{app['name']} ]; then
  echo "Found an incomplete download of {app['name']}; removing it and starting again"
  rm -rf apps/{app['name']}
fi
bench get-app {branch}{shlex.quote(url)}
"""
    if app.get("private") and token:
        body += f"git -C apps/{app['name']} remote set-url upstream {shlex.quote(app['repo'])} || true\n"
    label = f"Get app {app['name']}" + (f" ({app['branch']})" if app["branch"] else "")
    return _exec(label, body)


def _create_site_cmd(site: str, db_root_password: str, admin_password: str, force: str) -> str:
    q = shlex.quote(site)
    return (f"bench new-site {q} {force}--db-root-password {shlex.quote(db_root_password)} "
            f"--admin-password {shlex.quote(admin_password)} --mariadb-user-host-login-scope=%\n"
            f"bench --site {q} set-config developer_mode 1\n")


def new_site_step(site: str, db_root_password: str, admin_password: str = "admin") -> Step:
    body = (DB_CLIENT_CONF + SITE_STATE_FN + f"""
STATE=$(site_state {shlex.quote(site)})
case "$STATE" in
  ok:*) echo "Site {site} already exists, skipping"; exit 0 ;;
  broken) echo "Found an incomplete site {site} (database not set up); creating it again" ;;
esac
FORCE=""
[ "$STATE" = broken ] && FORCE="--force "
""" + _create_site_cmd(site, db_root_password, admin_password, "$FORCE"))
    return _exec(f"Create site {site}", body)


DEPSCAN_SRC = (Path(__file__).with_name("depscan.py")).read_text(encoding="utf-8")


def install_app_step(site: str, app: str, db_root_password: str | None = None,
                     admin_password: str = "admin") -> Step:
    """Install an app, and before it the bench apps it needs, in the order their code
    calls for (depscan.py); if the site turns out to be half-created, rebuild it first."""
    if db_root_password:
        repair = ('  echo "Site {site} is incomplete; creating it again before installing {app}"\n'
                  .format(site=site, app=app)
                  + "  " + _create_site_cmd(site, db_root_password, admin_password, "--force ")
                  .replace("\n", "\n  ").rstrip() + "\n"
                  + f"  STATE=$(site_state {shlex.quote(site)})\n")
    else:
        repair = (f'  echo "Site {site} is incomplete (its database was not set up). '
                  f'Create the site again, then install {app}."\n  exit 1\n')
    body = (DB_CLIENT_CONF + SITE_STATE_FN + f"""
STATE=$(site_state {shlex.quote(site)})
if [ "$STATE" = missing ] || [ "$STATE" = broken ]; then
{repair}fi
case "$STATE" in
  *'"{app}"'*) echo "{app} already installed on {site}, skipping"; exit 0 ;;
esac
export BENCHDESK_SITE_STATE="$STATE"
python3 -u - {shlex.quote(site)} install-app {app} <<'BENCHDESK_DEPSCAN'
{DEPSCAN_SRC}
BENCHDESK_DEPSCAN
""")
    return _exec(f"Install {app} on {site}", body)


def start_bench_step() -> Step:
    body = f"""\
if pgrep -f "[h]oncho start" >/dev/null; then
  echo "Bench is already running"
  exit 0
fi
: > {START_LOG}
nohup setsid bench start >> {START_LOG} 2>&1 < /dev/null &
sleep 5
tail -n 20 {START_LOG}
"""
    return _exec("Start bench processes", body)


def ensure_toolchain_step(version: dict) -> Step:
    """Fast path when the toolchain already exists; full install otherwise.

    "Exists" means: with the bench's env loaded, `bench`, this version's Python and
    this version's Node all answer. (The bench CLI can be the one frappe/bench ships
    in ~/.local/bin, so looking only in .tools/bin re-ran the full step on every start.)"""
    full = toolchain_step(version)
    body = f"""\
{DB_CLIENT_CONF}if [ -f {ENV_FILE} ] && (
  source {ENV_FILE}
  command -v bench && [ -x "$BENCHDESK_PYTHON" ] && node -v | grep -q '^v{version['node']}\\.'
) >/dev/null 2>&1; then
  echo "Toolchain present"
  exit 0
fi
bash -c {shlex.quote(full.script)}
"""
    return _exec("Check toolchain", body, env=False, cd=False)


# --------------------------------------------------------------------------- plans

def infra_steps(bench: dict, version: dict) -> list[Step]:
    return [
        _action("Create Docker network", "ensure_network"),
        _action(f"Start MariaDB {version['mariadb']}", "ensure_mariadb", version=version["mariadb"]),
        _action("Create bench containers", "ensure_bench_containers", bench=bench["name"]),
    ]


def create_bench_plan(bench: dict, apps: list[dict], sites: list[dict], db_root_password: str,
                      token: str | None = None) -> list[Step]:
    version = catalog.version_info(bench["frappe_version"])
    steps = infra_steps(bench, version)
    steps += [
        prepare_workspace_step(),
        toolchain_step(version),
        init_step(bench["frappe_version"]),
        configure_step(bench, db_container(version["mariadb"])),
    ]
    steps += [get_app_step(a, token) for a in apps]
    for site in sites:
        steps += site_steps(site, db_root_password)
    steps.append(_action("Mark bench ready", "set_status", bench=bench["name"], status="stopped"))
    steps.append(_action("Start bench", "start_bench", bench=bench["name"]))
    return steps


def site_steps(site: dict, db_root_password: str) -> list[Step]:
    steps = [new_site_step(site["name"], db_root_password, site.get("admin_password") or "admin")]
    steps += [install_app_step(site["name"], app, db_root_password, site.get("admin_password") or "admin")
              for app in site.get("apps", [])]
    steps.append(_action(f"Record site {site['name']}", "record_site", site=site["name"],
                         apps=site.get("apps", [])))
    if site.get("apps"):
        steps.append(note_installed_step(site["name"]))
    return steps


def note_installed_step(site: str) -> Step:
    return _action(f"Record apps installed on {site} as dependencies", "note_installed_apps",
                   optional=True, site=site)


def start_plan(bench: dict) -> list[Step]:
    version = catalog.version_info(bench["frappe_version"])
    return infra_steps(bench, version) + [
        ensure_toolchain_step(version),
        start_bench_step(),
        _action("Mark running", "set_status", bench=bench["name"], status="running"),
    ]


def stop_plan(bench: dict) -> list[Step]:
    return [_action("Stop bench containers", "stop_bench_containers", bench=bench["name"]),
            _action("Mark stopped", "set_status", bench=bench["name"], status="stopped")]


def add_app_plan(bench: dict, app: dict, install_on: list[str], token: str | None,
                 db_root_password: str | None = None) -> list[Step]:
    version = catalog.version_info(bench["frappe_version"])
    steps = infra_steps(bench, version) + [ensure_toolchain_step(version), get_app_step(app, token)]
    steps.append(_action(f"Record app {app['name']}", "record_app", app=app))
    for site in install_on:
        steps.append(install_app_step(site, app["name"], db_root_password))
        steps.append(_action(f"Record {app['name']} on {site}", "record_site_app", site=site,
                             app=app["name"]))
        steps.append(note_installed_step(site))
    return steps


def add_apps_then_retry_plan(bench: dict, apps: list[dict], job_id: str, token: str | None = None) -> list[Step]:
    """A job stopped because apps were missing: fetch them onto the bench, then retry it.
    The retried install reads the apps again and installs the new ones on the site first."""
    version = catalog.version_info(bench["frappe_version"])
    steps = infra_steps(bench, version) + [ensure_toolchain_step(version)]
    for app in apps:
        steps.append(get_app_step(app, token))
        steps.append(_action(f"Record app {app['name']}", "record_app", app=app))
    steps.append(_action("Retry the job that failed", "retry_job", job_id=job_id))
    return steps


def new_app_plan(**kwargs) -> list[Step]:
    """bench new-app (+ GitHub repository); lives in newapp.py, named here so Retry finds it."""
    from .newapp import new_app_plan as plan
    return plan(**kwargs)


def add_site_plan(bench: dict, site: dict, db_root_password: str) -> list[Step]:
    version = catalog.version_info(bench["frappe_version"])
    return infra_steps(bench, version) + [ensure_toolchain_step(version)] + site_steps(site, db_root_password)


def install_app_plan(bench: dict, site: str, app: str, db_root_password: str | None = None) -> list[Step]:
    version = catalog.version_info(bench["frappe_version"])
    return infra_steps(bench, version) + [
        ensure_toolchain_step(version),
        install_app_step(site, app, db_root_password),
        _action(f"Record {app} on {site}", "record_site_app", site=site, app=app),
        note_installed_step(site),
    ]


def site_command_plan(bench: dict, title: str, command: str) -> list[Step]:
    version = catalog.version_info(bench["frappe_version"])
    return infra_steps(bench, version) + [ensure_toolchain_step(version), _exec(title, command)]


def delete_bench_plan(bench: dict, db_root_password: str) -> list[Step]:
    steps: list[Step] = [_action("Start existing containers", "start_existing_containers",
                                 optional=True, bench=bench["name"])]
    for site in bench.get("sites", []):
        name = shlex.quote(site["name"])
        steps.append(Step(
            name=f"Drop site {site['name']}", kind="exec", user="frappe",
            script=(f"source {ENV_FILE} 2>/dev/null || true\ncd {BENCH_DIR} 2>/dev/null || exit 0\n"
                    f"bench drop-site {name} --db-root-password {shlex.quote(db_root_password)} "
                    f"--no-backup --force"),
            optional=True,
        ))
    steps.append(_action("Remove containers and volume", "remove_bench", bench=bench["name"]))
    return steps
