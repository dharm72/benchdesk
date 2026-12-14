"""Docker operations. Everything that touches the Docker Engine lives here so the
rest of the agent can be tested with a fake backend."""

from __future__ import annotations

import os
import socket
import time
from typing import Callable

import threading
from concurrent.futures import ThreadPoolExecutor

from . import plans, stats

BENCH_IMAGE = os.environ.get("BENCHDESK_BENCH_IMAGE", "frappe/bench:latest")
REDIS_IMAGE = os.environ.get("BENCHDESK_REDIS_IMAGE", "redis:7-alpine")
LABEL = "benchdesk"
CREATE_TIMEOUT = 1800  # seconds Docker may take to create a bench container (see slow_client)
CACHE_VOLUME = "benchdesk-cache"  # pip/uv/yarn/npm downloads + Python/Node, shared by benches
BIND_HOST = os.environ.get("BENCHDESK_BIND", "127.0.0.1")  # set 0.0.0.0 to share sites on your LAN

Log = Callable[[str], None]


class PortInUse(RuntimeError):
    pass


class DockerBackend:
    def __init__(self):
        import docker  # imported lazily so tests don't need the SDK

        self._docker = docker
        self.client = docker.from_env()
        self.api = self.client.api
        # Creating a bench container from a ready-made image makes Docker copy a few GB
        # into the new volume before it answers: minutes on a slow disk, far past the
        # SDK's usual 60 s. Only that call uses this patient connection.
        self.slow_client = docker.from_env(timeout=CREATE_TIMEOUT)

    # ----------------------------------------------------------------- status
    def ping(self) -> dict:
        try:
            self.client.ping()
            v = self.client.version()
            return {"ok": True, "version": v.get("Version"), "os": v.get("Os"),
                    "arch": v.get("Arch")}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    def system_info(self) -> dict:
        try:
            info = self.client.info()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
        images = {}
        for ref in ("frappe/bench", "mariadb:10.6", "mariadb:11.8", "redis:7-alpine"):
            try:
                self.client.images.get(ref if ":" in ref else f"{ref}:latest")
                images[ref] = True
            except Exception:  # noqa: BLE001
                images[ref] = False
        return {"ok": True, "version": info.get("ServerVersion"), "mem_total": info.get("MemTotal"),
                "cpus": info.get("NCPU"), "arch": info.get("Architecture"),
                "os": info.get("OperatingSystem"), "images": images}

    # ----------------------------------------------------------------- live stats
    _disk_cache: dict = {}
    _disk_lock = threading.Lock()

    def _container_stats(self, name: str) -> dict | None:
        c = self._get(name)
        if c is None or c.status != "running":
            return None
        try:
            raw = c.stats(stream=False)  # two samples ~1s apart, like `docker stats`
        except Exception:  # noqa: BLE001
            return None
        return {"cpu": stats.cpu_percent(raw), "mem": stats.memory_used(raw),
                "started_at": c.attrs.get("State", {}).get("StartedAt")}

    def bench_stats(self, bench: str) -> dict:
        """CPU / memory of the bench and its Redis, uptime, and which Frappe
        processes are up. Containers are sampled in parallel."""
        names = [plans.bench_container(bench), plans.redis_container(bench)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            main, redis = pool.map(self._container_stats, names)
        if main is None:
            return {"running": False}
        code, out = self.exec_output(names[0], "ps -eo args --no-headers 2>/dev/null")
        return {
            "running": True,
            "cpu": round(main["cpu"] + (redis or {}).get("cpu", 0), 1),
            "mem": main["mem"] + (redis or {}).get("mem", 0),
            "uptime": stats.uptime_seconds(main["started_at"]),
            "processes": stats.parse_processes(out if code == 0 else ""),
        }

    def volume_sizes(self, max_age: float = 120) -> dict[str, int]:
        """Disk used by each BenchDesk volume. `docker system df` is slow, so the
        result is cached and refreshed in the background."""
        now = time.time()
        with self._disk_lock:
            cached = self._disk_cache.get("data")
            fresh = cached is not None and now - self._disk_cache.get("at", 0) < max_age
            if not fresh and not self._disk_cache.get("busy"):
                self._disk_cache["busy"] = True
                threading.Thread(target=self._refresh_volume_sizes, daemon=True).start()
        return cached or {}

    def _refresh_volume_sizes(self) -> None:
        sizes: dict[str, int] = {}
        try:
            try:
                data = self.api._result(self.api._get(self.api._url("/system/df"),
                                                      params={"type": "volume"}), True)
            except Exception:  # noqa: BLE001 - older engines: no type filter
                data = self.api.df()
            for v in data.get("Volumes") or []:
                if v.get("Name", "").startswith("benchdesk-"):
                    sizes[v["Name"]] = (v.get("UsageData") or {}).get("Size", -1)
        finally:
            with self._disk_lock:
                if sizes:
                    self._disk_cache.update(data=sizes, at=time.time())
                self._disk_cache["busy"] = False

    def _get(self, name: str):
        try:
            return self.client.containers.get(name)
        except self._docker.errors.NotFound:
            return None

    def container_state(self, name: str) -> str:
        c = self._get(name)
        return c.status if c else "missing"

    def _has_image(self, image: str) -> bool:
        try:
            self.client.images.get(image)
            return True
        except self._docker.errors.ImageNotFound:
            return False

    def _pull(self, image: str, log: Log, refresh: bool = False) -> None:
        """Download `image` unless it's already here. With refresh, ask the registry
        for a newer build too (only the changed layers are downloaded)."""
        if not refresh and self._has_image(image):
            return
        log(f"Pulling {image} (this can take a few minutes the first time)...")
        last = 0.0
        for event in self.api.pull(image, stream=True, decode=True):
            if event.get("error"):  # a streamed pull reports failures as events
                raise RuntimeError(event["error"])
            now = time.time()
            status = event.get("status", "")
            if status.startswith(("Pull complete", "Digest", "Status")) or now - last > 5:
                log(f"  {event.get('id', '')} {status} {event.get('progress', '')}".rstrip())
                last = now

    # ----------------------------------------------------------------- infra
    def ensure_network(self, log: Log) -> None:
        nets = self.client.networks.list(names=[plans.NETWORK])
        net = nets[0] if nets else self.client.networks.create(plans.NETWORK, labels={LABEL: "1"})
        if not nets:
            log(f"Created network {plans.NETWORK}")
        # Join the agent itself so it can health-check benches by container name.
        me = self._get(socket.gethostname())
        if me is not None:
            net.reload()
            if me.id not in [c.id for c in net.containers]:
                net.connect(me)
                log("Connected agent to network")

    def ensure_mariadb(self, version: str, root_password: str, log: Log) -> str:
        name = plans.db_container(version)
        c = self._get(name)
        if c is None:
            image = f"mariadb:{version}"
            self._pull(image, log)
            cmd = ["--character-set-server=utf8mb4", "--collation-server=utf8mb4_unicode_ci",
                   # development speed settings, permanent for containers created from now on
                   f"--innodb-buffer-pool-size={self._buffer_pool_size()}",
                   "--innodb-flush-log-at-trx-commit=2"]
            if version.startswith("10."):
                cmd += ["--skip-character-set-client-handshake", "--skip-innodb-read-only-compressed"]
            log(f"Creating {name}")
            c = self.client.containers.run(
                image, cmd, name=name, detach=True, network=plans.NETWORK,
                environment={"MARIADB_ROOT_PASSWORD": root_password, "MARIADB_ROOT_HOST": "%"},
                volumes={f"{name}-data": {"bind": "/var/lib/mysql", "mode": "rw"}},
                restart_policy={"Name": "unless-stopped"}, labels={LABEL: "db"},
            )
        elif c.status != "running":
            log(f"Starting {name}")
            c.start()
        log("Waiting for MariaDB to accept connections...")
        deadline = time.time() + 120
        while time.time() < deadline:
            # Over TCP: on first start the image runs a temporary setup server without
            # networking, then restarts; only the real server answers on 127.0.0.1:3306.
            code, _ = c.exec_run(["mariadb-admin", "ping", "-h", "127.0.0.1", "--protocol=tcp",
                                  "-uroot", f"-p{root_password}", "--silent"])
            if code == 0:
                log("MariaDB is ready")
                self._tune_mariadb(c, root_password, log)
                return name
            time.sleep(2)
        raise RuntimeError(f"MariaDB {version} did not become ready in 120s; check `docker logs {name}`")

    def _buffer_pool_size(self) -> int:
        """1/6 of Docker's memory, between 256 MB and 2 GB, in 128 MB steps."""
        try:
            mem = (self.client.info() or {}).get("MemTotal") or 0
        except Exception:  # noqa: BLE001
            mem = 0
        pool = max(256 << 20, min(2 << 30, mem // 6 if mem else 512 << 20))
        return pool - pool % (128 << 20)

    def _tune_mariadb(self, c, root_password: str, log: Log) -> None:
        """Development settings that make big restores several times faster: a larger
        InnoDB buffer pool (1/6 of Docker's memory, 256 MB–2 GB) and flushing the redo
        log once a second instead of at every commit. Applied on every start, so older
        MariaDB containers get them too. A crash can lose the last second of writes,
        which is acceptable for development copies."""
        pool = self._buffer_pool_size()
        sql = (f"SET GLOBAL innodb_buffer_pool_size={pool}; "
               "SET GLOBAL innodb_flush_log_at_trx_commit=2;")
        code, out = c.exec_run(["mariadb", "-h", "127.0.0.1", "--protocol=tcp", "-uroot",
                                f"-p{root_password}", "-e", sql])
        if code == 0:
            log(f"MariaDB tuned for development (buffer pool {pool >> 20} MB, relaxed flushing)")
        else:
            log("Note: couldn't apply MariaDB speed settings: " + out.decode(errors="replace").strip()[:200])

    def ensure_bench_containers(self, bench: dict, log: Log) -> None:
        name = bench["name"]
        redis = self._get(plans.redis_container(name))
        if redis is None:
            self._pull(REDIS_IMAGE, log)
            log("Creating Redis")
            self.client.containers.run(
                REDIS_IMAGE, name=plans.redis_container(name), detach=True,
                network=plans.NETWORK, restart_policy={"Name": "unless-stopped"},
                labels={LABEL: "redis", "benchdesk.bench": name},
            )
        elif redis.status != "running":
            redis.start()

        c = self._get(plans.bench_container(name))
        if c is None:
            image = self._bench_image(bench, log)
            web, sio = bench["web_port"], bench["socketio_port"]
            log(f"Creating bench container (web :{web}, socketio :{sio})")
            try:
                self.slow_client.containers.run(
                    image, ["sleep", "infinity"], name=plans.bench_container(name),
                    # init: a tiny PID 1 that reaps finished processes, so `bench start`
                    # restarts and cancelled steps don't leave zombies behind
                    detach=True, init=True, user="frappe", working_dir=plans.WORKSPACE,
                    network=plans.NETWORK, hostname=name,
                    # 127.0.0.1 only: sites are for this computer, not the whole network
                    ports={f"{web}/tcp": (BIND_HOST, web), f"{sio}/tcp": (BIND_HOST, sio)},
                    volumes={plans.bench_volume(name): {"bind": plans.WORKSPACE, "mode": "rw"},
                             CACHE_VOLUME: {"bind": plans.CACHE, "mode": "rw"}},
                    labels={LABEL: "bench", "benchdesk.bench": name},
                )
            except self._docker.errors.APIError as e:
                stale = self._get(plans.bench_container(name))
                if stale is not None:
                    stale.remove(force=True)
                if "port is already allocated" in str(e) or "address already in use" in str(e):
                    raise PortInUse(str(e)) from e
                raise
        elif c.status != "running":
            log("Starting bench container")
            c.start()

    def _bench_image(self, bench: dict, log: Log) -> str:
        """The image for a new bench container. A ready-made image has /workspace
        filled in (toolchain, bench init, apps built); Docker copies that into the
        bench's volume when the volume is new. If the image can't be had (offline,
        no build for this CPU), fall back to frappe/bench: the steps that follow
        then install everything themselves."""
        image = bench.get("image")
        if not image or image == BENCH_IMAGE:
            self._pull(BENCH_IMAGE, log)
            return BENCH_IMAGE
        try:
            # Ready-made images are rebuilt every week: get the newest one.
            self._pull(image, log, refresh=True)
        except Exception as e:  # noqa: BLE001
            if self._has_image(image):
                log(f"Couldn't check for a newer {image} ({str(e)[:200]}); using the copy on this computer")
            else:
                log(f"Couldn't get the ready-made bench {image} ({str(e)[:200]}); "
                    "setting it up from scratch instead")
                self._pull(BENCH_IMAGE, log)
                return BENCH_IMAGE
        try:
            self.client.volumes.get(plans.bench_volume(bench["name"]))
            log(f"Using ready-made bench {image}")
        except self._docker.errors.NotFound:
            log(f"Using ready-made bench {image}: copying it into the bench's volume (a minute or two)...")
        return image

    def start_existing_containers(self, bench: str, log: Log) -> None:
        for n in (plans.redis_container(bench), plans.bench_container(bench)):
            c = self._get(n)
            if c is not None and c.status != "running":
                c.start()
                log(f"Started {n}")

    def stop_bench_containers(self, bench: str, log: Log) -> None:
        for n in (plans.bench_container(bench), plans.redis_container(bench)):
            c = self._get(n)
            if c is not None and c.status == "running":
                log(f"Stopping {n}")
                c.stop(timeout=10)

    def remove_bench(self, bench: str, log: Log) -> None:
        for n in (plans.bench_container(bench), plans.redis_container(bench)):
            c = self._get(n)
            if c is not None:
                log(f"Removing {n}")
                c.remove(force=True)
        try:
            self.client.volumes.get(plans.bench_volume(bench)).remove(force=True)
            log(f"Removed volume {plans.bench_volume(bench)}")
        except self._docker.errors.NotFound:
            pass

    # ----------------------------------------------------------------- exec
    def exec_stream(self, container: str, script: str, user: str, log: Log,
                    env: dict | None = None, pidfile: str | None = None) -> int:
        """Run `script` in the container and stream its output. With `pidfile`, the
        script runs in its own process group whose id is written there, so
        cancel_exec() can stop it together with everything it started."""
        environment = {"HOME": "/home/frappe" if user == "frappe" else "/root",
                       "TERM": "dumb", "PYTHONUNBUFFERED": "1", "CI": "1", **(env or {})}
        cmd = ["bash", "-c", script]
        if pidfile:
            environment["BENCHDESK_SCRIPT"] = f"echo $$ > {pidfile}\n{script}"
            cmd = ["bash", "-c", 'if command -v setsid >/dev/null; then exec setsid --wait bash -c "$BENCHDESK_SCRIPT"; '
                                 'else exec bash -c "$BENCHDESK_SCRIPT"; fi']
        exec_id = self.api.exec_create(
            container, cmd, user=user, workdir=plans.WORKSPACE, environment=environment,
        )["Id"]
        buf = ""
        for chunk in self.api.exec_start(exec_id, stream=True):
            buf += chunk.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
            *lines, buf = buf.split("\n")
            for line in lines:
                log(line)
        if buf:
            log(buf)
        return self.api.exec_inspect(exec_id)["ExitCode"] or 0

    # ----------------------------------------------------------------- files in/out
    def put_tar(self, container: str, dest: str, tar_path: str, log: Log) -> None:
        """Unpack a tar archive (built by the agent, owned by uid 1000 = frappe) into
        `dest` inside the bench container, streaming it from disk."""
        c = self._get(container)
        if c is None or c.status != "running":
            raise RuntimeError("Bench container is not running")
        code, out = c.exec_run(["mkdir", "-p", dest], user="frappe")
        if code != 0:
            raise RuntimeError(out.decode(errors="replace"))
        size = os.path.getsize(tar_path)
        log(f"Copying {size / 1024 ** 2:.0f} MB into the bench...")
        with open(tar_path, "rb") as f:
            if not c.put_archive(dest, f):
                raise RuntimeError("Docker refused the copy")
        log("Copied")

    def stream_file(self, container: str, path: str):
        """(size, generator of bytes) for one file inside a container, read through
        Docker's tar stream without writing a temp file."""
        import io
        import tarfile

        c = self._get(container)
        if c is None or c.status != "running":
            raise FileNotFoundError("Bench container is not running")
        try:
            chunks, stat = c.get_archive(path)
        except self._docker.errors.NotFound as e:
            raise FileNotFoundError(path) from e
        if stat.get("mode", 0) & 0o20000000000:  # directory bit
            raise FileNotFoundError(path)

        class _Reader(io.RawIOBase):
            def __init__(self, it):
                self.it, self.buf = iter(it), b""

            def readable(self):
                return True

            def readinto(self, b):
                while not self.buf:
                    try:
                        self.buf = next(self.it)
                    except StopIteration:
                        return 0
                n = min(len(b), len(self.buf))
                b[:n], self.buf = self.buf[:n], self.buf[n:]
                return n

        tf = tarfile.open(fileobj=io.BufferedReader(_Reader(chunks), 1 << 20), mode="r|")
        member = tf.next()
        if member is None or not member.isfile():
            raise FileNotFoundError(path)
        fobj = tf.extractfile(member)

        def gen():
            try:
                while True:
                    block = fobj.read(1 << 20)
                    if not block:
                        break
                    yield block
            finally:
                tf.close()

        return member.size, gen()

    def cancel_exec(self, container: str, pidfile: str) -> None:
        """Stop a running step: TERM its whole process group, then KILL after 5s."""
        c = self._get(container)
        if c is None or c.status != "running":
            return
        c.exec_run(["bash", "-c",
                    f'pg=$(cat {pidfile} 2>/dev/null) || exit 0; kill -TERM -- -$pg 2>/dev/null; '
                    f'for i in 1 2 3 4 5; do kill -0 -- -$pg 2>/dev/null || exit 0; sleep 1; done; '
                    f'kill -KILL -- -$pg 2>/dev/null; true'], user="root")

    def exec_output(self, container: str, script: str, user: str = "frappe") -> tuple[int, str]:
        c = self._get(container)
        if c is None or c.status != "running":
            return 1, ""
        code, out = c.exec_run(["bash", "-c", script], user=user)
        return code, out.decode("utf-8", errors="replace")

    def http_ok(self, host: str, port: int) -> bool:
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            return False
