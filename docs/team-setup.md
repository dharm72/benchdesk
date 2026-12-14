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

Add them in the **New bench** wizard (or later in the bench's **Apps** tab) with their Git
URL and branch.

If the repo is **private on GitHub**, each developer needs their own GitHub token that can
read it:

1. On GitHub: **Settings → Developer settings → Personal access tokens → Fine-grained
   tokens → Generate new token**.
2. Give it **read access to the contents** of your app repositories.
3. Paste it into BenchDesk when adding the app. It is used for that download only, hidden
   in logs, and not saved in the app's Git settings.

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
