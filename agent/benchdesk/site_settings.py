"""Per-site switches (developer mode, server scripts, maintenance, scheduler...).

Reading is one quick script that looks at site_config.json, common_site_config.json
and System Settings in the site's database. Changing a switch runs the matching
bench command. Both run synchronously because they take a few seconds at most.
"""

from __future__ import annotations

import json
import shlex

from . import plans

# key -> label, help text, commands to turn on / off ({site} is replaced, already quoted)
SETTINGS: dict[str, dict] = {
    "developer_mode": {
        "label": "Developer mode",
        "help": "Create and edit DocTypes, export customizations to your app's files.",
        "on": ["bench --site {site} set-config -p developer_mode 1", "bench --site {site} clear-cache"],
        "off": ["bench --site {site} set-config -p developer_mode 0", "bench --site {site} clear-cache"],
    },
    "server_script_enabled": {
        "label": "Server Scripts",
        "help": "Allow Server Scripts and System Console Python on this site.",
        "on": ["bench --site {site} set-config -p server_script_enabled true", "bench --site {site} clear-cache"],
        "off": ["bench --site {site} set-config -p server_script_enabled false", "bench --site {site} clear-cache"],
    },
    "scheduler": {
        "label": "Scheduler",
        "help": "Run scheduled jobs (auto email, recurring documents, cleanups).",
        "on": ["bench --site {site} enable-scheduler", "bench --site {site} set-config -p pause_scheduler 0"],
        "off": ["bench --site {site} disable-scheduler"],
    },
    "maintenance_mode": {
        "label": "Maintenance mode",
        "help": "Show the 'under maintenance' page to everyone except Administrator.",
        "on": ["bench --site {site} set-maintenance-mode on"],
        "off": ["bench --site {site} set-maintenance-mode off"],
    },
    "mute_emails": {
        "label": "Mute emails",
        "help": "Never send real emails. Turn on when testing with a copy of production data.",
        "on": ["bench --site {site} set-config -p mute_emails 1"],
        "off": ["bench --site {site} set-config -p mute_emails 0"],
    },
    "allow_tests": {
        "label": "Allow tests",
        "help": "Needed to run `bench run-tests` on this site.",
        "on": ["bench --site {site} set-config -p allow_tests 1"],
        "off": ["bench --site {site} set-config -p allow_tests 0"],
    },
}

_READ_PY = r'''
import json, subprocess, sys
site = sys.argv[1]
common = json.load(open("sites/common_site_config.json"))
conf = json.load(open(f"sites/{site}/site_config.json"))
def on(key):
    v = conf.get(key, common.get(key, 0))
    return v in (1, True, "1", "true", "True")
out = {k: on(k) for k in ("developer_mode", "server_script_enabled", "maintenance_mode",
                          "mute_emails", "allow_tests")}
scheduler = None
try:
    cli = subprocess.run(["bash", "-c", "command -v mariadb || command -v mysql"],
                         capture_output=True, text=True).stdout.strip()
    r = subprocess.run([cli, "-h", common.get("db_host", "localhost"),
                        "-u", conf.get("db_user", conf["db_name"]), f"-p{conf['db_password']}",
                        "-N", "-B", "-e",
                        "SELECT value FROM tabSingles WHERE doctype='System Settings' "
                        "AND field='enable_scheduler'", conf["db_name"]],
                       capture_output=True, text=True, timeout=15)
    if r.returncode == 0:
        scheduler = r.stdout.strip() == "1" and not on("pause_scheduler")
except Exception:
    pass
out["scheduler"] = scheduler
print("BENCHDESK_JSON " + json.dumps(out))
'''


def _prelude() -> str:
    return (f"source {plans.ENV_FILE} 2>/dev/null\n" + plans.DB_CLIENT_CONF + f"cd {plans.BENCH_DIR}\n")


def read_script(site: str) -> str:
    return _prelude() + f"python3 - {shlex.quote(site)} <<'PY'\n{_READ_PY}\nPY\n"


def parse_read(output: str) -> dict | None:
    for line in reversed(output.splitlines()):
        if line.startswith("BENCHDESK_JSON "):
            return json.loads(line[len("BENCHDESK_JSON "):])
    return None


def set_script(site: str, key: str, value: bool) -> str:
    cmds = SETTINGS[key]["on" if value else "off"]
    q = shlex.quote(site)
    return _prelude() + "set -e\n" + "\n".join(c.format(site=q) for c in cmds) + "\n"


def admin_password_script(site: str, password: str) -> str:
    return (_prelude() + "set -e\n"
            + f"bench --site {shlex.quote(site)} set-admin-password {shlex.quote(password)}\n")


def describe() -> list[dict]:
    return [{"key": k, "label": v["label"], "help": v["help"]} for k, v in SETTINGS.items()]


# --------------------------------------------------------------------------- "Open site"
# Runs on the site's own origin (served from sites/assets), so it can see the site's
# login cookie. Logged in (any user) -> keep it. Guest -> use the one-time
# Administrator session passed in the URL fragment (fragments never reach server logs).
OPEN_HELPER_HTML = """<!doctype html><meta charset="utf-8"><title>Opening…</title>
<body style="font-family:system-ui;color:#666;padding:40px">Opening site…
<script>
(function () {
  var p = new URLSearchParams(location.hash.slice(1));
  var to = p.get("to") || "/app";
  if (to.charAt(0) !== "/" || to.charAt(1) === "/") to = "/app";
  var sid = p.get("sid");
  history.replaceState(null, "", location.pathname);
  fetch("/api/method/frappe.auth.get_logged_user", { credentials: "same-origin" })
    .then(function (r) {
      if (r.ok) { location.replace(to); return; }
      if (sid) { location.replace(to + (to.indexOf("?") < 0 ? "?" : "&") + "sid=" + encodeURIComponent(sid)); return; }
      location.replace("/login?redirect-to=" + encodeURIComponent(to));
    })
    .catch(function () { location.replace(to); });
})();
</script>"""

OPEN_HELPER_PATH = "assets/benchdesk-open.html"

_LOGIN_PY = r'''
import sys
import frappe
from frappe.auth import CookieManager, LoginManager
frappe.init(site=sys.argv[1], sites_path=".")
frappe.connect()
try:
    frappe.utils.set_request(path="/")
    frappe.local.cookie_manager = CookieManager()
    frappe.local.login_manager = LoginManager()
    frappe.local.login_manager.login_as("Administrator")
    frappe.db.commit()
    print("BENCHDESK_SID " + frappe.session.sid)
finally:
    frappe.destroy()
'''


def open_site_script(site: str) -> str:
    """Write the helper page (bench build may wipe assets, so always rewrite it) and
    create a one-time Administrator session."""
    return (_prelude()
            + f"mkdir -p sites/assets\ncat > sites/{OPEN_HELPER_PATH} <<'BENCHDESK_HTML'\n"
            + OPEN_HELPER_HTML + "\nBENCHDESK_HTML\n"
            + f"cd sites\n../env/bin/python - {shlex.quote(site)} <<'PY' 2>&1 | tail -n 5\n{_LOGIN_PY}\nPY\n")


def parse_sid(output: str) -> str | None:
    for line in reversed(output.splitlines()):
        if line.startswith("BENCHDESK_SID "):
            sid = line.split(" ", 1)[1].strip()
            return sid if sid and sid != "Guest" else None
    return None
