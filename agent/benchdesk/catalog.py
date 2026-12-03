"""App catalog: Frappe versions, known apps and their compatible branches."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

CATALOG_PATH = Path(__file__).with_name("catalog.json")

APP_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
REPO_RE = re.compile(r"^(https://|git@)[\w.@:/~-]+?(\.git)?$")
BRANCH_RE = re.compile(r"^[\w./-]+$")


class CatalogError(ValueError):
    pass


@lru_cache
def load_catalog() -> dict:
    with CATALOG_PATH.open() as f:
        return json.load(f)


def versions() -> dict:
    return load_catalog()["versions"]


def version_info(frappe_version: str) -> dict:
    v = versions().get(frappe_version)
    if not v:
        raise CatalogError(f"Unsupported Frappe version: {frappe_version}")
    return v


def catalog_app(name: str) -> dict | None:
    for app in load_catalog()["apps"]:
        if app["name"] == name:
            return app
    return None


def resolve_app(spec: dict | str, frappe_version: str) -> dict:
    """Turn a catalog name or a custom spec into {name, repo, branch, requires}.

    Custom spec: {"name": "my_app", "repo": "https://github.com/me/my_app", "branch": "main"}
    """
    version_info(frappe_version)
    if isinstance(spec, str):
        spec = {"name": spec}

    name = spec.get("name", "").strip()
    if not APP_NAME_RE.match(name):
        raise CatalogError(f"Invalid app name: {name!r} (use lowercase letters, digits, underscore)")
    if name == "frappe":
        raise CatalogError("frappe is installed automatically")

    known = catalog_app(name)
    repo = (spec.get("repo") or "").strip()
    branch = (spec.get("branch") or "").strip()

    if known and not repo:
        repo = known["repo"]
        branch = branch or known["branches"].get(frappe_version, "")
        requires = list(known.get("requires", []))
    else:
        if not repo:
            raise CatalogError(f"Unknown app {name!r}: give a git repo URL")
        requires = list(spec.get("requires", []))

    if not REPO_RE.match(repo):
        raise CatalogError(f"Invalid repo URL for {name}: {repo!r}")
    if branch and not BRANCH_RE.match(branch):
        raise CatalogError(f"Invalid branch for {name}: {branch!r}")

    return {"name": name, "repo": repo, "branch": branch, "requires": requires,
            "private": bool(spec.get("private"))}


def order_apps(apps: list[dict]) -> list[dict]:
    """Order apps so dependencies come first; fail on missing dependencies or cycles."""
    by_name = {a["name"]: a for a in apps}
    for a in apps:
        for dep in a["requires"]:
            if dep not in by_name:
                raise CatalogError(f"{a['name']} needs {dep}; add {dep} too")

    ordered: list[dict] = []
    state: dict[str, str] = {}

    def visit(name: str) -> None:
        if state.get(name) == "done":
            return
        if state.get(name) == "visiting":
            raise CatalogError(f"Dependency cycle at {name}")
        state[name] = "visiting"
        for dep in by_name[name]["requires"]:
            visit(dep)
        state[name] = "done"
        ordered.append(by_name[name])

    for a in apps:
        visit(a["name"])
    return ordered
