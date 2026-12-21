"""Site-wide portal settings stored in SQLite.

Used for the admin seasonal overlay default and the live service status pill.
Migrations are idempotent and safe on an existing production database.
"""
from __future__ import annotations

import sqlite3

from seasonal_themes import SEASONAL_BY_ID, overlay_payload, resolve_uk_season

SERVICE_STATUSES = {
    "green": {
        "status": "green",
        "label": "All Systems Operational",
        "short_label": "Operational",
    },
    "amber": {
        "status": "amber",
        "label": "Minor Issues",
        "short_label": "Minor Issues",
    },
    "red": {
        "status": "red",
        "label": "Outage / Maintenance",
        "short_label": "Outage",
    },
}

OVERLAY_MODES = ("off", "auto", "manual")


def _connect(db_file):
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    return conn


def migrate_portal_settings(conn):
    """Create portal_settings and seed defaults without overwriting live values."""
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS portal_settings (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    defaults = {
        "seasonal_overlay_mode": "off",
        "seasonal_overlay_season": "",
        "service_status": "green",
        "service_status_note": "",
    }
    for key, value in defaults.items():
        cursor.execute(
            """
            INSERT OR IGNORE INTO portal_settings (key, value, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            """,
            (key, value),
        )
    conn.commit()


def _get_setting(conn, key, default=""):
    row = conn.execute(
        "SELECT value FROM portal_settings WHERE key = ?",
        (key,),
    ).fetchone()
    if not row or row["value"] is None:
        return default
    return row["value"]


def _set_setting(conn, key, value):
    conn.execute(
        """
        INSERT INTO portal_settings (key, value, updated_at)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = CURRENT_TIMESTAMP
        """,
        (key, value),
    )


def get_admin_overlay_settings(db_file):
    with _connect(db_file) as conn:
        migrate_portal_settings(conn)
        mode = (_get_setting(conn, "seasonal_overlay_mode", "off") or "off").strip().lower()
        season = (_get_setting(conn, "seasonal_overlay_season", "") or "").strip().lower()
    if mode not in OVERLAY_MODES:
        mode = "off"
    if season and season not in SEASONAL_BY_ID:
        season = ""
    payload = overlay_payload(mode, season or None)
    payload["source"] = "admin"
    return payload


def set_admin_overlay_settings(db_file, overlay_mode, overlay_season=None):
    mode = (overlay_mode or "off").strip().lower()
    if mode not in OVERLAY_MODES:
        return None, "Choose Off, Auto UK dates, or a seasonal overlay."
    season = (overlay_season or "").strip().lower() or None
    if mode == "manual":
        if not season or season not in SEASONAL_BY_ID:
            return None, "Choose one of the UK seasonal overlays."
    else:
        season = None
    with _connect(db_file) as conn:
        migrate_portal_settings(conn)
        _set_setting(conn, "seasonal_overlay_mode", mode)
        _set_setting(conn, "seasonal_overlay_season", season or "")
        conn.commit()
    return get_admin_overlay_settings(db_file), None


def get_service_status(db_file):
    with _connect(db_file) as conn:
        migrate_portal_settings(conn)
        status = (_get_setting(conn, "service_status", "green") or "green").strip().lower()
        note = (_get_setting(conn, "service_status_note", "") or "").strip()
    if status not in SERVICE_STATUSES:
        status = "green"
    meta = SERVICE_STATUSES[status]
    return {
        "status": status,
        "label": meta["label"],
        "short_label": meta["short_label"],
        "note": note,
        "show_note": bool(note) and status in ("amber", "red"),
    }


def set_service_status(db_file, status, note=None):
    value = (status or "green").strip().lower()
    if value not in SERVICE_STATUSES:
        return None, "Choose green, amber, or red."
    clean_note = (note or "").strip()
    if len(clean_note) > 240:
        clean_note = clean_note[:240]
    with _connect(db_file) as conn:
        migrate_portal_settings(conn)
        _set_setting(conn, "service_status", value)
        _set_setting(conn, "service_status_note", clean_note)
        conn.commit()
    return get_service_status(db_file), None


def admin_portal_controls(db_file):
    overlay = get_admin_overlay_settings(db_file)
    return {
        "overlay": overlay,
        "service_status": get_service_status(db_file),
        "auto_season": resolve_uk_season(),
        "seasonal_ids": list(SEASONAL_BY_ID.keys()),
    }
