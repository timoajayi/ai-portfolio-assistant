"""Validate the persistent ledger, optionally initializing it once."""

import json
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.identity import identity_key


MARKER = ".usage-ledger-initialized"
RECOVERY_BACKUP = "usage.sqlite3.recovery-backup"
RECOVERY_WORK = "usage.sqlite3.recovery-work"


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


def _fsync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sqlite_snapshot(source: Path, destination: Path) -> None:
    """Create an exclusive, consistent SQLite snapshot without copying live bytes."""
    created = False
    source_db = target_db = None
    try:
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        created = True
        source_db = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1)
        target_db = sqlite3.connect(destination.as_uri() + "?mode=rw", uri=True, timeout=1)
        source_db.backup(target_db)
        if target_db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise sqlite3.DatabaseError("snapshot integrity failure")
        target_db.close()
        target_db = None
        source_db.close()
        source_db = None
        fd = os.open(destination, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        _fsync_directory(destination.parent)
    except (OSError, sqlite3.Error):
        if target_db is not None:
            target_db.close()
        if source_db is not None:
            source_db.close()
        if created:
            try:
                destination.unlink()
                _fsync_directory(destination.parent)
            except OSError:
                pass
        fail("LEDGER_RECOVERY_BACKUP_FAILED")


def _file_digest(path: Path) -> tuple[tuple[int, int, int, int, int], bytes]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        fail("LEDGER_PATH_INVALID")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            fail("LEDGER_PATH_INVALID")
        before = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        digest = hashlib.sha256()
        with os.fdopen(fd, "rb", closefd=False) as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        info = os.fstat(fd)
        after = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if before != after:
            fail("LEDGER_RECOVERY_SOURCE_CHANGED")
        return before, digest.digest()
    finally:
        os.close(fd)


def _migrate_to_schema_6(path: Path, environment: dict, start_version: int) -> None:
    migrations = {
        1: ("migrate-v2", 2),
        2: ("migrate-v3", 3),
        3: ("migrate-v4", 4),
        4: ("migrate-v5", 5),
        5: ("migrate-v6", 6),
    }
    if type(start_version) is not int or start_version not in migrations:
        fail("LEDGER_SCHEMA_MISMATCH")
    try:
        identity_key(environment.get("IP_RATE_HMAC_KEY", ""))
    except ValueError:
        fail("IP_HMAC_KEY_FORMAT_INVALID")
    for version in range(start_version, 6):
        command, expected = migrations[version]
        status = _run_admin(path, command, workers_stopped=True, environment=environment,
                            failure_code="LEDGER_MIGRATION_FAILED")
        if status.get("disabled") is not True:
            fail("LEDGER_RECOVERY_PREREQUISITE_FAILED")
        if _schema_version(path) != expected:
            fail("LEDGER_SCHEMA_MISMATCH")


def _recover_interrupted_bootstrap(path: Path, environment: dict, status: dict,
                                   version: int, marker: Path) -> dict:
    """Migrate an unmarked disabled v1-v5 ledger on a copy, retaining its backup."""
    directory = path.parent
    backup = directory / RECOVERY_BACKUP
    working = directory / RECOVERY_WORK
    if marker.exists() or status.get("disabled") is not True or version not in range(1, 6):
        fail("LEDGER_RECOVERY_PREREQUISITE_FAILED")
    try:
        identity_key(environment.get("IP_RATE_HMAC_KEY", ""))
    except ValueError:
        fail("IP_HMAC_KEY_FORMAT_INVALID")
    sidecars = [Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    working_sidecars = [Path(str(working) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    artifacts = [backup, working]
    if any(item.exists() or item.is_symlink() for item in (*sidecars, *artifacts, *working_sidecars)):
        fail("LEDGER_RECOVERY_ARTIFACTS_PRESENT")

    original_identity = _file_digest(path)
    backup_created = working_created = swapped = False
    try:
        _sqlite_snapshot(path, backup)
        backup_created = True
        if _schema_version(backup) != version:
            fail("LEDGER_RECOVERY_BACKUP_FAILED")
        backup_status = _run_admin(backup, "status", environment=environment,
                                   failure_code="LEDGER_RECOVERY_BACKUP_FAILED")
        if backup_status.get("disabled") is not True:
            fail("LEDGER_RECOVERY_PREREQUISITE_FAILED")

        _sqlite_snapshot(backup, working)
        working_created = True
        if _schema_version(working) != version:
            fail("LEDGER_RECOVERY_BACKUP_FAILED")
        work_status = _run_admin(working, "status", environment=environment,
                                 failure_code="LEDGER_RECOVERY_BACKUP_FAILED")
        if work_status.get("disabled") is not True:
            fail("LEDGER_RECOVERY_PREREQUISITE_FAILED")

        _migrate_to_schema_6(working, environment, version)
        migrated_status = _run_admin(working, "status", environment=environment,
                                     failure_code="LEDGER_VALIDATION_FAILED")
        if (_schema_version(working) != 6 or migrated_status.get("disabled") is not True):
            fail("LEDGER_SCHEMA_MISMATCH")

        # Do not replace a ledger that changed after the snapshot was taken.
        if _file_digest(path) != original_identity:
            fail("LEDGER_RECOVERY_SOURCE_CHANGED")
        if any(item.exists() or item.is_symlink() for item in sidecars):
            fail("LEDGER_RECOVERY_ARTIFACTS_PRESENT")
        if any(item.exists() or item.is_symlink() for item in working_sidecars):
            fail("LEDGER_RECOVERY_ARTIFACTS_PRESENT")
        os.replace(working, path)
        working_created = False
        swapped = True
        _fsync_directory(directory)
        return _run_admin(path, "status", environment=environment,
                          failure_code="LEDGER_VALIDATION_FAILED")
    except BaseException:
        # Before the atomic replacement the original is untouched; remove only
        # artifacts created by this attempt. After replacement, retain the backup.
        if not swapped:
            for artifact, created in ((working, working_created), (backup, backup_created)):
                if created:
                    try:
                        artifact.unlink()
                    except OSError:
                        pass
            try:
                _fsync_directory(directory)
            except OSError:
                pass
        raise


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
    if (exists and bootstrap == "true" and not marker.exists()
            and any(sidecar.exists() or sidecar.is_symlink() for sidecar in sidecars)):
        # Do not let the validation connection recover or alter ambiguous journal state.
        fail("LEDGER_RECOVERY_ARTIFACTS_PRESENT")
    backup = directory / RECOVERY_BACKUP
    working = directory / RECOVERY_WORK
    backup_sidecars = [Path(str(backup) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    working_sidecars = [Path(str(working) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    if any(item.exists() or item.is_symlink() for item in (working, *working_sidecars)):
        # A working copy means a prior recovery was interrupted; review it offline.
        fail("LEDGER_RECOVERY_ARTIFACTS_PRESENT")
    if backup.exists() or backup.is_symlink() or any(
            item.exists() or item.is_symlink() for item in backup_sidecars):
        # A retained backup is accepted only beside a validated schema-6 ledger.
        if not exists or backup.is_symlink() or _schema_version(path) != 6:
            fail("LEDGER_RECOVERY_ARTIFACTS_PRESENT")
        backup_version = _schema_version(backup)
        if backup_version not in range(1, 6):
            fail("LEDGER_RECOVERY_ARTIFACTS_PRESENT")
        retained = _run_admin(backup, "status", environment=env,
                              failure_code="LEDGER_RECOVERY_ARTIFACTS_PRESENT")
        if retained.get("disabled") is not True:
            fail("LEDGER_RECOVERY_ARTIFACTS_PRESENT")

    if not exists:
        if bootstrap != "true":
            fail("LEDGER_MISSING_BOOTSTRAP_DISABLED")
        try:
            identity_key(env.get("IP_RATE_HMAC_KEY", ""))
        except ValueError:
            fail("IP_HMAC_KEY_FORMAT_INVALID")
        # This is a fresh, disabled database and Uvicorn has not started yet.
        # Reuse the operator migrations in order; never run this chain on an
        # existing ledger or on ordinary startup.
        init_status = _run_admin(path, "init", environment=env,
                                 failure_code="LEDGER_INITIALIZATION_FAILED")
        if init_status.get("disabled") is not True or _schema_version(path) != 1:
            fail("LEDGER_SCHEMA_MISMATCH")
        _migrate_to_schema_6(path, env, 1)

    status = _run_admin(path, "status", environment=env,
                        failure_code="LEDGER_VALIDATION_FAILED")
    version = _schema_version(path)
    if version != 6:
        # Bootstrap authorization is a one-time recovery authorization only
        # when no successful-initialization marker exists and the old ledger is
        # fully valid and durably disabled. Migrate a verified copy, never the
        # only copy of an existing ledger.
        if bootstrap != "true" or marker.exists():
            fail("LEDGER_SCHEMA_MISMATCH")
        status = _recover_interrupted_bootstrap(path, env, status, version, marker)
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
