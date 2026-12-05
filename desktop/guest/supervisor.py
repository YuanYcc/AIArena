"""Runs the shared Arena services inside the dedicated WSL 2 distribution."""
import base64
import fcntl
import grp
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
from pwd import getpwnam
import subprocess
import sys
import time
from urllib.parse import urlsplit

ROOT = Path("/opt/ai-arena")
STATE = Path("/var/lib/ai-arena-desktop")
RUNTIME = Path("/run/ai-arena-desktop")
PYTHON = ROOT / ".venv/bin/python"
DATABASE = "postgresql://arena@/arena?host=/var/run/postgresql"
PROVIDER_FILE = RUNTIME / "providers.json"
WORKER = "desktop-node"
SAFE_KINDS = {"openai", "anthropic", "openrouter"}
SECRET = re.compile(r"[A-Za-z0-9_-]{43}\Z")
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\Z")
ORIGIN = re.compile(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}\Z")


def options(config):
    if not isinstance(config, dict):
        raise ValueError("expected a configuration object")
    key, origin, port = (config.get(k) for k in ("key", "origin", "port"))
    if (not isinstance(key, str) or not SECRET.fullmatch(key) or not isinstance(origin, str)
            or not ORIGIN.fullmatch(origin) or int(origin.rsplit(":", 1)[1]) > 65535
            or type(port) is not int or not 1024 <= port <= 65535):
        raise ValueError("invalid desktop bridge")
    result = {"key": key, "origin": origin, "port": port}
    for field, low, high in (("parallel", 1, 8), ("builds", 1, 4), ("matches", 1, 8), ("bots", 2, 24)):
        val = config.get(field)
        if type(val) is not int or not low <= val <= high:
            raise ValueError("invalid desktop resource limit")
        result[field] = val
    if max(result["builds"], result["matches"]) > result["parallel"]:
        raise ValueError("queue limit exceeds total parallelism")
    providers = config.get("providers", {})
    if not isinstance(providers, dict) or len(providers) > 32:
        raise ValueError("invalid provider list")
    for service, provider in providers.items():
        if not NAME.fullmatch(service) or service == "codex_chatgpt" or not isinstance(provider, dict):
            raise ValueError("invalid provider service")
        if set(provider) != {"kind", "url", "key"} or provider["kind"] not in SAFE_KINDS:
            raise ValueError("unsupported provider settings")
        url = urlsplit(provider["url"])
        if (url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment
                or not isinstance(provider["key"], str) or not 1 <= len(provider["key"]) <= 4096):
            raise ValueError("invalid provider URL or key")
    return result | {"providers": providers}


def persistent_secret(name, generate=lambda: secrets.token_urlsafe(32)):
    path = STATE / name
    if not path.exists():
        with path.open("x", opener=lambda p, flags: os.open(p, flags, 0o600)) as file:
            file.write(generate())
    return path.read_text().strip()


def pg(*args, user="postgres", check=True, **kw):
    return subprocess.run(["/usr/bin/" + args[0], *args[1:]], user=user, check=check, **kw)


def start_database():
    pg("pg_ctlcluster", "17", "main", "start", user="root", check=False)
    pg("pg_isready", "-q", "-h", "/var/run/postgresql")
    result = pg("psql", "-At", "-d", "postgres", "-c", "SELECT 1 FROM pg_roles WHERE rolname='arena'",
                capture_output=True)
    if result.stdout.strip() != b"1":
        pg("createuser", "arena")
    result = pg("psql", "-At", "-d", "postgres", "-c", "SELECT 1 FROM pg_database WHERE datname='arena'",
                capture_output=True)
    if result.stdout.strip() != b"1":
        pg("createdb", "--owner=arena", "arena")


def start_worker_processes(config):
    env = {**os.environ, "ARENA_DATABASE_URL": DATABASE,
           "ARENA_ADMIN_ORIGIN": config["origin"], "ARENA_SEED_KEY": persistent_secret("seed"),
           "ARENA_D12_MAX_GAMES": "10000", "ARENA_D12_BATCH_SIZE": "32",
           "ARENA_AGENT_CONCURRENCY": str(min(4, config["parallel"])),
           "ARENA_PROVIDERS_FILE": str(PROVIDER_FILE),
           "ARENA_SANDBOX_IMAGE": "arena-sandbox:24.04"}
    worker_env = {**env, "ARENA_WORKER_URL": f"http://127.0.0.1:{config['port']}",
                  "ARENA_WORKER_ID": WORKER, "ARENA_WORKER_KEY": persistent_secret("worker"),
                  "ARENA_WORKER_CONCURRENCY": str(config["parallel"]),
                  "ARENA_WORKER_BUILD_SLOTS": str(config["builds"]),
                  "ARENA_WORKER_MATCH_SLOTS": str(config["matches"]),
                  "ARENA_WORKER_BOT_SLOTS": str(config["bots"])}
    local_otp = persistent_secret("administrator-totp", lambda: base64.b32encode(secrets.token_bytes(20)).decode())
    api_env = {**env, "ARENA_DESKTOP_BRIDGE": config["key"],
               "ARENA_DESKTOP_PASSWORD": persistent_secret("administrator"), "ARENA_DESKTOP_TOTP": local_otp}
    group = grp.getgrnam("docker").gr_gid
    role = {"user": "arena", "group": "arena", "extra_groups": []}
    node = {"user": "arena-worker", "group": "arena-worker", "extra_groups": [group]}
    old_umask = os.umask(0o077)
    try:
        PROVIDER_FILE.write_text(json.dumps(config["providers"]))
        os.chown(PROVIDER_FILE, getpwnam("arena").pw_uid, grp.getgrnam("arena").gr_gid)
    finally:
        os.umask(old_umask)

    subprocess.run([PYTHON, "-m", "desktop.guest.provision"], env={
        **api_env, "ARENA_WORKER_KEY": worker_env["ARENA_WORKER_KEY"]}, cwd=ROOT, check=True, **role)
    subprocess.run([PYTHON, "-m", "desktop.guest.provision", "preflight"], env=worker_env, cwd=ROOT, check=True, **node)
    yield subprocess.Popen([PYTHON, "-m", "uvicorn", "desktop.guest.web:app", "--host", "127.0.0.1",
                             "--port", str(config["port"]), "--no-access-log", "--no-proxy-headers"],
                            env=api_env, cwd=ROOT, **role)
    yield subprocess.Popen([PYTHON, "-m", "arena.scheduler"], env=env, cwd=ROOT, **role)
    yield subprocess.Popen([PYTHON, "-m", "arena.worker"], env=worker_env, cwd=ROOT, **node)
    if config["providers"]:
        yield subprocess.Popen([PYTHON, "-m", "arena.generation"], env=env, cwd=ROOT, **role)


def start_docker(children):
    children.append(subprocess.Popen(["dockerd", "--config-file", "/etc/docker/daemon.json"]))
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if children[-1].poll() is not None:
            raise RuntimeError("Docker stopped during startup")
        if subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            break
        time.sleep(1)
    else:
        raise RuntimeError("Docker did not start")
    if subprocess.run(["docker", "image", "inspect", "arena-sandbox:24.04"],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        subprocess.run(["docker", "load", "--input", ROOT / "runtime/sandbox.tar.gz"], check=True)


def shutdown(children):
    for process in reversed(children[1:]):
        if process.poll() is None:
            process.terminate()
    for process in reversed(children[1:]):
        try:
            process.wait(timeout=12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    if children and children[0].poll() is None:
        children[0].terminate()
        try:
            children[0].wait(timeout=12)
        except subprocess.TimeoutExpired:
            children[0].kill()
            children[0].wait()
    pg("pg_ctlcluster", "17", "main", "stop", "--mode", "fast", user="root", check=False)
    PROVIDER_FILE.unlink(missing_ok=True)


def run():
    config = options(json.loads(sys.stdin.buffer.readline(160 * 1024)))
    if subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "--target", "/run"]).strip() != b"tmpfs":
        raise RuntimeError("A RAM-backed /run filesystem is required to load provider credentials")
    if Path("/mnt/c/Windows").is_dir():
        raise RuntimeError("Windows drives must not be mounted in the Arena distribution")
    STATE.mkdir(mode=0o700, exist_ok=True)
    # The Linux distribution is dedicated to this application. Its bridge is private to a launcher session.
    RUNTIME.mkdir(mode=0o750, exist_ok=True)
    os.chown(RUNTIME, 0, grp.getgrnam("arena").gr_gid)
    with (STATE / "desktop.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        children = []
        stop = False

        def stopping(*_):
            nonlocal stop
            stop = True

        signal.signal(signal.SIGINT, stopping)
        signal.signal(signal.SIGTERM, stopping)
        try:
            start_database()
            start_docker(children)
            for child in start_worker_processes(config):
                children.append(child)
            while not stop:
                if any(child.poll() is not None for child in children):
                    raise RuntimeError("A required guest service stopped")
                readers, _, _ = select.select([sys.stdin], [], [], 1)
                if readers and not os.read(sys.stdin.fileno(), 1):
                    break
        finally:
            shutdown(children)


if __name__ == "__main__":
    run()
