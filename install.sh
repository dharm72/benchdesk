#!/usr/bin/env bash
# BenchDesk installer for macOS and Linux.
#
#   curl -fsSL https://raw.githubusercontent.com/dharm72/benchdesk/main/install.sh | bash
#   ./install.sh --build        # from a clone: build the image instead of downloading it
#
# Needs only Docker. Everything else (Python, Node, MariaDB, Redis, bench) runs in containers.
# Run it again any time to update BenchDesk; your benches and sites are kept.
set -euo pipefail

IMAGE="${BENCHDESK_IMAGE:-ghcr.io/dharm72/benchdesk:latest}"
PORT="${BENCHDESK_PORT:-8800}"
NAME="benchdesk-agent"
BUILD=0
[ "${1:-}" = "--build" ] && BUILD=1

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- Docker
if ! command -v docker >/dev/null 2>&1; then
  case "$(uname -s)" in
    Darwin)
      die "Docker is not installed. Install Docker Desktop (https://www.docker.com/products/docker-desktop/) or OrbStack (https://orbstack.dev), start it, then run this again." ;;
    Linux)
      warn "Docker is not installed."
      read -r -p "Install Docker Engine now with the official script (needs sudo)? [y/N] " ans </dev/tty || ans=n
      [[ "$ans" =~ ^[Yy]$ ]] || die "Install Docker (https://docs.docker.com/engine/install/) and run this again."
      curl -fsSL https://get.docker.com | sh
      sudo usermod -aG docker "$USER" || true
      warn "Added $USER to the docker group. If the next step fails, log out and back in, then rerun." ;;
    *) die "Unsupported OS. On Windows use install.ps1." ;;
  esac
fi

if ! docker info >/dev/null 2>&1; then
  die "Docker is installed but not running (or you lack permission). Start Docker and run this again."
fi
say "Docker $(docker version --format '{{.Server.Version}}') is running"

# Memory check: a bench with ERPNext needs about 4 GB available to Docker.
mem=$(docker info --format '{{.MemTotal}}' 2>/dev/null || echo 0)
if [ "$mem" -gt 0 ] && [ "$mem" -lt 4000000000 ]; then
  warn "Docker has only $((mem / 1000000)) MB of memory. Give it at least 4 GB (6+ GB for ERPNext) in Docker settings."
fi

# ---------------------------------------------------------------- image
if [ "$BUILD" = 1 ]; then
  [ -f "${BASH_SOURCE[0]:-}" ] || die "--build works only from a clone of the repository (./install.sh --build)"
  ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  say "Building agent image from $ROOT"
  docker build -f "$ROOT/docker/Dockerfile" -t benchdesk:local "$ROOT"
  IMAGE="benchdesk:local"
else
  say "Pulling $IMAGE"
  docker pull "$IMAGE"
fi

# ---------------------------------------------------------------- run
if docker ps -a --format '{{.Names}}' | grep -qx "$NAME"; then
  say "Updating BenchDesk (your benches and sites are kept)"
  docker rm -f "$NAME" >/dev/null
fi

docker volume create benchdesk-data >/dev/null
docker run -d --name "$NAME" --restart unless-stopped \
  -p "127.0.0.1:${PORT}:8800" \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v benchdesk-data:/data \
  "$IMAGE" >/dev/null

say "Waiting for BenchDesk to start..."
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then break; fi
  sleep 1
done

URL="http://localhost:${PORT}"
say "BenchDesk is running at $URL"
if command -v open >/dev/null 2>&1; then open "$URL"
elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" >/dev/null 2>&1 || true
fi
