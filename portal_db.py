"""Shared SQLite connection helper for the portal.

Every connection waits up to 30 seconds for a lock, enables WAL so readers
do not block writers, and closes at the end of a `with` block.
"""
from __future__ import annotations

import os
import sqlite3

SQLITE_TIMEOUT_SECONDS = 30.0
SQLITE_BUSY_TIMEOUT_MS = 30000


class PortalConnection(sqlite3.Connection):
    """sqlite3.Connection that also closes at the end of a `with` block."""

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            if exc_type is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.close()
        return False


def configure_sqlite_connection(conn):
    """Apply lock-wait and WAL settings on an open connection."""
    conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def connect_db(db_file, timeout=SQLITE_TIMEOUT_SECONDS, row_factory=True):
    """Open a SQLite connection configured for concurrent portal traffic."""
    conn = sqlite3.connect(
        db_file,
        timeout=timeout,
        factory=PortalConnection,
    )
    configure_sqlite_connection(conn)
    if row_factory:
        conn.row_factory = sqlite3.Row
    return conn


def sqlite_sidecar_paths(db_file):
    return (db_file, f"{db_file}-wal", f"{db_file}-shm")


def remove_sqlite_files(db_file):
    """Delete a SQLite database and its WAL sidecar files, if present."""
    for path in sqlite_sidecar_paths(db_file):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
