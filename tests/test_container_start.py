import os
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts.container_start import RECOVERY_BACKUP, RECOVERY_WORK, prepare_ledger
from src.identity import identity_key, identity_key_tag
from src.usage import UsageLedger
from src.usage_admin import main as admin_main


class ContainerLedgerStartupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name) / "disk"
        self.directory.mkdir()
        self.database = self.directory / "usage.sqlite3"
        self.environment = {"USAGE_LEDGER_PATH": str(self.database), "LEDGER_BOOTSTRAP_ONCE": "false",
                           "IP_RATE_HMAC_KEY": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"}

    def tearDown(self):
        os.chmod(self.directory, 0o700)
        self.temp.cleanup()

    def assert_startup_code(self, code, environment=None):
        output = io.StringIO()
        with contextlib.redirect_stderr(output), self.assertRaises(SystemExit):
            prepare_ledger(self.environment if environment is None else environment)
        event = json.loads(output.getvalue())
        self.assertEqual(set(event), {"event", "result", "code"})
        self.assertEqual(event["code"], code)
        self.assertEqual(event["event"], "ledger_startup")
        return event

    def create_legacy_ledger(self, path, version, *, disabled=True):
        ledger = UsageLedger(path)
        ledger.initialize()
        with sqlite3.connect(path) as db:
            db.execute("UPDATE control SET disabled=?,last_day='2026-11-17' WHERE id=1",
                       (int(disabled),))
            db.execute("INSERT INTO periods VALUES('day','2026-11-17',7,2,3)")
            db.execute("INSERT INTO periods VALUES('month','2026-11',7,2,3)")
        key_tag = identity_key_tag(identity_key(self.environment["IP_RATE_HMAC_KEY"]))
        migrations = (
            (2, lambda: ledger.migrate(workers_stopped=True)),
            (3, lambda: ledger.migrate_issuance(workers_stopped=True)),
            (4, lambda: ledger.migrate_identity(key_tag, workers_stopped=True)),
            (5, lambda: ledger.migrate_verification(workers_stopped=True)),
            (6, lambda: ledger.migrate_gateway_replay(workers_stopped=True)),
        )
        for target, migrate in migrations:
            if target > version:
                break
            migrate()
        return ledger

    def test_explicit_bootstrap_creates_disabled_schema_and_marker(self):
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        result = prepare_ledger(self.environment)
        self.assertTrue(result["disabled"])
        self.assertTrue(self.database.is_file())
        import sqlite3
        with sqlite3.connect(f"file:{self.database}?mode=ro", uri=True) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertEqual(db.execute("SELECT disabled FROM control WHERE id=1").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT disabled FROM issuance_control WHERE id=1").fetchone()[0], 1)
        self.assertEqual((self.directory / ".usage-ledger-initialized").read_text(), "schema-validated\n")
        self.assertEqual(admin_main(["--database", str(self.database), "status"]), 0)

    def test_missing_without_authorization_fails(self):
        self.assert_startup_code("LEDGER_MISSING_BOOTSTRAP_DISABLED")
        self.assertFalse(self.database.exists())

    def test_missing_mount_is_distinguished(self):
        self.assert_startup_code("MOUNT_DIRECTORY_MISSING", {
            "USAGE_LEDGER_PATH": str(self.directory / "absent" / "usage.sqlite3"),
            "LEDGER_BOOTSTRAP_ONCE": "true",
        })

    def test_invalid_path_is_distinguished(self):
        self.assert_startup_code("LEDGER_PATH_INVALID", {
            "USAGE_LEDGER_PATH": "relative/usage.sqlite3", "LEDGER_BOOTSTRAP_ONCE": "true",
        })

    def test_invalid_ip_key_has_fixed_diagnostic(self):
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        self.environment["IP_RATE_HMAC_KEY"] = "DO_NOT_LOG-this-invalid-secret"
        event = self.assert_startup_code("IP_HMAC_KEY_FORMAT_INVALID")
        self.assertNotIn("DO_NOT_LOG", json.dumps(event))

    def test_existing_database_validates_with_either_flag_without_reset(self):
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        prepare_ledger(self.environment)
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "false"
        before = self.database.read_bytes()
        self.assertTrue(prepare_ledger(self.environment)["disabled"])
        self.assertEqual(before, self.database.read_bytes())
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        self.assertTrue(prepare_ledger(self.environment)["disabled"])
        self.assertEqual(before, self.database.read_bytes())

    def test_schema_one_to_five_are_rejected_on_normal_startup(self):
        import sqlite3
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        prepare_ledger(self.environment)
        for version in range(1, 6):
            with sqlite3.connect(self.database) as db:
                db.execute(f"PRAGMA user_version={version}")
            self.environment["LEDGER_BOOTSTRAP_ONCE"] = "false"
            with self.assertRaises(SystemExit):
                prepare_ledger(self.environment)
        with sqlite3.connect(self.database) as db:
            db.execute("PRAGMA user_version=6")

    def test_marker_prevents_recreation_after_database_loss(self):
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        prepare_ledger(self.environment)
        self.database.unlink()
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "false"
        with self.assertRaises(SystemExit):
            prepare_ledger(self.environment)
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        with self.assertRaises(SystemExit):
            prepare_ledger(self.environment)
        self.assertFalse(self.database.exists())

    def test_corrupt_existing_database_fails_without_repair(self):
        self.database.write_bytes(b"not sqlite")
        before = self.database.read_bytes()
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        with self.assertRaises(SystemExit):
            prepare_ledger(self.environment)
        self.assertEqual(before, self.database.read_bytes())

    def test_symlinked_database_is_rejected(self):
        target = self.directory / "other"
        target.write_bytes(b"untouched")
        self.database.symlink_to(target)
        with self.assertRaises(SystemExit):
            prepare_ledger(self.environment)
        self.assertEqual(target.read_bytes(), b"untouched")

    def test_read_only_directory_fails_safely(self):
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        self.directory.chmod(0o500)
        try:
            with self.assertRaises(SystemExit):
                prepare_ledger(self.environment)
            self.assertFalse(self.database.exists())
        finally:
            self.directory.chmod(0o700)

    def test_stale_sidecars_prevent_empty_database_initialization(self):
        (self.directory / "usage.sqlite3-wal").write_bytes(b"stale")
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        self.assert_startup_code("SQLITE_SIDECAR_WITHOUT_DATABASE")
        self.assertFalse(self.database.exists())

    def test_corrupt_ledger_uses_validation_category(self):
        self.database.write_bytes(b"private-ledger-bytes")
        output = io.StringIO()
        with contextlib.redirect_stderr(output), self.assertRaises(SystemExit):
            prepare_ledger(self.environment)
        self.assertEqual(json.loads(output.getvalue())["code"], "LEDGER_VALIDATION_FAILED")
        self.assertNotIn("private-ledger-bytes", output.getvalue())

    def test_initialization_flag_must_be_exact(self):
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "True"
        with self.assertRaises(SystemExit):
            prepare_ledger(self.environment)
        self.assertFalse(self.database.exists())

    def test_recovery_completes_interrupted_schema_versions_and_preserves_state(self):
        for version in range(1, 6):
            with self.subTest(version=version):
                directory = self.directory / f"schema-{version}"
                directory.mkdir()
                database = directory / "usage.sqlite3"
                environment = dict(self.environment, USAGE_LEDGER_PATH=str(database),
                                   LEDGER_BOOTSTRAP_ONCE="true")
                self.create_legacy_ledger(database, version)

                result = prepare_ledger(environment)

                self.assertTrue(result["disabled"])
                with sqlite3.connect(database) as db:
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
                    self.assertEqual(db.execute(
                        "SELECT admitted,embedding_ops,generation_ops FROM periods "
                        "WHERE kind='day' AND period='2026-11-17'").fetchone(), (7, 2, 3))
                    self.assertEqual(db.execute("SELECT disabled FROM control WHERE id=1").fetchone()[0], 1)
                    self.assertEqual(db.execute("SELECT disabled FROM issuance_control WHERE id=1").fetchone()[0], 1)
                backup = directory / RECOVERY_BACKUP
                self.assertTrue(backup.is_file())
                self.assertEqual(UsageLedger(backup).status()["disabled"], True)
                self.assertEqual((directory / ".usage-ledger-initialized").read_text(), "schema-validated\n")
                committed = database.read_bytes()
                environment["LEDGER_BOOTSTRAP_ONCE"] = "false"
                self.assertTrue(prepare_ledger(environment)["disabled"])
                self.assertEqual(database.read_bytes(), committed)

    def test_recovery_requires_bootstrap_authorization_and_emergency_disable(self):
        self.create_legacy_ledger(self.database, 3)
        original = self.database.read_bytes()
        self.assert_startup_code("LEDGER_SCHEMA_MISMATCH")
        self.assertEqual(self.database.read_bytes(), original)

        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE control SET disabled=0 WHERE id=1")
        original = self.database.read_bytes()
        self.assert_startup_code("LEDGER_RECOVERY_PREREQUISITE_FAILED")
        self.assertEqual(self.database.read_bytes(), original)
        self.assertFalse((self.directory / RECOVERY_BACKUP).exists())

    def test_marker_prevents_migration_of_existing_older_database(self):
        self.create_legacy_ledger(self.database, 4)
        (self.directory / ".usage-ledger-initialized").write_text("schema-validated\n")
        original = self.database.read_bytes()
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        self.assert_startup_code("LEDGER_SCHEMA_MISMATCH")
        self.assertEqual(self.database.read_bytes(), original)
        self.assertEqual(UsageLedger(self.database).status()["disabled"], True)

    def test_failed_recovery_leaves_original_ledger_unchanged_and_recoverable(self):
        self.create_legacy_ledger(self.database, 3)
        original = self.database.read_bytes()
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        from scripts.container_start import _run_admin, fail

        def fail_late(path, command, **kwargs):
            if path.name == RECOVERY_WORK and command == "migrate-v5":
                fail("LEDGER_MIGRATION_FAILED")
            return _run_admin(path, command, **kwargs)

        output = io.StringIO()
        with patch("scripts.container_start._run_admin", side_effect=fail_late), \
                contextlib.redirect_stderr(output), self.assertRaises(SystemExit):
            prepare_ledger(self.environment)
        self.assertEqual(json.loads(output.getvalue())["code"], "LEDGER_MIGRATION_FAILED")
        self.assertEqual(self.database.read_bytes(), original)
        self.assertEqual(UsageLedger(self.database).status()["disabled"], True)
        self.assertFalse((self.directory / RECOVERY_BACKUP).exists())
        self.assertFalse((self.directory / RECOVERY_WORK).exists())

    def test_invalid_recovery_key_fails_before_creating_backup(self):
        self.create_legacy_ledger(self.database, 2)
        original = self.database.read_bytes()
        environment = dict(self.environment, LEDGER_BOOTSTRAP_ONCE="true",
                           IP_RATE_HMAC_KEY="invalid-key")
        self.assert_startup_code("IP_HMAC_KEY_FORMAT_INVALID", environment)
        self.assertEqual(self.database.read_bytes(), original)
        self.assertFalse((self.directory / RECOVERY_BACKUP).exists())

    def test_recovery_refuses_unresolved_sqlite_sidecars(self):
        self.create_legacy_ledger(self.database, 2)
        original = self.database.read_bytes()
        (self.directory / "usage.sqlite3-wal").write_bytes(b"ambiguous sidecar")
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        self.assert_startup_code("LEDGER_RECOVERY_ARTIFACTS_PRESENT")
        self.assertEqual(self.database.read_bytes(), original)
        self.assertFalse((self.directory / RECOVERY_BACKUP).exists())

    def test_existing_schema_six_starts_without_changing_database(self):
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        prepare_ledger(self.environment)
        original = self.database.read_bytes()
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "false"
        self.assertTrue(prepare_ledger(self.environment)["disabled"])
        self.assertEqual(self.database.read_bytes(), original)

    def test_unsupported_version_and_corruption_fail_closed(self):
        self.create_legacy_ledger(self.database, 1)
        with sqlite3.connect(self.database) as db:
            db.execute("PRAGMA user_version=99")
        original = self.database.read_bytes()
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "true"
        self.assert_startup_code("LEDGER_VALIDATION_FAILED")
        self.assertEqual(self.database.read_bytes(), original)

        self.database.unlink()
        self.database.write_bytes(b"not a sqlite database")
        original = self.database.read_bytes()
        self.assert_startup_code("LEDGER_VALIDATION_FAILED")
        self.assertEqual(self.database.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
