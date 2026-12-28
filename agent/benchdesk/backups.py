"""Backups: list, download, and restore (from this site's backups or from an upload).

Restoring a copy of production is the main use, so the defaults make the copy safe for
development: emails muted, scheduler off, a known Administrator password, migrate to
this bench's app versions, and apps the bench doesn't have removed from the site.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass

from . import plans

# Frappe names backups like 20261203_101500-gepl_localhost-database.sql.gz
BACKUP_FILE_RE = re.compile(r"^[\w.-]+\.(sql\.gz|sql|tar|tgz|tar\.gz|json)$")
KIND_SUFFIXES = [
    ("database", ("-database.sql.gz", "-database-enc.sql.gz", "-database.sql")),
    ("private", ("-private-files.tar", "-private-files.tgz", "-private-files-enc.tar")),
    ("public", ("-files.tar", "-files.tgz", "-files-enc.tar")),
    ("config", ("-site_config_backup.json", "-site_config_backup-enc.json")),
]
RESTORE_DIR = f"{plans.WORKSPACE}/restore"


def backup_dir(site: str) -> str:
    return f"{plans.BENCH_DIR}/sites/{site}/private/backups"


def list_script(site: str) -> str:
    return f"""python3 - {shlex.quote(backup_dir(site))} <<'PY'
import json, os, sys
d = sys.argv[1]
out = []
if os.path.isdir(d):
    for n in os.listdir(d):
        p = os.path.join(d, n)
        if os.path.isfile(p):
            st = os.stat(p)
            out.append({{"name": n, "size": st.st_size, "mtime": st.st_mtime}})
print("BENCHDESK_JSON " + json.dumps(out))
PY
"""


def kind_of(name: str) -> tuple[str, str] | None:
    """('database', '<prefix>') for a backup file name, None if unrelated.
    Private files are checked before public because '-private-files.tar' also ends
    in '-files.tar'."""
    for kind, suffixes in KIND_SUFFIXES:
        for suffix in suffixes:
            if name.endswith(suffix):
                return kind, name[: -len(suffix)]
    return None


def group(files: list[dict]) -> list[dict]:
    """Group files of one backup run (same timestamp prefix), newest first."""
    sets: dict[str, dict] = {}
    for f in files:
        k = kind_of(f["name"])
        if not k:
            continue
        kind, prefix = k
        entry = sets.setdefault(prefix, {"id": prefix, "files": {}, "size": 0, "mtime": 0,
                                         "encrypted": False})
        entry["files"][kind] = {"name": f["name"], "size": f["size"]}
        entry["size"] += f["size"]
        entry["mtime"] = max(entry["mtime"], f["mtime"])
        entry["encrypted"] = entry["encrypted"] or "-enc." in f["name"]
    return sorted((s for s in sets.values() if "database" in s["files"]),
                  key=lambda s: s["mtime"], reverse=True)


def parse_json_line(output: str):
    for line in reversed(output.splitlines()):
        if line.startswith("BENCHDESK_JSON "):
            return json.loads(line[len("BENCHDESK_JSON "):])
    return None


# --------------------------------------------------------------------------- restore plan

@dataclass
class RestoreOptions:
    admin_password: str | None = "admin"   # None = keep the backup's password
    mute_emails: bool = True
    disable_scheduler: bool = True
    migrate: bool = True
    encryption_key: str | None = None
    skip_tables: tuple = ()             # slim copy: leave these tables empty (sqlcut)
    # The original site's encryption_key (site_config.json), so passwords saved in the
    # database (email accounts, API secrets) can still be read in the copy.
    site_encryption_key: str | None = None


SQLCUT_PATH = f"{plans.TOOLS}/sqlcut.py"


def _sqlcut_install() -> str:
    """Write sqlcut.py (stdlib-only) into the bench so it runs next to the backup."""
    from pathlib import Path

    source = (Path(__file__).with_name("sqlcut.py")).read_text()
    assert "\nBENCHDESK_SQLCUT\n" not in source
    return f"mkdir -p {plans.TOOLS}\ncat > {SQLCUT_PATH} <<'BENCHDESK_SQLCUT'\n{source}\nBENCHDESK_SQLCUT\n"


def restore_step(site: str, db_file: str, public: str | None, private: str | None,
                 db_root_password: str, opts: RestoreOptions) -> plans.Step:
    q = shlex.quote
    slim = ""
    source = db_file
    if opts.skip_tables:
        # Stream the backup once, leaving the chosen tables empty, and restore the copy.
        source = f"{RESTORE_DIR}/slim-$$.sql.gz"
        skips = " ".join(f"--skip {q(t)}" for t in opts.skip_tables)
        slim = (_sqlcut_install()
                + f"mkdir -p {RESTORE_DIR}\n"
                + f'SLIM="{source}"\ntrap \'rm -f "$SLIM"\' EXIT\n'
                + f'echo "Making a slim copy (leaving {len(opts.skip_tables)} history/log tables empty)..."\n'
                + f'python3 {SQLCUT_PATH} {q(db_file)} "$SLIM" --no-preset {skips}\n')
        source = '"$SLIM"'
    src = source if opts.skip_tables else q(db_file)
    key = f" --encryption-key {q(opts.encryption_key)}" if opts.encryption_key else ""
    full = f"bench --site {q(site)} restore {src} --db-root-password {q(db_root_password)} --force{key}"
    if public:
        full += f" --with-public-files {q(public)}"
    if private:
        full += f" --with-private-files {q(private)}"
    # Backups made with `bench backup --exclude/--include` are "partial": Frappe refuses
    # `restore` for them. `partial-restore` loads them into the existing site, so the
    # left-out tables stay there (empty for a new site). Files are unpacked the way
    # Frappe's restore does it.
    unpack = ""
    for tar in (public, private):
        if tar:
            unpack += (f'  cp {q(tar)} "sites/{site}/" && (cd "sites/{site}" && '
                       f'tar xf "$(basename {q(tar)})" --strip 2 && rm -f "$(basename {q(tar)})")\n')
    cmd = f"""KIND=$(python3 -c "import gzip,sys; p=sys.argv[1]; f=gzip.open(p) if p.endswith('.gz') else open(p,'rb'); print('partial' if b'Partial Backup' in f.read(256) else 'full')" {src})
if [ "$KIND" = partial ]; then
  echo "This is a partial backup (made with --exclude/--include): using partial-restore"
  bench --site {q(site)} partial-restore {src}{key}
{unpack}else
  {full}
fi"""
    body = (plans.DB_CLIENT_CONF + slim
            + f'echo "Restoring {site} from $(basename {q(db_file)}) — large databases take a while"\n'
            + cmd + "\n")
    return plans._exec(f"Restore database{' and files' if public or private else ''} into {site}", body)


def drop_missing_apps_step(site: str) -> plans.Step:
    """A production backup may list apps this bench doesn't have; Frappe then fails
    to migrate or even load. Remove them from the site's installed apps."""
    body = plans.DB_CLIENT_CONF + plans.SITE_STATE_FN + f"""
STATE=$(site_state {shlex.quote(site)})
case "$STATE" in ok:*) ;; *) echo "Site database not readable after restore"; exit 1 ;; esac
INSTALLED=$(printf '%s' "${{STATE#ok:}}" | python3 -c "import json,sys; print(' '.join(json.load(sys.stdin)))")
MISSING=""
for app in $INSTALLED; do
  grep -qx "$app" sites/apps.txt || MISSING="$MISSING $app"
done
if [ -z "$MISSING" ]; then
  echo "All apps from the backup are on this bench"
  exit 0
fi
echo "Not on this bench, removing from the site:$MISSING"
for app in $MISSING; do
  bench --site {shlex.quote(site)} remove-from-installed-apps "$app"
done
"""
    return plans._exec(f"Check apps on {site}", body)


def after_restore_steps(site: str, opts: RestoreOptions) -> list[plans.Step]:
    q = shlex.quote(site)
    steps = []
    if opts.site_encryption_key:
        steps.append(plans._exec(f"Keep {site}'s encryption key",
                                 f"bench --site {q} set-config encryption_key "
                                 f"{shlex.quote(opts.site_encryption_key)}"))
    steps.append(drop_missing_apps_step(site))
    if opts.migrate:
        steps.append(plans._exec(f"Migrate {site} to this bench's app versions",
                                 plans.DB_CLIENT_CONF + f"bench --site {q} migrate"))
    safety = []
    if opts.mute_emails:
        safety.append(f"bench --site {q} set-config -p mute_emails 1")
    if opts.disable_scheduler:
        safety.append(f"bench --site {q} disable-scheduler")
    if opts.admin_password:
        safety.append(f"bench --site {q} set-admin-password {shlex.quote(opts.admin_password)}")
    safety.append(f"bench --site {q} set-config -p developer_mode 1")
    safety.append(f"bench --site {q} clear-cache")
    steps.append(plans._exec("Make the copy safe for development", "\n".join(safety)))
    steps.append(plans._action(f"Record apps on {site}", "sync_site_apps", site=site))
    return steps


def restore_existing_plan(bench: dict, site: str, backup: dict, db_root_password: str,
                          opts: RestoreOptions, with_files: bool) -> list[plans.Step]:
    from . import catalog

    version = catalog.version_info(bench["frappe_version"])
    d = backup_dir(site)
    files = backup["files"]
    db = f"{d}/{files['database']['name']}"
    public = f"{d}/{files['public']['name']}" if with_files and "public" in files else None
    private = f"{d}/{files['private']['name']}" if with_files and "private" in files else None
    return (plans.infra_steps(bench, version) + [plans.ensure_toolchain_step(version)]
            + [restore_step(site, db, public, private, db_root_password, opts)]
            + after_restore_steps(site, opts))


def restore_upload_plan(bench: dict, site: str, new_site: bool, upload_id: str, names: dict,
                        db_root_password: str, opts: RestoreOptions) -> list[plans.Step]:
    """`names`: {'database': 'x.sql.gz', 'public': 'y.tar', 'private': 'z.tar'} as uploaded."""
    from . import catalog

    version = catalog.version_info(bench["frappe_version"])
    target = f"{RESTORE_DIR}/{upload_id}"
    steps = plans.infra_steps(bench, version) + [plans.ensure_toolchain_step(version)]
    steps.append(plans._action("Copy backup into the bench", "copy_upload", upload_id=upload_id, dest=target))
    if new_site:
        steps.append(plans.new_site_step(site, db_root_password))
        steps.append(plans._action(f"Record site {site}", "record_site", site=site, apps=[]))
    steps.append(restore_step(site, f"{target}/{names['database']}",
                              f"{target}/{names['public']}" if names.get("public") else None,
                              f"{target}/{names['private']}" if names.get("private") else None,
                              db_root_password, opts))
    steps += after_restore_steps(site, opts)
    steps.append(plans._exec("Remove the uploaded copy", f"rm -rf {shlex.quote(target)}", cd=False))
    steps.append(plans._action("Remove upload from BenchDesk", "remove_upload", upload_id=upload_id,
                               optional=True))
    return steps
