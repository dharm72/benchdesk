# Setting up BenchDesk for your team

Each developer runs BenchDesk on their own laptop, with their own benches and sites.
There is nothing to set up centrally: BenchDesk and its images are public, so sending
this page is all it takes.

## Message to send your developers

> **BenchDesk: Frappe/ERPNext benches on your laptop, set up from your browser**
>
> 1. Install **Docker Desktop** (Windows/macOS) or **Docker Engine** (Linux) and start it.
>    For ERPNext, give Docker 6 GB of memory or more.
> 2. Run the installer:
>    - **Windows (PowerShell):**
>      `irm https://raw.githubusercontent.com/dharm72/benchdesk/main/install.ps1 | iex`
>    - **macOS / Linux:**
>      `curl -fsSL https://raw.githubusercontent.com/dharm72/benchdesk/main/install.sh | bash`
> 3. Your browser opens <http://localhost:8800>. Click **New bench**, then pick the Frappe
>    version, the apps and the site names.
>
> Frappe alone, or Frappe + ERPNext, is ready in a few minutes. Other apps take longer the
> first time. Sites log in as `Administrator` / `admin`.
>
> To update later, run the same install command again. Your benches are kept.
>
> Already have a bench in WSL (Ubuntu)? The Windows installer finds it and offers to copy it
> into BenchDesk, apps and site data included. Your WSL bench isn't changed. Push your app
> changes to GitHub first: code that is only on your computer isn't copied.
>
> Guide and troubleshooting: <https://github.com/dharm72/benchdesk>

## Giving a developer a copy of a site

Benches and sites stay on each developer's computer; nothing is shared automatically.
To pass a site along:

1. In BenchDesk, open the site's **Backups** and click **Back up now**, then download the
   database (and the public / private files if the site needs them).
2. Send the files to the developer.
3. They open their bench and use **Restore from a backup file**, into a new site or over
   an existing one.

The same works for a backup from your production server or Frappe Cloud. The copy is made
safe for development: emails muted, scheduler off, Administrator password set to `admin`.
For very large databases, tick **Slim copy**; see
[Huge backups](../README.md#huge-backups-tens-of-gb) in the README.

## Your company's own apps

Add them in the **New bench** wizard (or later in the bench's **Apps** tab → **From GitHub**):
paste the repository link. BenchDesk fills in the app's name, marks it private or public,
lists its branches with the ones for your Frappe version first, and checks the branch you
pick works with that version.

If the repos are **private**, each developer connects their own GitHub account once:

1. On GitHub: **Settings → Developer settings → Personal access tokens → Fine-grained
   tokens → Generate new token**. For company repos, pick the organisation as
   **Resource owner**.
2. Give it access to your app repositories, with **Contents: Read and write**. To create
   repositories for new apps from BenchDesk, also **Administration: Read and write**.
3. In BenchDesk click **Connect GitHub** (top right) and paste it. Every bench then uses
   it; it is hidden in logs and never saved in the apps' Git settings.

(Organisations that restrict fine-grained tokens may need to approve the token first, under
the organisation's **Settings → Personal access tokens**.)

## Starting a new app

In the bench's **Apps** tab → **Create a new app**: give it a title (the app name is made
from it), publisher, email and license. Tick **Create a GitHub repository** to have
BenchDesk create `github.com/<you or your organisation>/<app name>` (private by default)
and push the first commit. Then **Open in VS Code** and start coding; teammates add the
app to their benches from its GitHub link.

## What these containers are

In Docker Desktop, or VS Code's **Remote Explorer → Dev Containers**, you'll see more
containers than benches. For a bench called `rohan` they are:

| Container | What it is |
|---|---|
| `benchdesk-rohan` | **The bench**: Frappe, your apps, your sites. This is the one "Open in VS Code" attaches to, at `/workspace/frappe-bench`. |
| `benchdesk-rohan-redis` | That bench's own Redis (cache and job queue). Every bench has one. |
| `benchdesk-mariadb-10-6` | The database server shared by all **v15** benches. |
| `benchdesk-mariadb-11-8` | The database server shared by all **v16** benches. |
| `benchdesk-agent` | BenchDesk itself: the page at <http://localhost:8800>. |

So two benches on the same Frappe version make five containers: two benches, two Redis,
one MariaDB, plus the agent.

The bench's image name tells you how it started: `ghcr.io/dharm72/benchdesk-bench:v16-erpnext`
means it was made from the ready-made v16 + ERPNext image; `frappe/bench` means it was set up
from scratch. Both work the same.

In VS Code, a bench can list `frappe-bench /workspace/frappe-bench` more than once under it.
Those are VS Code's recently opened folders, not more benches: opening the folder in two ways
(BenchDesk's link and the Remote Explorer) saves two entries. Remove extras with the **×**
that appears on hover.

Stop and delete benches in BenchDesk, not in Docker Desktop. BenchDesk's **Delete** also
removes the bench's sites from the database, its Redis and its volume; deleting a container
in Docker Desktop leaves those behind and BenchDesk out of step.

## Everyone on the same BenchDesk version (optional)

By default the installer gets the newest BenchDesk, which is what most teams want. If an
update ever breaks something, a developer can go back to a version that worked by naming
it before running the installer:

```powershell
# Windows (PowerShell)
$env:BENCHDESK_IMAGE = "ghcr.io/dharm72/benchdesk:0.5.0"
irm https://raw.githubusercontent.com/dharm72/benchdesk/main/install.ps1 | iex
```

```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/dharm72/benchdesk/main/install.sh | BENCHDESK_IMAGE=ghcr.io/dharm72/benchdesk:0.5.0 bash
```

Released versions are listed under
[Releases / tags](https://github.com/dharm72/benchdesk/tags). The running version is shown
at the bottom of the BenchDesk page.

## When something goes wrong

* **"Docker isn't reachable"**: start Docker Desktop and wait for *Engine running*.
* **A step failed**: open the job, read the red error box, fix the cause (internet, memory,
  a wrong branch) and press **Retry**. It continues from the failed step.
* **Slow or out of memory**: stop benches you aren't using (**Stop all** on the
  dashboard), or give Docker more memory.
* **"Open in VS Code" says the container "no longer exists"**: see below.

### "Open in VS Code": "Cannot attach to the container … it no longer exists"

The bench is fine; VS Code's **Dev Containers** extension is looking for it in the wrong
Docker. This happens on Windows computers that have their own Linux in WSL (Kali, Ubuntu…)
set as the default: the extension runs Docker inside that Linux, which isn't connected to
Docker Desktop and so doesn't have the bench. In the **Output → Dev Containers** log you'll
see it run `wsl -l -v` and then read that Linux's `/etc/os-release`.

**Fix:** tell the extension exactly which Docker to use.

1. In PowerShell, find Docker and check the bench is running:

   ```powershell
   (Get-Command docker).Source
   docker ps --filter name=benchdesk
   ```

   The first line prints where `docker.exe` is, for example
   `C:\Program Files\Docker\Docker\resources\bin\docker.exe`.
2. In VS Code: **Ctrl+Shift+P → Preferences: Open User Settings (JSON)**, and add inside
   the `{ }`, using your path from step 1 with every `\` doubled:

   ```json
   "dev.containers.executeInWSL": false,
   "dev.containers.dockerPath": "C:\\Program Files\\Docker\\Docker\\resources\\bin\\docker.exe",
   ```

3. Close every VS Code window, then click **Open in VS Code** again.

**Or** connect that Linux to Docker Desktop: **Docker Desktop → Settings → Resources → WSL
integration**, turn on your distro (e.g. *kali-linux*), **Apply & restart**. Then the
extension finds the bench from inside it too.

**While you fix it:** in VS Code open **Remote Explorer → Dev Containers**, right-click
`benchdesk-<bench>`, choose **Attach in Current Window**, then open the folder
`/workspace/frappe-bench`.

Still failing? Send the full **Output → Dev Containers** log and the output of
`docker context ls`: a Docker context pointing at another engine has the same effect.

More in the [README's troubleshooting](../README.md#troubleshooting).
