"""Validate the persistent ledger, optionally initializing it once."""

import json
import os
from pathlib import Path
import subprocess
import sys


MARKER = ".usage-ledger-initialized"


def fail():
    raise SystemExit("Usage ledger unavailable; startup refused.") from None


def _run_admin(path: Path, command: str) -> dict:
    result = subprocess.run(
        [sys.executable, "-B", "-m", "src.usage_admin", "--database", str(path), command],
        check=False, capture_output=True, text=True,
    )
    if result.returncode != 0:
        fail()
    try:
        status = json.loads(result.stdout)
    except (ValueError, TypeError):
        fail()
    if type(status) is not dict or type(status.get("disabled")) is not bool:
        fail()
    return status


def prepare_ledger(environment=None):
    env = os.environ if environment is None else environment
    raw = env.get("USAGE_LEDGER_PATH", "/var/lib/ai-portfolio-assistant/usage.sqlite3")
    path = Path(raw)
    if not path.is_absolute() or path.name != "usage.sqlite3" or path.is_symlink():
        fail()
    directory = path.parent
    if directory.is_symlink() or not directory.is_dir():
        fail()
    marker = directory / MARKER
    if marker.is_symlink():
        fail()

    # Prove the actual runtime UID can create SQLite files and sidecars here.
    probe = directory / f".ledger-write-check-{os.getpid()}"
    try:
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        probe.unlink()
    except OSError:
        fail()

    bootstrap = env.get("LEDGER_BOOTSTRAP_ONCE", "false")
    if bootstrap not in ("true", "false"):
        fail()
    exists = path.exists()
    sidecars = [Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    if not exists and any(sidecar.exists() or sidecar.is_symlink() for sidecar in sidecars):
        fail()
    if marker.exists() and not exists:
        fail()

    if not exists:
        if bootstrap != "true":
            fail()
        _run_admin(path, "init")
    status = _run_admin(path, "status")

    if bootstrap == "true" and not marker.exists():
        try:
            fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write("schema-validated\n")
                stream.flush()
                os.fsync(stream.fileno())
            dirfd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        except OSError:
            fail()
    return status


def main():
    prepare_ledger()
    os.environ.pop("LEDGER_BOOTSTRAP_ONCE", None)
    os.execv("/app/.venv/bin/uvicorn", ["uvicorn", "src.api:app", "--host", "0.0.0.0",
             "--port", os.environ.get("PORT", "8080"), "--workers", "1", "--no-proxy-headers"])


if __name__ == "__main__":
    main()
