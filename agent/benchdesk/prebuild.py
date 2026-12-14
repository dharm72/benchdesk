"""Build script for a ready-made bench image.

    python -m benchdesk.prebuild v16-erpnext > bench.sh      # see catalog.json "prebuilt"

The script runs the very same steps a new bench runs (toolchain, bench init, get-app)
inside frappe/bench, with no /cache mounted, so Python, Node and the bench all land in
/workspace. docker/bench.Dockerfile runs it; a bench created from the image gets that
/workspace copied into its new volume by Docker, and its own steps then find
everything done and skip ahead.
"""

from __future__ import annotations

import shlex
import sys

from . import catalog, plans


def build_script(tag: str) -> str:
    stack = catalog.prebuilt_stack(tag)
    version = catalog.version_info(stack["version"])
    apps = catalog.order_apps([catalog.resolve_app(n, stack["version"]) for n in stack["apps"]])
    steps = [plans.toolchain_step(version), plans.init_step(stack["version"])]
    steps += [plans.get_app_step(a) for a in apps]

    out = ["#!/bin/bash", "set -eo pipefail",
           "export HOME=/home/frappe TERM=dumb PYTHONUNBUFFERED=1 CI=1"]
    for st in steps:
        out.append(f"echo {shlex.quote('=== ' + st.name)}")
        out.append(f"bash -c {shlex.quote(st.script)}")
    ws, bench = plans.WORKSPACE, plans.BENCH_DIR
    out.append(f"""\
echo "=== Record what is inside"
{{
  echo "{tag}, built $(date -u +%Y-%m-%d)"
  for d in {bench}/apps/*/; do
    echo "$(basename "$d") $(git -C "$d" rev-parse --abbrev-ref HEAD) $(git -C "$d" rev-parse --short HEAD)"
  done
}} > {ws}/.benchdesk-image
cat {ws}/.benchdesk-image
echo "=== Clean up downloads (benches use the shared cache for those)"
rm -rf {plans.TOOLS}/cache {plans.TOOLS}/.toolchain.lock "$HOME/.cache" "$HOME/.npm" "$HOME/.yarn"
du -sh {ws} || true
""")
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        tags = ", ".join(s["tag"] for s in catalog.prebuilt_stacks())
        print(f"usage: python -m benchdesk.prebuild <stack>   (stacks: {tags})", file=sys.stderr)
        return 2
    try:
        # bytes, so Windows doesn't turn \n into \r\n (bash would then read "pipefail\r")
        sys.stdout.buffer.write(build_script(argv[0]).encode())
    except catalog.CatalogError as e:
        print(e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
