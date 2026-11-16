import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.container_start import prepare_ledger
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
        with self.assertRaises(SystemExit):
            prepare_ledger(self.environment)
        self.assertFalse(self.database.exists())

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
        with self.assertRaises(SystemExit):
            prepare_ledger(self.environment)
        self.assertFalse(self.database.exists())

    def test_initialization_flag_must_be_exact(self):
        self.environment["LEDGER_BOOTSTRAP_ONCE"] = "True"
        with self.assertRaises(SystemExit):
            prepare_ledger(self.environment)
        self.assertFalse(self.database.exists())


if __name__ == "__main__":
    unittest.main()
