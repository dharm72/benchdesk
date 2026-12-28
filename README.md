# BenchDesk

**Frappe & ERPNext benches on your laptop, without the terminal.**

Run one command. Then, in your browser, pick a Frappe version, tick the apps you need, name your
sites and click **Create**. BenchDesk sets up the right Python, Node, MariaDB, Redis and bench for
you, and gives you a dashboard with live stats, logs, settings switches, backups and restore.

Works on **Windows, macOS and Linux**. The only thing you install is Docker.

![Dashboard](docs/screenshots/dashboard.png)

## Install

1. Install **Docker Desktop** (Windows/macOS) or **Docker Engine** (Linux) and start it.
   Give it **6 GB of memory or more** if you'll use ERPNext.
2. Run the installer:

   **Windows** (PowerShell):

   ```powershell
   irm https://raw.githubusercontent.com/dharm72/benchdesk/main/install.ps1 | iex
   ```

   **macOS / Linux**:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/dharm72/benchdesk/main/install.sh | bash
   ```

3. Your browser opens **<http://localhost:8800>**. Click **+ New bench**.

**Setting it up for a team?** See [docs/team-setup.md](docs/team-setup.md): a message to
send your developers, how to pass a site along, private apps, and staying on one version.

A bench with Frappe alone or Frappe + ERPNext starts from a **ready-made bench** and takes a few
minutes (plus a one-time download of a few GB). Other app choices take 15–25 minutes the first
time (it downloads Python, Node and the apps); later benches reuse those downloads.

## Using it

| | |
|---|---|
| **Create a bench** | Version (v15 / v16) → apps (ERPNext, HRMS, India Compliance, CRM, Helpdesk, LMS… or any Git repo, private too) → sites → Create. Every step can be cancelled and retried. |
| **Open a site** | **Open site** logs you in as Administrator if nobody is logged in yet (password `admin`). Sites live at `http://<name>.localhost:<port>`. |
| **Code** | **Open in VS Code** (needs the *Dev Containers* extension) attaches to the bench at `/workspace/frappe-bench`. Shell: `docker exec -it benchdesk-<bench> bash`. |
| **Switches** | Per site: developer mode, server scripts, scheduler, maintenance mode, mute emails, allow tests, admin password. |
| **Backups** | Back up, download, restore — or upload a production backup into a new site; it's made safe for development (emails muted, scheduler off). |
| **Logs** | Per process (web, worker, socketio, scheduler, watch), search, errors highlighted, download. |
| **Import from WSL** | Already have benches you set up by hand in WSL (Ubuntu…)? The Windows installer finds them and offers to copy them in. See [below](#import-benches-from-wsl). |

<p>
  <img src="docs/screenshots/new-bench.png" width="49%" alt="New bench wizard">
  <img src="docs/screenshots/bench.png" width="49%" alt="Bench overview">
</p>

## Import benches from WSL

On Windows, many Frappe developers already have a bench they set up by hand in WSL
(`~/frappe-bench` in Ubuntu). BenchDesk runs in Docker and can't use that bench directly, but
it can **copy** it: the installer looks inside every WSL Linux and, if it finds benches, shows
what each one will become and asks which to import. To do it later, run this in PowerShell (the
dashboard shows it too, with a Copy button):

```powershell
irm http://localhost:8800/api/wsl/import.ps1 | iex
```

For each bench you pick, BenchDesk:

1. **Sets up the same bench in Docker:** the same Frappe version (v15 or v16), the same apps on
   the branches checked out in WSL, downloaded from each app's git remote (private ones through
   your connected GitHub account).
2. **Backs up every site inside WSL** (`bench backup --with-files`, started for you, MariaDB too
   if it isn't running) into `%LOCALAPPDATA%\BenchDesk\wsl-import`.
3. **Restores each backup into a new site** with a `.localhost` name (`site1.local` becomes
   `site1.localhost`), made safe for development: emails muted, scheduler off, Administrator
   password `admin`. The site keeps its encryption key, so saved passwords still work.

**Your WSL bench isn't changed.** Keep using it or remove it yourself. What doesn't come along:

* **Code that isn't pushed:** uncommitted files and commits that are only on your computer. The
  import lists them first: commit and push, then import.
* **Apps with no git remote** (made with `bench new-app` and never pushed): push them to GitHub
  first. You can still import without them; their data stays in the site's database.
* **Frappe v14 and older**, and **PostgreSQL** sites: BenchDesk sets up v15/v16 on MariaDB.

If a step fails, fix it (or press **Retry** on the job page) and run the import again: it
continues where it stopped and never creates the bench twice.

## Update, stop, uninstall

* **Update:** run the install command again. Your benches and sites are kept.
* **Stop BenchDesk:** `docker stop benchdesk-agent` (benches keep running until you stop them in
  the UI or quit Docker).
* **Uninstall:** delete your benches in the UI first, then
  `docker rm -f benchdesk-agent` and `docker volume rm benchdesk-data benchdesk-cache`.
  MariaDB containers are `benchdesk-mariadb-10-6` / `benchdesk-mariadb-11-8` with their
  `-data` volumes.

## Troubleshooting

* **"Docker isn't reachable"** — start Docker Desktop and wait for *Engine running*.
* **A step failed** — open the job log; the red box shows the real error line. Fix the cause
  (internet, memory, a wrong branch) and press **Retry**: it continues from that step.
* **An app's install stops** (`Unknown column`, `DocType ... not found`, "Skipping fixture
  syncing") — the job log starts with what the apps need from each other; *Apps → App
  dependencies* shows it too. Usually an app needs another one that isn't on the bench, or two
  apps need each other: give the notes to the app's developer.
* **"An app this needs isn't on the bench"** on a failed job — an app declares another in
  `required_apps`, or uses its DocTypes (a Table field, Custom Fields) without declaring it.
  Press **Add erpnext and retry** (or whichever app it names): BenchDesk downloads it to the
  bench and continues the job from the failed step, installing it on the site first. It knows
  the standard apps' DocTypes and your saved custom apps; for any other app it tells you to add
  it on the Apps tab, then press Retry.
* **Low memory / slow** — stop benches you aren't using (**Stop all** on the dashboard), or raise
  Docker's memory. On Windows: `%UserProfile%\.wslconfig` → `[wsl2]` `memory=6GB`, then `wsl --shutdown`.
* **Port 8800 is taken** — set `BENCHDESK_PORT=8900` before running the installer.

## How it works

```
 Browser ──► BenchDesk agent (FastAPI + React UI, port 8800, container)
                │  talks to Docker through /var/run/docker.sock
                ▼
   benchdesk-net (Docker network)
     ├── benchdesk-mariadb-10-6   shared by all v15 benches
     ├── benchdesk-mariadb-11-8   shared by all v16 benches
     ├── benchdesk-<bench>        frappe/bench image, code in volume benchdesk-<bench>-data
     └── benchdesk-<bench>-redis  one Redis per bench (no queue/cache collisions)
```

* **Toolchain per bench.** uv installs Python 3.11 (v15) or 3.14 (v16), nvm installs Node 20 or 24,
  and the bench CLI goes in with `uv tool`. All of it lives inside the bench volume, so it
  survives container re-creation and never touches your machine.
* **Jobs, not scripts.** Every action is a list of steps. Each step is written so it is safe to run
  twice, so when something fails (a pip timeout, a yarn error) **Retry** continues from the failed
  step instead of starting over.
* **Sites on `*.localhost`.** Browsers resolve `anything.localhost` to your machine, so
  `http://gepl.localhost:8001` works with no hosts-file edits. Each bench gets its own web and
  socketio ports (8001/9001, 8002/9002, ...). If a port is taken on your computer, the next free
  one is used automatically.
* **App catalog** (`agent/benchdesk/catalog.json`) maps every app to the branch that matches the
  Frappe version and knows dependencies (hrms and india_compliance need erpnext).
* **Your own apps from GitHub:** paste the repository link and BenchDesk reads the rest: the
  app's name and title, its branches (the ones made for the bench's Frappe version first),
  whether it is private, and which apps it needs. Pick a branch from the list and BenchDesk
  checks it fits the bench's Frappe version (from the app's `pyproject.toml`, else the branch
  name); a branch made for another version is refused before anything is downloaded.
* **Install order from the code:** before installing, BenchDesk reads every app on the bench
  (DocTypes, fixtures, custom fields, `hooks.py`, imports) to see which app needs which, even
  when `required_apps` is missing. It installs the apps an app needs first, also when they
  weren't ticked for the site. When apps need each other, it installs them anyway (the app
  that stops is finished with `install-app --force`, then `migrate` imports skipped fixtures).
  *Apps → App dependencies → Check* shows the order and, per app, what its developer should
  fix: the `required_apps` line to add, cycles, DocTypes that no app on the bench has.
* **New apps:** *Apps → Create a new app* runs `bench new-app` from a form (title, publisher,
  email, license, branch), installs it on the sites you pick and, with a connected GitHub
  account, creates the repository (private by default) and pushes the first commit.
* **GitHub account:** *Connect GitHub* (top right) saves one token for all benches; private apps
  are then read, cloned and updated without asking for a token again.
* **Login** for new sites: `Administrator` / `admin`.

## Dashboard

* **Live per bench:** CPU, memory (bench + its Redis) against what Docker has, disk used by the
  bench volume, uptime, and which Frappe processes are up (web, socket.io, worker, scheduler, watcher).
  A process that died is flagged with a hint to restart.
* **Stop all** frees memory in one click.
* **Logs:** a tab per process, search, errors-only filter, red highlighting for tracebacks, pause,
  and download.
* **Notifications** when a long job finishes (in the page, and as a desktop notification if the tab
  is in the background).
* Deleting a bench lists exactly what will be removed and asks you to type its name.

## Backups and copies of production

* Each site lists its backups: download the database, public files, private files or config,
  **Restore** one, or **Back up now**.
* **Restore from a backup file** uploads a backup from Frappe Cloud, a server or another
  BenchDesk into a **new site** or over an existing one.
* A restored copy is made safe for development by default: emails muted, scheduler off,
  Administrator password set to `admin`, migrated to this bench's app versions, developer mode on.
  Apps in the backup that this bench doesn't have are removed from the copy so it still loads.
* Encrypted backups: give the source site's encryption key.

## Updating apps and switching branches

The **Apps** tab shows each app's branch, last commit, uncommitted changes, local commits
and how many new commits are waiting upstream.

- **Update / Update all** fetches and fast-forwards. It never merges or rebases, so a
  developer's work is never overwritten:
  - an app with **uncommitted changes** is skipped, or — if you choose *stash my changes* —
    stashed, updated and the changes put back (if they conflict, they stay safe in
    `git stash list`);
  - an app with **local commits** that aren't on the remote is skipped.

  Afterwards BenchDesk installs requirements, migrates only the sites that use a changed
  app, builds its assets and restarts the bench. Nothing updates on its own.
- **Branch…** switches one app to another branch (e.g. `version-15` → `develop`, or a
  feature branch), then does the same requirements/migrate/build/restart.
- **Uninstall…** removes an app from one site (backup first, on by default).
- **Remove** takes an app off the bench once no site uses it; the folder is moved to
  `archived/apps/`, so the code is kept.
- Private apps use the connected GitHub account. Without one, a token can be given for a
  single job; either way it is never saved in the app's git config.

## Huge backups (tens of GB)

In most production databases, half or more of the size is history and logs —
`tabVersion` alone is often the biggest table. A **slim copy** leaves those tables empty
(their structure is kept, so nothing breaks) and is much faster to download and restore.

**In BenchDesk:** *Restore from a backup file* has **Slim copy** on by default; pick the tables
under "choose". Restoring your own backups: tick it in the Restore dialog.

**Better for very big sites: make the small file on the server, before downloading.**

*Option A — have Frappe leave the tables out of the backup (fastest, nothing to install):*

```bash
bench --site yoursite backup --exclude "Version,Deleted Document,Error Log,Notification Log,Data Import Log,Email Queue,Access Log,Activity Log,Route History,Scheduled Job Log"
```

Restore it with BenchDesk with **Migrate** ticked (the default): migrate creates the left-out
tables again, empty. (BenchDesk's CI checks this on v15 and v16.)

*Option B — slim an existing full backup with `sqlcut.py`* (one file, Python 3.8+, no packages;
streams the backup, needs very little memory):

```bash
curl -fsSLO https://raw.githubusercontent.com/dharm72/benchdesk/main/agent/benchdesk/sqlcut.py
python3 sqlcut.py --analyze  20261204_020000-yoursite-database.sql.gz      # sizes per table
python3 sqlcut.py 20261204_020000-yoursite-database.sql.gz slim-database.sql.gz
python3 sqlcut.py --list                                                    # what is dropped
```

Add `--skip Comment --skip Communication` to drop more, `--keep Version` to keep a table.

**Your own apps' log tables.** Every company's apps have their own big history tables (sync
logs, API request logs, rate history…). Find the biggest tables of your site with:

```sql
SELECT table_name, ROUND((data_length + index_length) / 1024 / 1024) AS size_mb, table_rows
FROM information_schema.tables WHERE table_schema = DATABASE()
ORDER BY size_mb DESC LIMIT 30;
```

Then add the ones that are only history or logs — under *choose → Your apps' tables* in
BenchDesk (remembered in your browser), or with `--skip "Sync Log"` for `sqlcut.py`. Keep
master data (rates, factors, settings, price lists) and anything other documents link to.
Tables Frappe needs to run (User, DocType, Custom Field, DefaultValue, Company, Account…)
are always refused.
Then download `slim-database.sql.gz` and restore it in BenchDesk (leave Slim copy off — it's
already slim).

BenchDesk also runs its MariaDB with development settings (bigger buffer pool, relaxed log
flushing), which makes large restores several times faster.

## Faster setup

**Ready-made benches.** For each Frappe version there are images with Python, Node, the bench
CLI, `bench init` and the build already done: Frappe alone, and Frappe + ERPNext
(`ghcr.io/dharm72/benchdesk-bench:v15`, `:v15-erpnext`, `:v16`, `:v16-erpnext`, for Intel/AMD and
ARM). When the apps you pick include everything in one of them (with the catalog's repo and
branch), the new bench starts as a copy of it, and the other apps are fetched as usual. They're
rebuilt every week, so the code is recent; **Update** in the Apps tab brings it up to the minute.
No internet, or no image for your CPU? The bench is set up from scratch instead, automatically.
To always set up from scratch, run the agent with `-e BENCHDESK_PREBUILT=0`.

New benches also share one Docker volume, `benchdesk-cache`, for pip / uv / yarn / npm downloads and
the installed Python and Node versions. The first bench of a version downloads them; the next ones
reuse them. Its size shows on the dashboard as "Shared cache". (Benches created before this
version keep their own copies.)

## Safety

* The agent controls Docker, so it only listens on `127.0.0.1:8800` and refuses requests
  addressed to any other host name (DNS rebinding) or sent from another website (CSRF).
* Bench web/socketio ports are published on `127.0.0.1` only. To share sites on your LAN,
  run the agent with `-e BENCHDESK_BIND=0.0.0.0`.
* GitHub tokens are hidden in logs, removed from saved jobs once they finish, and never written into
  a bench's git config. A connected account's token is kept only in BenchDesk's own database
  (owner-only file in the `benchdesk-data` volume) and is never sent back to the page.

## Checks before creating

The wizard checks Docker, memory (6 GB+ recommended), free disk (about 8 GB per bench), bench and
site names (site names are unique across benches because browsers keep logins per host name),
and that your own app repos and branches exist. Long steps can be **cancelled** and **retried**;
a step that prints nothing for 10 minutes shows a warning.

## Develop

```bash
# agent (fake Docker, no containers needed)
cd agent
pip install -r requirements.txt pytest httpx
BENCHDESK_DEMO=1 BENCHDESK_DATA=./demo-data python -m benchdesk.main     # http://localhost:8800

# UI with hot reload (proxies /api to :8800)
cd ui && npm install && npm run dev                                       # http://localhost:5173

# build and run your own image from a clone
./install.sh --build          # macOS / Linux
.\install.ps1 -Build          # Windows

# tests
cd agent && python -m pytest -q

# end-to-end against a running agent (real Docker; CI runs this for v15 and v16)
python scripts/e2e.py --version version-15 --apps erpnext

# a ready-made bench image (CI builds and publishes them: .github/workflows/bench-images.yml)
(cd agent && python -m benchdesk.prebuild v16-erpnext) > docker/bench.sh
docker build -f docker/bench.Dockerfile -t benchdesk-bench:v16-erpnext .
```

Against real Docker, drop `BENCHDESK_DEMO=1` (the agent then needs access to the Docker socket).

| Path | What |
|---|---|
| `agent/benchdesk/main.py` | HTTP + WebSocket API, serves the UI |
| `agent/benchdesk/plans.py` | What each action does, as ordered steps (bash run in the bench container) |
| `agent/benchdesk/jobs.py` | Runs steps, streams logs, masks secrets, Retry, port-clash handling |
| `agent/benchdesk/docker_backend.py` | Everything that talks to Docker |
| `agent/benchdesk/catalog.json` | Frappe versions, known apps and ready-made stacks |
| `agent/benchdesk/doctype_index.json` | Which catalog app has which DocType ("Add erpnext and retry"); rebuild with `python scripts/doctype_index.py` after changing the catalog |
| `agent/benchdesk/prebuild.py`, `docker/bench.Dockerfile` | Build a ready-made bench image from the same steps |
| `ui/src` | React UI (dashboard, create wizard, bench page, job log) |
| `install.sh`, `install.ps1` | One-command installers |

## Tips

* **Windows:** give WSL 2 at least 6 GB of memory for ERPNext (`%UserProfile%\.wslconfig`,
  `[wsl2]` then `memory=6GB`). Code lives in Docker volumes, not on `C:\`, so file access stays fast.
* **VS Code:** install the *Dev Containers* extension; "Open in VS Code" attaches to the bench
  container at `/workspace/frappe-bench`.
* **Shell:** `docker exec -it benchdesk-<bench> bash`, then `source /workspace/.benchdesk-env`.

## Roadmap

1. More ready-made stacks (ERPNext + HRMS, + India Compliance)
2. Masking of customer data when restoring production backups
3. Site snapshots with one-click rollback; v15 → v16 upgrade rehearsal
4. `bench.lock` team templates; a preview site per Git branch
5. Interactive terminal in the browser; a `benchdesk` command-line tool
6. Remote mode: the same UI managing benches on a server

## Contributing

Issues and pull requests are welcome. Every pull request runs the unit tests and creates real
v15 and v16 benches in GitHub Actions (`.github/workflows/ci.yml`); every push to `main`
publishes the image (`.github/workflows/release.yml`). Ready-made bench images are rebuilt every
Sunday (`.github/workflows/bench-images.yml`).

## License

[MIT](LICENSE) © 2026 Dharm Vaghasiya
