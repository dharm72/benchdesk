"""Request guards for the agent API.

The agent can create and delete Docker containers, which is root-level access to the
computer. It listens on 127.0.0.1 only, but a web page open in the same browser could
still try to reach it:

* DNS rebinding: a site makes its own hostname resolve to 127.0.0.1 and then calls
  the agent as "same origin". Blocked by accepting only localhost Host headers.
* Cross-site requests (CSRF): another site's page posts to http://localhost:8800.
  Blocked by rejecting state-changing requests and WebSockets whose Origin is not
  the agent itself.
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit

LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def allowed_hosts() -> set[str]:
    extra = os.environ.get("BENCHDESK_ALLOWED_HOSTS", "")
    return LOCAL_HOSTS | {h.strip().lower() for h in extra.split(",") if h.strip()}


def _hostname(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):  # [::1]:8800
        return host.split("]")[0] + "]"
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def host_ok(host_header: str | None) -> bool:
    if not host_header:
        return False
    return _hostname(host_header) in allowed_hosts()


def origin_ok(origin: str | None, host_header: str | None) -> bool:
    """No Origin header (curl, same-origin GET in some browsers) is fine; otherwise
    the Origin must be the agent itself, or the Vite dev server on localhost."""
    if origin is None or origin == "":
        return True
    if origin == "null":
        return False
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    hostname = parts.hostname.lower()
    if hostname == "::1":
        hostname = "[::1]"
    return hostname in allowed_hosts()


def check(method: str, host_header: str | None, origin: str | None, websocket: bool = False) -> str | None:
    """Return a reason string when the request must be refused, else None."""
    if not host_ok(host_header):
        return "Host not allowed"
    if (websocket or method.upper() not in SAFE_METHODS) and not origin_ok(origin, host_header):
        return "Cross-site request refused"
    return None
