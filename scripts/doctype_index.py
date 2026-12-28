"""Build agent/benchdesk/doctype_index.json: which catalog app owns which DocType.

When an app on a bench uses a DocType that no app on the bench has (a Table field of
"Sales Invoice Item", a Custom Field on "Employee"), BenchDesk looks the DocType up here
to say which standard app to add. Run it again when the catalog gets an app or branch:

    python scripts/doctype_index.py

It shallow-clones every catalog app at its branch for each Frappe version (into a
temporary folder) and reads the name of every DocType JSON.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "agent" / "benchdesk" / "catalog.json"
OUT = ROOT / "agent" / "benchdesk" / "doctype_index.json"


def doctypes(repo_dir: Path, app: str) -> set[str]:
    names = set()
    for dirpath, dirnames, filenames in os.walk(repo_dir / app):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "public")]
        if Path(dirpath).parent.name != "doctype":
            continue
        own = Path(dirpath).name + ".json"
        if own in filenames:
            try:
                data = json.loads((Path(dirpath) / own).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("doctype") == "DocType" and data.get("name"):
                names.add(data["name"].strip())
    return names


def main() -> int:
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    out: dict[str, list[str]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for app in catalog["apps"]:
            names: set[str] = set()
            for version, branch in sorted(app["branches"].items()):
                dest = Path(tmp) / f"{app['name']}-{version}"
                print(f"{app['name']} {branch} ...", file=sys.stderr, flush=True)
                r = subprocess.run(["git", "clone", "-q", "--depth", "1", "--branch", branch, app["repo"], str(dest)],
                                   capture_output=True, text=True)
                if r.returncode != 0:
                    print(f"  skipped: {r.stderr.strip()[-200:]}", file=sys.stderr)
                    continue
                found = doctypes(dest, app["name"])
                print(f"  {len(found)} DocTypes", file=sys.stderr)
                names |= found
            out[app["name"]] = sorted(names)
    OUT.write_text(json.dumps({"apps": out}, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({sum(len(v) for v in out.values())} DocTypes)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
