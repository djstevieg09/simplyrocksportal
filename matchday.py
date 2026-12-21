"""Matchday detection for followed football teams.

A followed team is on matchday when a cached fixture falls on today's
Europe/London calendar date. Channel names come from the existing fixture
cache; stream IDs are resolved from the synced live_channels table.
This module does not call EPG APIs or change channel/VOD syncs.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

from portal_db import connect_db

LONDON = ZoneInfo("Europe/London")


def london_today(when=None):
    if when is None:
        now = datetime.now(LONDON)
    elif isinstance(when, datetime):
        now = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        now = now.astimezone(LONDON)
    else:
        now = datetime.now(LONDON)
    return now.date()


def parse_fixture_london(utc_date):
    text = (utc_date or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            dt_utc = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        else:
            dt_utc = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt_utc.tzinfo is None:
                dt_utc = dt_utc.replace(tzinfo=timezone.utc)
        return dt_utc.astimezone(LONDON)
    except Exception:
        return None


def fixture_is_today(fixture, today=None):
    today = today or london_today()
    local = parse_fixture_london((fixture or {}).get("utc_date"))
    if local:
        return local.date() == today
    date_text = str((fixture or {}).get("date") or "")
    return today.isoformat() in date_text


def _parse_cached_fixtures(raw_json, fallback_channel=None):
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
    except Exception:
        return []
    fixtures = []
    if isinstance(parsed, list):
        fixtures = parsed
    elif isinstance(parsed, dict):
        item = dict(parsed)
        if fallback_channel and not item.get("channel"):
            item["channel"] = fallback_channel
        fixtures = [item]
    cleaned = []
    for item in fixtures:
        if not isinstance(item, dict):
            continue
        fixture = dict(item)
        if fallback_channel and not fixture.get("channel"):
            fixture["channel"] = fallback_channel
        cleaned.append(fixture)
    return cleaned


def lookup_channel_record(db_file, channel_name):
    name = (channel_name or "").strip()
    if not name:
        return None
    try:
        with connect_db(db_file) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT stream_id, name, category_id, category_name
                FROM live_channels
                WHERE LOWER(name) = LOWER(?)
                LIMIT 1
                """,
                (name,),
            ).fetchone()
            if row:
                return dict(row)
            row = conn.execute(
                """
                SELECT stream_id, name, category_id, category_name
                FROM live_channels
                WHERE LOWER(name) LIKE ?
                ORDER BY LENGTH(name) ASC
                LIMIT 1
                """,
                (f"%{name.lower()}%",),
            ).fetchone()
            return dict(row) if row else None
    except Exception:
        return None


def watch_url(channel_name=None, stream_id=None):
    params = []
    if channel_name:
        params.append("channel=" + quote(str(channel_name)))
    if stream_id:
        params.append("stream_id=" + quote(str(stream_id)))
    if not params:
        return "/ios_player"
    return "/ios_player?" + "&".join(params)


def _decorate_fixture(db_file, fixture, team):
    local = parse_fixture_london(fixture.get("utc_date"))
    channel = fixture.get("channel") or team.get("next_channel")
    record = lookup_channel_record(db_file, channel) if channel else None
    stream_id = (record or {}).get("stream_id")
    channel_name = (record or {}).get("name") or channel
    kickoff = local.strftime("%H:%M") if local else (fixture.get("time") or "")
    date_label = local.strftime("%A %d %B") if local else (fixture.get("date") or "Today")
    return {
        "team_id": team.get("team_id"),
        "team_name": team.get("team_name"),
        "league": team.get("league"),
        "crest_url": team.get("crest_url"),
        "home": fixture.get("home"),
        "away": fixture.get("away"),
        "home_id": fixture.get("home_id"),
        "away_id": fixture.get("away_id"),
        "home_crest": fixture.get("home_crest"),
        "away_crest": fixture.get("away_crest"),
        "competition": fixture.get("competition"),
        "utc_date": fixture.get("utc_date"),
        "date": date_label,
        "time": kickoff,
        "channel": channel_name,
        "stream_id": stream_id,
        "watch_url": watch_url(channel_name, stream_id),
        "fixture_label": f"{fixture.get('home') or 'Home'} vs {fixture.get('away') or 'Away'}",
    }


def get_matchday_fixtures(db_file, username, when=None):
    today = london_today(when)
    matches = []
    seen = set()
    try:
        with connect_db(db_file) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT team_id, team_name, league, next_fixture_json, next_channel, crest_url
                FROM sports_team_subscriptions
                WHERE username = ?
                """,
                (username,),
            ).fetchall()
    except Exception:
        return []

    for row in rows:
        team = dict(row)
        fixtures = _parse_cached_fixtures(row["next_fixture_json"], row["next_channel"])
        for fixture in fixtures:
            if not fixture_is_today(fixture, today):
                continue
            key = (
                fixture.get("utc_date"),
                fixture.get("home"),
                fixture.get("away"),
            )
            if key in seen:
                continue
            seen.add(key)
            matches.append(_decorate_fixture(db_file, fixture, team))

    matches.sort(key=lambda item: item.get("utc_date") or "")
    return matches


def get_primary_matchday(db_file, username, when=None):
    matches = get_matchday_fixtures(db_file, username, when=when)
    return matches[0] if matches else None
