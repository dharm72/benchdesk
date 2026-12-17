"""Read a Git repository before adding it as an app, and talk to the GitHub API.

`inspect()` turns a pasted link into everything the Add-app form needs:
the canonical repo URL, whether it is public or private, its branches, the
branch that fits the bench's Frappe version, the app's real (Python) name and
title, the apps it needs, and whether the chosen branch works with that Frappe
version.

Nothing here writes to the repository; the GitHub account functions only read
the account, except `create_repo`, which the New-app job calls when asked to.
"""

from __future__ import annotations

import json
import keyword
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from . import plans

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
UA = "BenchDesk"
TIMEOUT = 12

APP_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
GITHUB_RE = re.compile(r"^(?:https?://)?(?:www\.)?github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?(?:/(.*))?$", re.I)
SSH_GITHUB_RE = re.compile(r"^git@github\.com:([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.I)
OTHER_RE = re.compile(r"^https://(?!(?:www\.)?github\.com/)[\w.-]+(?::\d+)?/[\w.@~-]+(?:/[\w.@~-]+)+/?$")


class RepoError(ValueError):
    pass


# --------------------------------------------------------------------------- URLs

def normalise(url: str) -> dict:
    """Accept what people paste (github.com/o/r, a /tree/<branch> link, an SSH
    address, .git or a trailing slash) and return
    {repo, github: bool, owner, name, ref_hint}. `repo` is what bench get-app clones."""
    text = (url or "").strip()
    if not text:
        raise RepoError("Paste the app's GitHub link.")
    m = SSH_GITHUB_RE.match(text) or GITHUB_RE.match(text)
    if m:
        owner, name = m.group(1), m.group(2)
        rest = m.group(3) if m.re is GITHUB_RE else None
        ref_hint = None
        if rest:
            parts = rest.strip("/").split("/")
            if len(parts) >= 2 and parts[0] in ("tree", "blob", "commits"):
                ref_hint = "/".join(parts[1:])
        if name.lower().endswith(".git"):
            name = name[:-4]
        return {"repo": f"https://github.com/{owner}/{name}", "github": True, "owner": owner,
                "name": name, "ref_hint": ref_hint}
    if OTHER_RE.match(text):
        repo = text.rstrip("/")
        name = repo.rsplit("/", 1)[-1]
        if name.endswith(".git"):
            name = name[:-4]
        return {"repo": repo, "github": False, "owner": None, "name": name, "ref_hint": None}
    raise RepoError("That doesn't look like a Git link. Use one like https://github.com/your-company/your-app")


def python_name(text: str) -> str:
    """Repo or package name -> the Python name Frappe uses (india-compliance -> india_compliance)."""
    name = re.sub(r"[^a-z0-9_]", "_", (text or "").strip().lower().replace("-", "_"))
    name = re.sub(r"_+", "_", name).strip("_")
    if name and name[0].isdigit():
        name = "app_" + name
    return name


def app_name_problem(name: str) -> str | None:
    if not APP_NAME_RE.match(name or ""):
        return "Use lowercase letters, digits and underscores, starting with a letter (e.g. my_app)."
    if len(name) > 60:
        return "The app name is too long."
    if keyword.iskeyword(name) or name in ("frappe", "test", "tests", "apps", "sites", "env"):
        return f"'{name}' can't be used as an app name."
    return None


# --------------------------------------------------------------------------- git

def ls_remote(repo: str, token: str | None = None, timeout: int = 25) -> dict:
    """{ok, branches, default, auth: bool (failed for lack of access), message}."""
    git = shutil.which("git")
    if not git:
        return {"ok": False, "skipped": True, "branches": [], "default": None, "auth": False,
                "message": "git isn't available in BenchDesk, so the repository can't be read"}
    url = plans.authed_repo(repo, token) if token else repo
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true", GCM_INTERACTIVE="never")
    try:
        # --heads lists every branch (a refs/heads/* pattern would miss feature/x);
        # HEAD (the default branch) is asked for separately.
        r = subprocess.run([git, "ls-remote", "--heads", url],
                           capture_output=True, text=True, timeout=timeout, env=env)
        if r.returncode == 0:
            h = subprocess.run([git, "ls-remote", "--symref", url, "HEAD"],
                               capture_output=True, text=True, timeout=timeout, env=env)
            if h.returncode == 0:
                r.stdout = h.stdout + r.stdout
    except subprocess.TimeoutExpired:
        return {"ok": False, "branches": [], "default": None, "auth": False,
                "message": "Timed out reaching the repository. Check your internet connection."}
    out = (r.stdout or "") + (r.stderr or "")
    if token:
        out = out.replace(token, "******")
    if r.returncode != 0:
        low = out.lower()
        auth = any(s in low for s in ("not found", "authentication", "could not read username",
                                      "403", "401", "access denied", "permission"))
        last = out.strip().splitlines()[-1][:200] if out.strip() else "git ls-remote failed"
        return {"ok": False, "branches": [], "default": None, "auth": auth, "message": last}
    branches, default = [], None
    for line in r.stdout.splitlines():
        if line.startswith("ref: refs/heads/"):
            default = line[len("ref: refs/heads/"):].split("\t")[0]
        elif "\trefs/heads/" in line:
            branches.append(line.split("\trefs/heads/", 1)[1])
    return {"ok": True, "branches": sorted(set(branches)), "default": default, "auth": False, "message": ""}


# --------------------------------------------------------------------------- HTTP

def _request(method: str, url: str, token: str | None = None, body: dict | None = None,
             accept: str = "application/vnd.github+json") -> tuple[int, bytes, dict]:
    """(status, body, headers). Network errors come back as status 0."""
    headers = {"User-Agent": UA, "Accept": accept}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            return res.status, res.read(), dict(res.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read() if e.fp else b"", dict(e.headers or {})
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, b"", {}


def _json(body: bytes) -> dict:
    try:
        data = json.loads(body or b"{}")
        return data if isinstance(data, (dict, list)) else {}
    except ValueError:
        return {}


def fetch_file(owner: str, name: str, ref: str, path: str, token: str | None) -> str | None:
    """A file's text from a GitHub repo, or None when it isn't there."""
    q = urllib.parse.quote
    if token:  # private (or rate-limited) repos: the API with the token
        url = f"{API}/repos/{q(owner)}/{q(name)}/contents/{q(path)}?ref={q(ref, safe='')}"
        status, body, _ = _request("GET", url, token, accept="application/vnd.github.raw")
    else:
        url = f"{RAW}/{q(owner)}/{q(name)}/refs/heads/{q(ref)}/{q(path)}"
        status, body, _ = _request("GET", url, None, accept="*/*")
    if status != 200:
        return None
    return body.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- app files

def parse_pyproject(text: str | None) -> dict:
    """{name, frappe} from pyproject.toml: [project] name and
    [tool.bench.frappe-dependencies] frappe."""
    out: dict = {"name": None, "frappe": None}
    if not text:
        return out
    try:
        import tomllib
        data = tomllib.loads(text)
        out["name"] = (data.get("project") or {}).get("name")
        deps = ((data.get("tool") or {}).get("bench") or {}).get("frappe-dependencies") or {}
        out["frappe"] = deps.get("frappe")
        return out
    except Exception:  # noqa: BLE001 - fall back to a plain scan
        pass
    m = re.search(r'^\s*name\s*=\s*["\']([^"\']+)["\']', text, re.M)
    out["name"] = m.group(1) if m else None
    m = re.search(r'frappe-dependencies\]\s*(?:[^\[]*?)^\s*frappe\s*=\s*["\']([^"\']+)["\']', text, re.M | re.S)
    out["frappe"] = m.group(1) if m else None
    return out


def parse_setup_py(text: str | None) -> str | None:
    if not text:
        return None
    m = re.search(r'\bname\s*=\s*["\']([\w.-]+)["\']', text)
    return m.group(1) if m else None


def parse_hooks(text: str | None) -> dict:
    """{title, requires} from hooks.py (app_title and required_apps)."""
    out: dict = {"title": None, "requires": []}
    if not text:
        return out
    m = re.search(r'^app_title\s*=\s*["\'](.+?)["\']\s*$', text, re.M)
    if m:
        out["title"] = m.group(1).strip()
    m = re.search(r"^required_apps\s*=\s*\[(.*?)\]", text, re.M | re.S)
    if m:
        for item in re.findall(r'["\']([^"\']+)["\']', m.group(1)):
            # entries can be repo paths like "frappe/erpnext"
            dep = python_name(item.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git"))
            if dep and dep != "frappe" and dep not in out["requires"]:
                out["requires"].append(dep)
    return out


# --------------------------------------------------------------------------- versions

def frappe_major(frappe_version: str) -> int | None:
    m = re.search(r"(\d+)", frappe_version or "")
    return int(m.group(1)) if m else None


BRANCH_MAJOR_RE = re.compile(r"(?:^|[/_-])(?:version-|v)(\d{2})(?=$|[._/-])", re.I)


def branch_major(branch: str) -> int | None:
    m = BRANCH_MAJOR_RE.search(branch or "")
    return int(m.group(1)) if m else None


def _ver(text: str) -> tuple[int, ...] | None:
    m = re.match(r"\s*(\d+(?:\.\d+)*)", text or "")
    if not m:
        return None
    parts = [int(x) for x in m.group(1).split(".")][:3]
    return tuple(parts + [0] * (3 - len(parts)))


def _allows(spec: str, v: tuple[int, int, int]) -> bool:
    for raw in spec.replace(" ", "").split(","):
        if not raw:
            continue
        m = re.match(r"^(~=|==|!=|>=|<=|>|<|\^|~)?(.+)$", raw)
        op, rest = (m.group(1) or "=="), m.group(2)
        if rest.endswith(".*"):  # ==16.*
            prefix = [int(x) for x in rest[:-2].split(".") if x.isdigit()]
            hit = list(v[:len(prefix)]) == prefix
            if (op in ("==", "") and not hit) or (op == "!=" and hit):
                return False
            continue
        w = _ver(rest)
        if w is None:
            continue
        nums = rest.split("-")[0].split("+")[0].split(".")
        if op == "~=":
            keep = max(1, len(nums) - 1)
            upper = list(w[:keep])
            upper[-1] += 1
            upper = tuple(upper + [0] * (3 - len(upper)))
            if not (w <= v < upper):
                return False
        elif op == "^":
            upper = (w[0] + 1, 0, 0) if w[0] > 0 else (0, w[1] + 1, 0)
            if not (w <= v < upper):
                return False
        elif op == "~":
            upper = (w[0], w[1] + 1, 0)
            if not (w <= v < upper):
                return False
        elif op == ">=" and not v >= w:
            return False
        elif op == ">" and not v > w:
            return False
        elif op == "<=" and not v <= w:
            return False
        elif op == "<" and not v < w:
            return False
        elif op == "==" and v != w:
            return False
        elif op == "!=" and v == w:
            return False
    return True


def spec_allows_major(spec: str, major: int) -> bool:
    """Does a version spec like '>=16.0.0-dev,<17.0.0' allow some Frappe <major>.x?"""
    candidates = {(major, 0, 0), (major, 0, 1), (major, 99, 99), (major, 999, 999)}
    for raw in spec.split(","):
        w = _ver(re.sub(r"^[~=!<>^]+", "", raw.strip()))
        if w and w[0] == major:
            candidates |= {w, (w[0], w[1], w[2] + 1), (w[0], w[1] + 1, 0)}
    return any(_allows(spec, c) for c in candidates)


def compat(branch: str, frappe_version: str, frappe_spec: str | None) -> dict:
    """{status: ok|fail|unknown, message}."""
    major = frappe_major(frappe_version)
    label = f"Frappe v{major}" if major else frappe_version
    if major is None:
        return {"status": "unknown", "message": "Unknown Frappe version"}
    if frappe_spec:
        if spec_allows_major(frappe_spec, major):
            return {"status": "ok", "message": f"Works with {label} (the app asks for frappe {frappe_spec})."}
        return {"status": "fail", "message": f"This branch needs frappe {frappe_spec}, but the bench runs {label}."}
    bm = branch_major(branch)
    if bm == major:
        return {"status": "ok", "message": f"The branch is made for {label}."}
    if bm is not None:
        return {"status": "fail", "message": f"The branch is made for Frappe v{bm}, but the bench runs {label}."}
    return {"status": "unknown",
            "message": f"Couldn't confirm it works with {label}: the app doesn't say which Frappe version it needs. "
                       "It will be added; check it starts."}


def suggest_branch(branches: list[str], frappe_version: str, default: str | None, hint: str | None = None) -> str | None:
    if hint:
        # /tree/<branch>/<path...>: the longest branch name that starts the hint
        for b in sorted(branches, key=len, reverse=True):
            if hint == b or hint.startswith(b + "/"):
                return b
    major = frappe_major(frappe_version)
    if major is not None:
        exact = [f"version-{major}", f"v{major}", f"version-{major}-hotfix"]
        for e in exact:
            if e in branches:
                return e
        same = sorted((b for b in branches if branch_major(b) == major and "beta" not in b.lower()), key=len)
        if same:
            return same[0]
    if default and default in branches:
        return default
    for b in ("main", "master", "develop"):
        if b in branches:
            return b
    return branches[0] if branches else None


def branch_options(branches: list[str], frappe_version: str) -> list[dict]:
    """Branches for the dropdown, the ones made for this Frappe version first."""
    major = frappe_major(frappe_version)
    usual = {f"version-{major}": 0, f"version-{major}-hotfix": 1, "develop": 0, "main": 1, "master": 2}

    def rank(b: str) -> tuple:
        bm = branch_major(b)
        group = 0 if bm == major else 1 if bm is None else 2
        # release branches first, then plain names, then bot/feature branches (a/b/c)
        return (group, -(bm or 0), usual.get(b, 9), b.count("/"), len(b), b)

    return [{"name": b, "major": branch_major(b), "matches": branch_major(b) == major}
            for b in sorted(branches, key=rank)][:500]


# --------------------------------------------------------------------------- inspect

def read_app(owner: str, name: str, ref: str, token: str | None) -> dict:
    """App name, title, needed apps and the frappe version spec of one branch."""
    py = parse_pyproject(fetch_file(owner, name, ref, "pyproject.toml", token))
    pkg = py["name"] or parse_setup_py(fetch_file(owner, name, ref, "setup.py", token))
    candidates = [c for c in dict.fromkeys([python_name(pkg or ""), python_name(name)]) if c]
    hooks_text, app = None, None
    for c in candidates:
        hooks_text = fetch_file(owner, name, ref, f"{c}/hooks.py", token)
        if hooks_text is not None:
            app = c
            break
    hooks = parse_hooks(hooks_text)
    return {"app_name": app or (candidates[0] if candidates else None), "frappe_app": app is not None,
            "title": hooks["title"], "requires": hooks["requires"], "frappe_spec": py["frappe"]}


def inspect(repo: str, frappe_version: str, branch: str | None = None, token: str | None = None) -> dict:
    """Everything the Add-app form shows after a link is pasted. Raises RepoError for a bad link."""
    n = normalise(repo)
    out = {"ok": False, "repo": n["repo"], "github": n["github"], "private": False, "needs_token": False,
           "branches": [], "default_branch": None, "branch": None, "app_name": python_name(n["name"]),
           "title": None, "requires": [], "frappe_app": None, "frappe_spec": None,
           "compat": None, "message": ""}

    res = ls_remote(n["repo"])
    if res.get("skipped"):
        out.update(message=res["message"], branch=branch, ok=bool(branch))
        return out
    if not res["ok"] and res["auth"]:
        out["private"] = True
        if not token:
            out.update(needs_token=True,
                       message="This repository is private (or the link is wrong). Connect your GitHub account "
                               "or give a token that can read it.")
            return out
        res = ls_remote(n["repo"], token)
        if not res["ok"]:
            out.update(needs_token=True,
                       message="Repository not found, or your GitHub account can't read it. Check the link and "
                               "that the token has access to this repository.")
            return out
    elif not res["ok"]:
        out["message"] = res["message"]
        return out
    if not res["branches"]:
        out["message"] = "The repository has no branches yet."
        return out

    out["branches"] = branch_options(res["branches"], frappe_version)
    out["default_branch"] = res["default"]
    chosen = branch if branch else suggest_branch(res["branches"], frappe_version, res["default"], n["ref_hint"])
    if chosen not in res["branches"]:
        out["message"] = f"Branch '{chosen}' isn't in the repository."
        return out
    out["branch"] = chosen

    use_token = token if out["private"] else None
    if n["github"]:
        info = read_app(n["owner"], n["name"], chosen, use_token)
        if info["app_name"]:
            out["app_name"] = info["app_name"]
        out.update(title=info["title"], requires=info["requires"], frappe_app=info["frappe_app"],
                   frappe_spec=info["frappe_spec"])
    out["compat"] = compat(chosen, frappe_version, out["frappe_spec"])
    out["ok"] = True
    if out["frappe_app"] is False:
        out["message"] = (f"No {out['app_name']}/hooks.py on this branch: it may not be a Frappe app, "
                          "or its folder has another name.")
    return out


def compat_problem(repo: str, branch: str | None, frappe_version: str, private: bool, token: str | None) -> str | None:
    """Server-side guard before cloning: a message when the branch is clearly made for
    another Frappe version; None when it fits or can't be told (network, other hosts)."""
    try:
        n = normalise(repo)
    except RepoError as e:
        return str(e)
    if not n["github"] or not branch:
        return None
    use_token = token if private else None
    py = parse_pyproject(fetch_file(n["owner"], n["name"], branch, "pyproject.toml", use_token))
    result = compat(branch, frappe_version, py["frappe"])
    return result["message"] if result["status"] == "fail" else None


# --------------------------------------------------------------------------- account

def github_account(token: str) -> dict:
    """Check a token with GitHub; {login, name, email, owners, scopes}. Raises RepoError."""
    status, body, headers = _request("GET", f"{API}/user", token)
    if status == 0:
        raise RepoError("Couldn't reach GitHub. Check your internet connection.")
    if status in (401, 403):
        raise RepoError("GitHub didn't accept this token. Check it was copied whole and hasn't expired.")
    if status != 200:
        raise RepoError(f"GitHub answered {status}: {_json(body).get('message', '')}".strip())
    user = _json(body)
    owners = [user.get("login")]
    st, ob, _ = _request("GET", f"{API}/user/orgs?per_page=100", token)
    if st == 200 and isinstance(_json(ob), list):
        owners += [o.get("login") for o in _json(ob) if o.get("login")]
    email = user.get("email")
    if not email:
        st, eb, _ = _request("GET", f"{API}/user/emails", token)
        emails = _json(eb) if st == 200 else []
        if isinstance(emails, list):
            primary = next((e for e in emails if e.get("primary")), None)
            email = primary.get("email") if primary else None
    if not email and user.get("id"):
        email = f"{user['id']}+{user['login']}@users.noreply.github.com"
    scopes = [s.strip() for s in (headers.get("X-OAuth-Scopes") or headers.get("x-oauth-scopes") or "").split(",")
              if s.strip()]
    return {"login": user.get("login"), "name": user.get("name") or user.get("login"), "email": email,
            "avatar_url": user.get("avatar_url"), "owners": [o for o in dict.fromkeys(owners) if o],
            "scopes": scopes}


def create_repo(token: str, owner: str, login: str, name: str, private: bool, description: str = "") -> dict:
    """Create an empty repo; an existing one the token can read is fine (a retry).
    {created: bool, url, message}. Raises RepoError."""
    q = urllib.parse.quote
    body = {"name": name, "private": private, "description": description[:300], "auto_init": False}
    path = "/user/repos" if owner.lower() == (login or "").lower() else f"/orgs/{q(owner)}/repos"
    status, resp, _ = _request("POST", API + path, token, body)
    url = f"https://github.com/{owner}/{name}"
    if status == 201:
        return {"created": True, "url": url, "message": f"Created {'private' if private else 'public'} repository {url}"}
    data = _json(resp)
    text = json.dumps(data.get("errors") or "") + str(data.get("message") or "")
    if status == 422 and "already exists" in text:
        st, _, _ = _request("GET", f"{API}/repos/{q(owner)}/{q(name)}", token)
        if st == 200:
            return {"created": False, "url": url, "message": f"{url} already exists; using it"}
    if status == 0:
        raise RepoError("Couldn't reach GitHub. Check your internet connection, then Retry.")
    if status in (401, 403, 404):
        raise RepoError(f"GitHub refused to create {owner}/{name} ({status}: {data.get('message', '')}). "
                        "The token needs permission to create repositories "
                        "(fine-grained: Administration read and write; classic: repo).")
    raise RepoError(f"GitHub couldn't create {owner}/{name} ({status}: {data.get('message', '')})")
