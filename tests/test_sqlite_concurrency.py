"""Regression coverage for SQLite lock contention on concurrent portal traffic."""
import os
import sqlite3
import tempfile
import threading
import unittest

TEST_DB = os.path.join(tempfile.gettempdir(), "simplyrocks_concurrency_test.db")
os.environ.setdefault("PORTAL_DB_FILE", TEST_DB)

from portal_db import connect_db, remove_sqlite_files  # noqa: E402
from portal_settings import (  # noqa: E402
    get_admin_overlay_settings,
    get_service_status,
    migrate_portal_settings,
    set_service_status,
)
from portal_themes import (  # noqa: E402
    migrate_theme_schema,
    resolve_theme_payload,
    save_theme_preference,
)
import appy  # noqa: E402,F401
from portal_core import DB_FILE, init_db  # noqa: E402

TEST_DB = DB_FILE


def _table_names(db_file):
    conn = sqlite3.connect(db_file)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        return [row[0] for row in rows]
    finally:
        conn.close()


def _settings_snapshot(db_file):
    conn = sqlite3.connect(db_file)
    try:
        return conn.execute(
            "SELECT key, value, updated_at FROM portal_settings ORDER BY key"
        ).fetchall()
    finally:
        conn.close()


class SqliteConcurrencyTests(unittest.TestCase):
    def setUp(self):
        remove_sqlite_files(TEST_DB)
        init_db()

    def tearDown(self):
        remove_sqlite_files(TEST_DB)

    def test_connect_db_sets_timeout_wal_and_busy_timeout(self):
        with connect_db(TEST_DB) as conn:
            busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
            synchronous = conn.execute("PRAGMA synchronous").fetchone()[0]
        self.assertEqual(int(busy), 30000)
        self.assertEqual(str(journal).lower(), "wal")
        self.assertEqual(int(synchronous), 1)  # NORMAL

    def test_read_helpers_do_not_write_or_migrate(self):
        empty_db = os.path.join(tempfile.gettempdir(), "simplyrocks_empty_read.db")
        remove_sqlite_files(empty_db)
        sqlite3.connect(empty_db).close()
        try:
            overlay = get_admin_overlay_settings(empty_db)
            status = get_service_status(empty_db)
            theme = resolve_theme_payload(empty_db, "reader")
            self.assertEqual(overlay["overlay_mode"], "off")
            self.assertEqual(status["status"], "green")
            self.assertEqual(theme["theme_mode"], "default")
            self.assertEqual(_table_names(empty_db), [])
        finally:
            remove_sqlite_files(empty_db)

        before = _settings_snapshot(TEST_DB)
        resolve_theme_payload(TEST_DB, "upgrade_tester")
        get_admin_overlay_settings(TEST_DB)
        get_service_status(TEST_DB)
        after = _settings_snapshot(TEST_DB)
        self.assertEqual(before, after)

    def test_concurrent_reads_and_writes_do_not_lock(self):
        errors = []
        stop = threading.Event()

        def reader():
            try:
                while not stop.is_set():
                    resolve_theme_payload(TEST_DB, "concurrent_user")
                    get_admin_overlay_settings(TEST_DB)
                    get_service_status(TEST_DB)
            except Exception as exc:
                errors.append(exc)

        def writer():
            try:
                for index in range(40):
                    set_service_status(
                        TEST_DB,
                        "amber" if index % 2 else "green",
                        f"concurrency note {index}",
                    )
                    save_theme_preference(
                        TEST_DB,
                        "concurrent_user",
                        theme_mode="light" if index % 2 else "default",
                    )
                    with connect_db(TEST_DB) as conn:
                        conn.execute(
                            """
                            INSERT INTO portal_users (username, password, expiry_date, expiry_timestamp)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(username) DO UPDATE SET
                                expiry_timestamp = excluded.expiry_timestamp
                            """,
                            ("concurrent_user", "x", "Unlimited", index),
                        )
                        conn.commit()
            except Exception as exc:
                errors.append(exc)

        readers = [threading.Thread(target=reader) for _ in range(6)]
        writers = [threading.Thread(target=writer) for _ in range(3)]
        for thread in readers + writers:
            thread.start()
        for thread in writers:
            thread.join(timeout=30)
        stop.set()
        for thread in readers:
            thread.join(timeout=10)

        locked = [
            exc for exc in errors
            if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()
        ]
        self.assertEqual(locked, [], f"database is locked during concurrent access: {errors}")
        self.assertEqual(errors, [], f"concurrent access failed: {errors}")
        self.assertTrue(all(not thread.is_alive() for thread in writers + readers))

        status = get_service_status(TEST_DB)
        self.assertIn(status["status"], ("green", "amber"))
        theme = resolve_theme_payload(TEST_DB, "concurrent_user")
        self.assertIn(theme["theme_mode"], ("default", "light"))


if __name__ == "__main__":
    unittest.main()
