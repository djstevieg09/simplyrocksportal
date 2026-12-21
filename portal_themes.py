"""Persisted portal themes, crest storage, and follow/unfollow theme rules."""
from __future__ import annotations

import sqlite3

from portal_db import connect_db
from portal_settings import get_admin_overlay_settings
from seasonal_themes import overlay_payload, seasonal_catalog, seasonal_palette
from team_themes import club_theme_catalog, default_palette, light_palette, lookup_palette


def table_columns(cursor, table_name):
    cursor.execute(f"PRAGMA table_info({table_name})")
    return {row[1] for row in cursor.fetchall()}


def add_column_if_missing(cursor, table_name, column_name, column_decl):
    if column_name not in table_columns(cursor, table_name):
        cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_decl}")
        return True
    return False


def default_crest_url(team_id):
    try:
        return f"https://crests.football-data.org/{int(team_id)}.png"
    except (TypeError, ValueError):
        return ""


def migrate_theme_schema(conn):
    """Idempotent theme/crest migrations. Safe on existing production DBs."""
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sports_team_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            team_id INTEGER NOT NULL,
            team_name TEXT NOT NULL,
            league TEXT NOT NULL,
            next_fixture_json TEXT DEFAULT NULL,
            next_channel TEXT DEFAULT NULL,
            fixture_updated_at DATETIME DEFAULT NULL,
            crest_url TEXT DEFAULT NULL,
            UNIQUE(username, team_id)
        )
        """
    )
    add_column_if_missing(cursor, "sports_team_subscriptions", "crest_url", "TEXT")
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS user_theme_preferences (
            username TEXT PRIMARY KEY,
            theme_mode TEXT NOT NULL DEFAULT 'default',
            theme_team_id INTEGER,
            theme_team_name TEXT,
            theme_seasonal_id TEXT,
            overlay_mode TEXT NOT NULL DEFAULT 'off',
            overlay_season TEXT,
            overlay_explicit INTEGER NOT NULL DEFAULT 0,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    add_column_if_missing(cursor, "user_theme_preferences", "theme_mode", "TEXT NOT NULL DEFAULT 'default'")
    add_column_if_missing(cursor, "user_theme_preferences", "theme_team_id", "INTEGER")
    add_column_if_missing(cursor, "user_theme_preferences", "theme_team_name", "TEXT")
    add_column_if_missing(cursor, "user_theme_preferences", "theme_seasonal_id", "TEXT")
    add_column_if_missing(cursor, "user_theme_preferences", "overlay_mode", "TEXT NOT NULL DEFAULT 'off'")
    add_column_if_missing(cursor, "user_theme_preferences", "overlay_season", "TEXT")
    add_column_if_missing(cursor, "user_theme_preferences", "overlay_explicit", "INTEGER NOT NULL DEFAULT 0")
    add_column_if_missing(cursor, "user_theme_preferences", "updated_at", "DATETIME DEFAULT CURRENT_TIMESTAMP")
    conn.commit()


def _connect(db_file):
    return connect_db(db_file)


def _row_value(row, key, default=None):
    try:
        if key in row.keys():
            value = row[key]
            return default if value is None else value
    except Exception:
        pass
    return default


def list_followed_teams(db_file, username):
    rows = []
    try:
        with _connect(db_file) as conn:
            try:
                rows = conn.execute(
                    """
                    SELECT team_id, team_name, league, crest_url
                    FROM sports_team_subscriptions
                    WHERE username = ?
                    ORDER BY team_name
                    """,
                    (username,),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = conn.execute(
                    """
                    SELECT team_id, team_name, league
                    FROM sports_team_subscriptions
                    WHERE username = ?
                    ORDER BY team_name
                    """,
                    (username,),
                ).fetchall()
    except sqlite3.OperationalError:
        return []
    teams = []
    for row in rows:
        crest = _row_value(row, "crest_url") or default_crest_url(row["team_id"])
        palette = lookup_palette(row["team_id"], row["team_name"])
        teams.append({
            "team_id": row["team_id"],
            "team_name": row["team_name"],
            "league": row["league"],
            "crest_url": crest,
            "palette": palette,
        })
    return teams


def get_theme_preference(db_file, username):
    empty = {
        "theme_mode": "default",
        "theme_team_id": None,
        "theme_team_name": None,
        "theme_seasonal_id": None,
        "overlay_mode": "off",
        "overlay_season": None,
        "overlay_explicit": False,
    }
    row = None
    try:
        with _connect(db_file) as conn:
            try:
                row = conn.execute(
                    """
                    SELECT theme_mode, theme_team_id, theme_team_name, theme_seasonal_id,
                           overlay_mode, overlay_season, overlay_explicit
                    FROM user_theme_preferences
                    WHERE LOWER(username) = LOWER(?)
                    """,
                    (username,),
                ).fetchone()
            except sqlite3.OperationalError:
                row = conn.execute(
                    """
                    SELECT *
                    FROM user_theme_preferences
                    WHERE LOWER(username) = LOWER(?)
                    """,
                    (username,),
                ).fetchone()
    except sqlite3.OperationalError:
        return empty
    if not row:
        return empty
    mode = (_row_value(row, "theme_mode", "default") or "default").strip().lower()
    if mode not in ("default", "light", "team", "seasonal"):
        mode = "default"
    overlay_mode = (_row_value(row, "overlay_mode", "off") or "off").strip().lower()
    if overlay_mode not in ("off", "auto", "manual"):
        overlay_mode = "off"
    overlay_explicit = bool(_row_value(row, "overlay_explicit", False))
    return {
        "theme_mode": mode,
        "theme_team_id": _row_value(row, "theme_team_id"),
        "theme_team_name": _row_value(row, "theme_team_name"),
        "theme_seasonal_id": _row_value(row, "theme_seasonal_id"),
        "overlay_mode": overlay_mode,
        "overlay_season": _row_value(row, "overlay_season"),
        "overlay_explicit": overlay_explicit,
    }


def save_theme_preference(
    db_file,
    username,
    theme_mode=None,
    theme_team_id=None,
    theme_team_name=None,
    theme_seasonal_id=None,
    overlay_mode=None,
    overlay_season=None,
    overlay_explicit=None,
    keep_overlay=True,
):
    current = get_theme_preference(db_file, username)
    mode = (theme_mode if theme_mode is not None else current["theme_mode"] or "default")
    mode = str(mode).strip().lower()
    team_id = current["theme_team_id"]
    team_name = current["theme_team_name"]
    seasonal_id = current["theme_seasonal_id"]
    next_overlay_mode = current["overlay_mode"] if keep_overlay else "off"
    next_overlay_season = current["overlay_season"] if keep_overlay else None
    next_overlay_explicit = bool(current.get("overlay_explicit")) if keep_overlay else False

    if overlay_mode is not None:
        next_overlay_mode = str(overlay_mode).strip().lower()
        if next_overlay_mode == "inherit":
            next_overlay_mode = current["overlay_mode"] or "off"
            next_overlay_explicit = False
        elif next_overlay_mode not in ("off", "auto", "manual"):
            next_overlay_mode = "off"
            next_overlay_explicit = True
        else:
            next_overlay_explicit = True
    if overlay_season is not None:
        next_overlay_season = (overlay_season or "").strip().lower() or None
    if overlay_explicit is not None:
        next_overlay_explicit = bool(overlay_explicit)

    if mode == "team":
        if theme_team_id not in (None, "", 0, "0"):
            try:
                team_id = int(theme_team_id)
            except (TypeError, ValueError):
                team_id = None
        if theme_team_name:
            team_name = str(theme_team_name).strip()
        if team_id is None and not team_name:
            mode = "default"
        seasonal_id = None
    elif mode == "seasonal":
        seasonal_id = (theme_seasonal_id or seasonal_id or "").strip().lower() or None
        if not seasonal_palette(seasonal_id):
            mode = "default"
            seasonal_id = None
        team_id = None
        team_name = None
    elif mode == "light":
        team_id = None
        team_name = None
        seasonal_id = None
    else:
        mode = "default"
        team_id = None
        team_name = None
        seasonal_id = None

    with _connect(db_file) as conn:
        conn.execute(
            """
            INSERT INTO user_theme_preferences (
                username, theme_mode, theme_team_id, theme_team_name,
                theme_seasonal_id, overlay_mode, overlay_season, overlay_explicit, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(username) DO UPDATE SET
                theme_mode = excluded.theme_mode,
                theme_team_id = excluded.theme_team_id,
                theme_team_name = excluded.theme_team_name,
                theme_seasonal_id = excluded.theme_seasonal_id,
                overlay_mode = excluded.overlay_mode,
                overlay_season = excluded.overlay_season,
                overlay_explicit = excluded.overlay_explicit,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                username,
                mode,
                team_id,
                team_name,
                seasonal_id,
                next_overlay_mode,
                next_overlay_season,
                1 if next_overlay_explicit else 0,
            ),
        )
        conn.commit()
    return get_theme_preference(db_file, username)


def resolve_theme_payload(db_file, username, prompt=False, prompt_reason=None):
    followed = list_followed_teams(db_file, username)
    pref = get_theme_preference(db_file, username)
    catalog = club_theme_catalog()

    mode = pref["theme_mode"]
    team_id = pref["theme_team_id"]
    team_name = pref["theme_team_name"]
    seasonal_id = pref["theme_seasonal_id"]
    palette = default_palette()
    crest_url = ""
    theme_name = "Default"
    show_crest = False

    if mode == "team" and (team_id is not None or team_name):
        followed_match = None
        if team_id is not None:
            followed_match = next(
                (team for team in followed if int(team["team_id"]) == int(team_id)),
                None,
            )
        palette = lookup_palette(team_id, team_name or (followed_match or {}).get("team_name"))
        theme_name = palette.get("name") or (followed_match or {}).get("team_name") or team_name or "Club"
        crest_url = (followed_match or {}).get("crest_url") or default_crest_url(team_id or palette.get("team_id"))
        show_crest = bool(crest_url)
        if team_id is None:
            team_id = palette.get("team_id")
    elif mode == "seasonal" and seasonal_palette(seasonal_id):
        palette = seasonal_palette(seasonal_id)
        theme_name = palette.get("name") or "Seasonal"
        crest_url = ""
        show_crest = False
        team_id = None
    elif mode == "light":
        palette = light_palette()
        theme_name = "Light"
        crest_url = ""
        show_crest = False
        team_id = None
    else:
        mode = "default"
        team_id = None
        palette = default_palette()
        crest_url = ""
        theme_name = "Default"

    admin_overlay = get_admin_overlay_settings(db_file)
    overlay_explicit = bool(pref.get("overlay_explicit"))
    if overlay_explicit:
        overlay = overlay_payload(pref["overlay_mode"], pref["overlay_season"])
        overlay_source = "user"
    else:
        overlay = overlay_payload(admin_overlay["overlay_mode"], admin_overlay.get("overlay_season"))
        overlay_source = "admin"
    # Overlays layer on club, default, and light themes. Standalone seasonal already has the look.
    overlay_available = mode in ("team", "default", "light")
    overlay_enabled = overlay_available and overlay["overlay_active"]

    options = [{
        "theme_mode": "default",
        "theme_team_id": None,
        "team_name": "Default theme",
        "crest_url": "",
        "palette": default_palette(),
    }]
    for team in followed:
        options.append({
            "theme_mode": "team",
            "theme_team_id": team["team_id"],
            "team_name": team["team_name"],
            "crest_url": team["crest_url"],
            "palette": team["palette"],
        })

    return {
        "theme_mode": mode,
        "theme_team_id": team_id,
        "theme_team_name": team_name,
        "theme_seasonal_id": seasonal_id if mode == "seasonal" else None,
        "theme_name": theme_name,
        "crest_url": crest_url,
        "show_crest": show_crest,
        "palette": palette,
        "followed_teams": followed,
        "club_catalog": catalog,
        "seasonal_catalog": seasonal_catalog(),
        "options": options,
        "prompt": bool(prompt),
        "prompt_title": "Which team would you like for your portal theme?",
        "prompt_reason": prompt_reason,
        "default_palette": default_palette(),
        "overlay_mode": overlay["overlay_mode"] if overlay_explicit else "inherit",
        "overlay_season": overlay["overlay_season"],
        "overlay_active": overlay["overlay_active"] if overlay_enabled else None,
        "overlay_name": overlay["overlay_name"] if overlay_enabled else None,
        "auto_season": overlay["auto_season"],
        "overlay_available": overlay_available,
        "overlay_explicit": overlay_explicit,
        "overlay_source": overlay_source,
        "overlay_inherited": not overlay_explicit,
        "admin_overlay_mode": admin_overlay["overlay_mode"],
        "admin_overlay_season": admin_overlay.get("overlay_season"),
        "admin_overlay_name": admin_overlay.get("overlay_name"),
        "user_overlay_mode": pref["overlay_mode"],
        "light_palette": light_palette(),
    }


def set_user_theme(db_file, username, payload):
    payload = payload or {}
    current = get_theme_preference(db_file, username)
    mode = payload.get("theme_mode", current["theme_mode"])
    mode = (mode or "default").strip().lower()

    if mode == "team":
        team_id = payload.get("theme_team_id", current["theme_team_id"])
        team_name = payload.get("theme_team_name", current["theme_team_name"])
        if team_id in (None, "", 0, "0") and not team_name:
            return None, "Choose a football team theme."
        palette = lookup_palette(team_id, team_name)
        resolved_id = team_id if team_id not in (None, "") else palette.get("team_id")
        resolved_name = palette.get("name") or team_name
        save_theme_preference(
            db_file,
            username,
            theme_mode="team",
            theme_team_id=resolved_id,
            theme_team_name=resolved_name,
            overlay_mode=payload.get("overlay_mode"),
            overlay_season=payload.get("overlay_season"),
        )
    elif mode == "seasonal":
        seasonal_id = payload.get("theme_seasonal_id") or payload.get("seasonal_id")
        if not seasonal_palette(seasonal_id):
            return None, "Choose a seasonal theme."
        save_theme_preference(
            db_file,
            username,
            theme_mode="seasonal",
            theme_seasonal_id=seasonal_id,
            overlay_mode=payload.get("overlay_mode"),
            overlay_season=payload.get("overlay_season"),
        )
    elif mode == "light":
        save_theme_preference(
            db_file,
            username,
            theme_mode="light",
            overlay_mode=payload.get("overlay_mode") if "overlay_mode" in payload else None,
            overlay_season=payload.get("overlay_season") if "overlay_season" in payload else None,
        )
    elif mode == "default":
        save_theme_preference(
            db_file,
            username,
            theme_mode="default",
            overlay_mode=payload.get("overlay_mode") if "overlay_mode" in payload else None,
            overlay_season=payload.get("overlay_season") if "overlay_season" in payload else None,
        )
    elif any(key in payload for key in ("overlay_mode", "overlay_season")):
        save_theme_preference(
            db_file,
            username,
            overlay_mode=payload.get("overlay_mode"),
            overlay_season=payload.get("overlay_season"),
        )
    else:
        return None, "Choose Default, Light, a football team, or a seasonal theme."

    if "overlay_mode" in payload or "overlay_season" in payload:
        save_theme_preference(
            db_file,
            username,
            overlay_mode=payload.get("overlay_mode"),
            overlay_season=payload.get("overlay_season"),
        )
    return resolve_theme_payload(db_file, username), None


def apply_subscribe_theme(db_file, username, team_id, team_name=None):
    followed = list_followed_teams(db_file, username)
    if len(followed) <= 1:
        chosen = followed[0] if followed else {"team_id": team_id, "team_name": team_name}
        save_theme_preference(
            db_file,
            username,
            theme_mode="team",
            theme_team_id=chosen.get("team_id") or team_id,
            theme_team_name=chosen.get("team_name") or team_name,
        )
        payload = resolve_theme_payload(db_file, username, prompt=False)
        payload["auto_applied"] = True
        return payload
    payload = resolve_theme_payload(
        db_file,
        username,
        prompt=True,
        prompt_reason="multi_follow",
    )
    payload["auto_applied"] = False
    return payload


def apply_unsubscribe_theme(db_file, username, unfollowed_team_id):
    pref = get_theme_preference(db_file, username)
    followed = list_followed_teams(db_file, username)
    active_was_removed = (
        pref["theme_mode"] == "team"
        and pref["theme_team_id"] is not None
        and int(pref["theme_team_id"]) == int(unfollowed_team_id)
    )
    if not active_was_removed:
        payload = resolve_theme_payload(db_file, username, prompt=False)
        payload["auto_applied"] = False
        return payload

    if len(followed) == 0:
        save_theme_preference(db_file, username, theme_mode="default")
        payload = resolve_theme_payload(db_file, username, prompt=False)
        payload["auto_applied"] = True
        return payload
    if len(followed) == 1:
        save_theme_preference(
            db_file,
            username,
            theme_mode="team",
            theme_team_id=followed[0]["team_id"],
            theme_team_name=followed[0]["team_name"],
        )
        payload = resolve_theme_payload(db_file, username, prompt=False)
        payload["auto_applied"] = True
        return payload

    payload = resolve_theme_payload(
        db_file,
        username,
        prompt=True,
        prompt_reason="unfollow_active",
    )
    payload["auto_applied"] = False
    return payload


def store_crest_url(db_file, username, team_id, crest_url):
    crest = (crest_url or "").strip() or default_crest_url(team_id)
    if not crest:
        return
    with _connect(db_file) as conn:
        conn.execute(
            """
            UPDATE sports_team_subscriptions
            SET crest_url = ?
            WHERE username = ? AND team_id = ?
            """,
            (crest, username, team_id),
        )
        conn.commit()


def backfill_missing_crests(db_file, username=None):
    with _connect(db_file) as conn:
        if username:
            rows = conn.execute(
                """
                SELECT username, team_id, crest_url
                FROM sports_team_subscriptions
                WHERE username = ? AND (crest_url IS NULL OR crest_url = '')
                """,
                (username,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT username, team_id, crest_url
                FROM sports_team_subscriptions
                WHERE crest_url IS NULL OR crest_url = ''
                """
            ).fetchall()
        for row in rows:
            crest = default_crest_url(row["team_id"])
            if crest:
                conn.execute(
                    """
                    UPDATE sports_team_subscriptions
                    SET crest_url = ?
                    WHERE username = ? AND team_id = ?
                    """,
                    (crest, row["username"], row["team_id"]),
                )
        conn.commit()


def update_team_crest_from_match(db_file, team_id, crest_url):
    crest = (crest_url or "").strip()
    if not crest:
        return
    with _connect(db_file) as conn:
        conn.execute(
            """
            UPDATE sports_team_subscriptions
            SET crest_url = ?
            WHERE team_id = ? AND (crest_url IS NULL OR crest_url = '')
            """,
            (crest, team_id),
        )
        conn.commit()
