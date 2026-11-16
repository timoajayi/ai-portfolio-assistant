"""Validate the persistent ledger, optionally initializing it once."""

import json
import os
from pathlib import Path
import subprocess
import sys
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.identity import identity_key


MARKER = ".usage-ledger-initialized"


def fail(code):
    # Fixed codes only: never log exception text, paths, or environment values.
    print(json.dumps({"event": "ledger_startup", "result": "refused", "code": code}),
          file=sys.stderr, flush=True)
    raise SystemExit("Usage ledger unavailable; startup refused.") from None


def _run_admin(path: Path, command: str, *, workers_stopped=False, environment=None,
               failure_code="LEDGER_VALIDATION_FAILED") -> dict:
    argv = [sys.executable, "-B", "-m", "src.usage_admin", "--database", str(path), command]
    if workers_stopped:
        argv.append("--confirm-workers-stopped")
    result = subprocess.run(
        argv,
        check=False, capture_output=True, text=True, env=environment,
    )
    if result.returncode != 0:
        fail(failure_code)
    try:
        status = json.loads(result.stdout)
    except (ValueError, TypeError):
        fail(failure_code)
    if type(status) is not dict or type(status.get("disabled")) is not bool:
        fail(failure_code)
    return status


def _schema_version(path: Path) -> int:
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.25)
        try:
            return db.execute("PRAGMA user_version").fetchone()[0]
        finally:
            db.close()
    except (OSError, sqlite3.Error, TypeError):
        fail("LEDGER_VALIDATION_FAILED")


def prepare_ledger(environment=None):
    env = os.environ if environment is None else environment
    raw = env.get("USAGE_LEDGER_PATH", "/var/lib/ai-portfolio-assistant/usage.sqlite3")
    path = Path(raw)
    if not path.is_absolute() or path.name != "usage.sqlite3" or path.is_symlink():
        fail("LEDGER_PATH_INVALID")
    directory = path.parent
    if directory.is_symlink():
        fail("MOUNT_PATH_INVALID")
    try:
        directory.stat()
    except FileNotFoundError:
        fail("MOUNT_DIRECTORY_MISSING")
    except OSError:
        fail("MOUNT_DIRECTORY_INACCESSIBLE")
    if not directory.is_dir():
        fail("MOUNT_DIRECTORY_INACCESSIBLE")
    if not os.access(directory, os.W_OK | os.X_OK, effective_ids=True):
        fail("MOUNT_NOT_WRITABLE_BY_RUNTIME_USER")
    marker = directory / MARKER
    if marker.is_symlink():
        fail("INITIALIZATION_MARKER_INVALID")

    # Prove the actual runtime UID can create SQLite files and sidecars here.
    probe = directory / f".ledger-write-check-{os.getpid()}"
    try:
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        probe.unlink()
    except OSError:
        fail("MOUNT_NOT_WRITABLE_BY_RUNTIME_USER")

    bootstrap = env.get("LEDGER_BOOTSTRAP_ONCE", "false")
    if bootstrap not in ("true", "false"):
        fail("BOOTSTRAP_FLAG_INVALID")
    try:
        exists = path.exists()
    except OSError:
        fail("LEDGER_PATH_INACCESSIBLE")
    sidecars = [Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    if not exists and any(sidecar.exists() or sidecar.is_symlink() for sidecar in sidecars):
        fail("SQLITE_SIDECAR_WITHOUT_DATABASE")
    if marker.exists() and not exists:
        fail("LEDGER_MISSING_AFTER_INITIALIZATION")

    if not exists:
        if bootstrap != "true":
            fail("LEDGER_MISSING_BOOTSTRAP_DISABLED")
        _run_admin(path, "init", environment=env, failure_code="LEDGER_INITIALIZATION_FAILED")
        # This is a fresh, disabled database and Uvicorn has not started yet.
        # Reuse the operator migrations in order; never run this chain on an
        # existing ledger or on ordinary startup.
        try:
            identity_key(env.get("IP_RATE_HMAC_KEY", ""))
        except ValueError:
            fail("IP_HMAC_KEY_FORMAT_INVALID")
        for expected_version, migration in enumerate(
                ("migrate-v2", "migrate-v3", "migrate-v4", "migrate-v5", "migrate-v6"), start=2):
            _run_admin(path, migration, workers_stopped=True, environment=env,
                       failure_code="LEDGER_MIGRATION_FAILED")
            if _schema_version(path) != expected_version:
                fail("LEDGER_SCHEMA_MISMATCH")
    status = _run_admin(path, "status", environment=env,
                        failure_code="LEDGER_VALIDATION_FAILED")
    if _schema_version(path) != 6:
        fail("LEDGER_SCHEMA_MISMATCH")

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
            fail("INITIALIZATION_MARKER_WRITE_FAILED")
    return status


def main():
    prepare_ledger()
    os.environ.pop("LEDGER_BOOTSTRAP_ONCE", None)
    os.execv("/app/.venv/bin/uvicorn", ["uvicorn", "src.api:app", "--host", "0.0.0.0",
             "--port", os.environ.get("PORT", "8080"), "--workers", "1", "--no-proxy-headers"])


if __name__ == "__main__":
    main()
