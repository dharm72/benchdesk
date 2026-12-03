"""Input rules and pre-start checks. The UI shows the same messages inline, but the
agent is the authority: every rule here is enforced again on the server."""

from __future__ import annotations

import os
import re
import shutil
import subprocess

from . import plans

GB = 1024 ** 3

BENCH_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
SITE_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


class ValidationError(ValueError):
    pass


# --------------------------------------------------------------------------- names

def bench_name_problem(name: str, existing: list[str]) -> str | None:
    if not BENCH_NAME_RE.match(name or ""):
        return "Use 2–31 characters: lowercase letters, digits and '-', starting with a letter."
    if name.endswith("-"):
        return "The name can't end with '-'."
    if "--" in name:
        return "Use a single '-' between words."
    # These would collide with BenchDesk's own containers: benchdesk-agent,
    # benchdesk-mariadb-*, and benchdesk-<bench>-redis of another bench.
    if name in ("agent", "net") or name.startswith("mariadb") or name.endswith("-redis"):
        return f"'{name}' is reserved by BenchDesk; pick another name."
    if name in existing:
        return f"A bench named '{name}' already exists."
    return None


def normalise_site(name: str) -> str:
    name = (name or "").strip().lower().rstrip(".")
    if not name.endswith(".localhost"):
        name += ".localhost"
    return name


def site_name_problem(site: str, used: dict[str, str]) -> str | None:
    """`site` already normalised; `used` maps every existing site to its bench."""
    if len(site) > 63:
        return "Site name is too long (max 63 characters including .localhost)."
    labels = site.split(".")
    if any(not SITE_LABEL_RE.match(label) for label in labels):
        return ("Site names use lowercase letters, digits and '-' (not at the start or end), "
                "separated by dots.")
    if site == "localhost":
        return "Give the site a name, e.g. 'mysite'."
    if site in used:
        # Browsers keep logins per host name, not per port, so two benches with the
        # same site name would share (and overwrite) each other's login cookies.
        return f"'{site}' is already used by bench '{used[site]}'. Site names must be unique."
    return None


def admin_password_problem(password: str) -> str | None:
    if not password:
        return "Admin password can't be empty."
    if len(password) > 128:
        return "Admin password is too long."
    return None


# --------------------------------------------------------------------------- git

def check_repo(repo: str, branch: str | None, token: str | None = None, timeout: int = 25) -> dict:
    """Ask the remote whether the repo is reachable and the branch exists."""
    git = shutil.which("git")
    if not git:
        return {"ok": True, "skipped": True, "message": "git not available in the agent; not checked"}
    url = plans.authed_repo(repo, token) if token else repo
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true")
    try:
        patterns = ["HEAD"] + ([f"refs/heads/{branch}"] if branch else [])
        r = subprocess.run([git, "ls-remote", "--symref", url, *patterns],
                           capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "Timed out reaching the repository. Check your internet connection."}
    out = (r.stdout or "") + (r.stderr or "")
    if token:
        out = out.replace(token, "******")
    if r.returncode != 0:
        low = out.lower()
        if "not found" in low or "authentication" in low or "could not read username" in low:
            hint = ("Repository not found or private. Tick 'private' and give a GitHub token"
                    if not token else "Repository not found, or the token can't read it.")
            return {"ok": False, "message": hint}
        return {"ok": False, "message": out.strip().splitlines()[-1][:200] if out.strip() else "git ls-remote failed"}
    lines = r.stdout.splitlines()
    heads = [line.split("\t", 1)[1][len("refs/heads/"):] for line in lines
             if "\t" in line and line.split("\t", 1)[1].startswith("refs/heads/")]
    default = next((line[len("ref: refs/heads/"):].split("\t")[0] for line in lines
                    if line.startswith("ref: refs/heads/")), None)
    if branch and branch not in heads:
        return {"ok": False, "message": f"Branch '{branch}' not found in the repository."}
    return {"ok": True, "message": f"Found branch '{branch or default or 'default'}'.",
            "default_branch": default}


# --------------------------------------------------------------------------- preflight

def preflight(info: dict, disk_free: int | None, running_benches: int, version: dict | None) -> list[dict]:
    """`info` comes from the backend's system_info(). Each check is
    {id, label, status: ok|warn|fail|info, message}."""
    checks: list[dict] = []

    def add(id_, label, status, message):
        checks.append({"id": id_, "label": label, "status": status, "message": message})

    if not info.get("ok"):
        add("docker", "Docker", "fail", "Docker isn't reachable. Start Docker Desktop and try again.")
        return checks
    add("docker", "Docker", "ok", f"Docker {info.get('version', '')} is running.")

    mem = info.get("mem_total") or 0
    if mem and mem < 3 * GB:
        add("memory", "Memory for Docker", "fail",
            f"Docker has {mem / GB:.1f} GB. A bench needs at least 3 GB; give Docker 6 GB or more.")
    elif mem and mem < 6 * GB:
        add("memory", "Memory for Docker", "warn",
            f"Docker has {mem / GB:.1f} GB. ERPNext works best with 6 GB or more.")
    elif mem:
        add("memory", "Memory for Docker", "ok", f"{mem / GB:.1f} GB available to Docker.")

    if running_benches >= 2:
        add("running", "Running benches", "warn",
            f"{running_benches} benches are running. Each uses 1.5–2.5 GB; stop the ones you don't need.")

    if disk_free is not None:
        if disk_free < 6 * GB:
            add("disk", "Free disk space", "fail",
                f"Only {disk_free / GB:.1f} GB free for Docker. A new bench needs about 8 GB.")
        elif disk_free < 12 * GB:
            add("disk", "Free disk space", "warn",
                f"{disk_free / GB:.1f} GB free. A bench needs about 8 GB, more with ERPNext and data.")
        else:
            add("disk", "Free disk space", "ok", f"{disk_free / GB:.0f} GB free.")

    cpus = info.get("cpus") or 0
    if cpus and cpus < 2:
        add("cpu", "CPU", "warn", "Docker has 1 CPU; setup and builds will be slow.")

    images = info.get("images", {})
    wanted = ["frappe/bench"] + ([f"mariadb:{version['mariadb']}"] if version else [])
    missing = [i for i in wanted if not images.get(i)]
    if missing:
        add("images", "Downloads", "info",
            "First time for this version: about 2 GB of images and tools will be downloaded "
            "(15–25 minutes in total).")
    else:
        add("images", "Downloads", "ok", "Docker images already downloaded; setup will be faster.")

    if info.get("arch") in ("aarch64", "arm64"):
        add("arch", "ARM computer", "info",
            "Apple Silicon / ARM: supported by Docker, but less tested with Frappe than Intel/AMD.")
    return checks


def blocking(checks: list[dict]) -> list[str]:
    return [c["message"] for c in checks if c["status"] == "fail"]
