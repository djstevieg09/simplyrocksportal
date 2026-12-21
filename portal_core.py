"""Shared core of the SimplyRocks / Nags Head portal.

Holds the Flask app, configuration (panel URLs, prices, keys), database
setup, shared helpers (Telegram, wallet, panel API, sync jobs) and the
background threads. The page routes live in the routes_*.py modules, which
appy.py imports to register them on this app.
"""
import os
import re
import time
import random
import string
import secrets
import json
import base64
import urllib.parse
import sqlite3
from datetime import datetime, timedelta
from queue import Queue
from threading import Thread

from portal_db import connect_db

import requests
from flask import Flask, render_template, request, jsonify, session, redirect, url_for, Response, stream_with_context, send_from_directory
from werkzeug.security import generate_password_hash, check_password_hash
from cryptography.fernet import Fernet, InvalidToken
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont

# --- 1. INITIALISE MAIN FLASK APP INSTANCE ---
app = Flask(__name__)
app.secret_key = os.environ.get('FLASK_SECRET_KEY', 'simplyrocks_secure_master_portal_key_string_09')
if app.secret_key == 'simplyrocks_secure_master_portal_key_string_09':
    print("SECURITY WARNING: FLASK_SECRET_KEY env var is not set. Using the built-in "
          "fallback key. Anyone who has read access to this source "
          "code can forge session cookies. Set FLASK_SECRET_KEY to a long random "
          "string in your Render environment variables.", flush=True)

# Keep users logged in for 30 days - sessions survive browser restarts,
# phone reboots, and app switches. Without this, Flask uses a browser-session
# cookie that expires the moment the browser closes, forcing re-login every time.
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = True

# --- 2. GLOBAL SYSTEM CONFIGURATION & PATHS ---
DEFAULT_DNS = "http://simplyrocks.org:80"
FOOTBALL_API_KEY = os.environ.get('FOOTBALL_API_KEY')

DB_FILE = os.environ.get("PORTAL_DB_FILE", "/data/database.db")

# --- 3. QUEUE STORAGE CONFIGURATIONS ---
NOTIFICATION_QUEUE = Queue()

# --- MASTER RESELLER CONFIG ---
RESELLER_PANEL_URL = "http://theservice.rocks"

# Many Xtream panels reject requests that don't look like they're coming
# from a real player app (TiviMate, VLC, IPTV Smarters, etc.) as a basic
# anti-scraping measure. A plain Python request's default User-Agent gets
# silently blocked by some panels, so every Xtream API call this app makes
# (bulk syncs AND live per-user login checks) identifies as a generic
# mobile player app instead.
XTREAM_USER_AGENT = (
    'Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 '
    '(KHTML, like Gecko) TiviMate/4.7.0 Chrome/108.0.0.0 Mobile Safari/537.36'
)
RESELLER_USERNAME = os.environ.get('RESELLER_USER')
RESELLER_PASSWORD = os.environ.get('RESELLER_PASS')

# --- TELEGRAM BOT CONFIG ---
TELEGRAM_BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN')
TELEGRAM_CHAT_ID = os.environ.get('TELEGRAM_CHAT_ID')

# Xtream default password for sync
XTREAM_DEFAULT_PASSWORD = os.environ.get('XTREAM_DEFAULT_PASSWORD', '')

# --- SPOTIFY PASSWORD ENCRYPTION ---
# Spotify account passwords need to be retrievable (you have to actually log
# into the customer's Spotify account), so they can't be one-way hashed like
# portal login passwords. Instead they're encrypted at rest with a key that
# only your server knows, so they're not sitting in the database - or your
# admin panel - as plain readable text.
#
# Generate a key once with:
#   python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# then set it as the SPOTIFY_ENCRYPTION_KEY environment variable. Do NOT
# change this value later or existing encrypted passwords won't decrypt.
SPOTIFY_ENCRYPTION_KEY = os.environ.get('SPOTIFY_ENCRYPTION_KEY')
_spotify_fernet = None
if SPOTIFY_ENCRYPTION_KEY:
    try:
        _spotify_fernet = Fernet(SPOTIFY_ENCRYPTION_KEY.encode())
    except Exception as e:
        print(f"SPOTIFY_ENCRYPTION_KEY is set but invalid: {e}", flush=True)
        _spotify_fernet = None
else:
    print("SECURITY WARNING: SPOTIFY_ENCRYPTION_KEY env var is not set. Spotify "
          "passwords will be stored in PLAIN TEXT until you set this. Generate "
          "one with: python3 -c \"from cryptography.fernet import Fernet; "
          "print(Fernet.generate_key().decode())\"", flush=True)


def encrypt_spotify_password(plain_text):
    """Encrypt a Spotify password before storing it. Falls back to storing
    plain text (with a warning already printed at startup) if no key is set,
    so the app still works while you're getting the key configured."""
    if not _spotify_fernet:
        return plain_text
    return _spotify_fernet.encrypt(plain_text.encode()).decode()
FRIEND_RENEWAL_BONUS = 10.00  # GBP for referrer on renewal
NEW_FRIEND_BONUS = 25.00  # GBP for new referral line

# Same guide as above, but for an EXISTING user switching off a legacy app
# (Purple Player, Sky Q) - we don't have their real panel password stored
# anywhere retrievable, so this points them to use the same login details
# they already know, rather than injecting specific values.
LEGACY_APP_SWITCH_INSTRUCTIONS_TEMPLATE = """🔵 AVATAR IPTV
Firestick App Installation – Quick Guide
Downloader Code: 9403064
🎮 Firestick Remote Button Guide
Select → Center circle button
Back → ⬅ button
Menu → ☰ (three lines)
Home → 🏠 button


Step 1: Enable Developer Options
Press Home 🏠
Go to Settings
Select My Fire TV
Click About
Highlight Fire TV Stick
Press Select 7 times
✅ Message appears: "You are now a developer"


Step 2: Install Downloader App
Press Home 🏠
Select Find → Search
Type Downloader
Select the Downloader app (orange icon)
Press Select on Download / Get
Open Downloader once installed


Step 3: Allow Apps from Unknown Sources (Downloader)
Press Home 🏠
Go to Settings
Select My Fire TV
Click Developer Options
Select Install Unknown Apps
Choose Downloader
Turn it ON


Step 4: Allow Downloader Permissions
Open Downloader
Select Allow
Click OK


Step 5: Install Avatar App Store
In Downloader, press Select on the URL box
Enter the code:
9403064
Click Go
Wait for the download to complete
Select Install
Click Done
When prompted, select Delete
Select Delete again


Step 6: Allow Unknown Sources for Avatar App Store (blue background on icon)
Press Home 🏠
Go to Settings
Select My Fire TV
Click Developer Options
Select Install Unknown Apps
Choose App Store (blue background)
Turn it ON


Step 7: Open the App Store
Press Home 🏠
Go to Settings
Select Applications
Click Manage Installed Applications
Select App Store
Click Open


Step 8: Log In to Avatar IPTV App Store
Select Login
Enter your EXISTING username and password (the same ones you already use)
Press Select to continue
✅ Login successful.


Step 9: Download & Install TiviMate (Top Option)
Inside the Avatar IPTV App Store, locate TiviMate
Select the TOP TiviMate option
Press Select on Download / Install
Wait for installation to complete


Step 10: Open Avatar IPTV (TiviMate Branded App)
Press Home 🏠
Go to Settings
Select Applications
Click Manage Installed Applications
Find Avatar IPTV (TiviMate Branded App)
Select Open


Step 11: Add Playlist & Connect to Server
When Avatar IPTV opens, select Add Playlist
Choose Main Server
Enter your EXISTING username and password (the same ones you already use)
Click Next
Wait for channels and VOD to load
✅ Playlist successfully added.


⭐ Optional: Move Avatar IPTV to Home Screen
Press Home 🏠
Select Apps
Find Avatar IPTV
Press Menu ☰
Select Move to Front
✅ Setup Complete


🎉 Avatar IPTV is now fully installed and ready to stream on your Firestick. Your login details are exactly the same as before - nothing else has changed on your account."""


def init_db():
    """Initialise database structures and ensure schema is up to date."""
    with connect_db(DB_FILE, row_factory=False) as conn:
        cursor = conn.cursor()

        # requests table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                title TEXT NOT NULL,
                year TEXT,
                media_type TEXT,
                imdb_id TEXT,
                poster TEXT,
                status TEXT DEFAULT 'Pending',
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # payments table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                order_id TEXT NOT NULL,
                amount TEXT NOT NULL,
                status TEXT NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # referral_wallets table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS referral_wallets (
                username TEXT PRIMARY KEY,
                earned_balance REAL DEFAULT 0.0,
                spent_balance REAL DEFAULT 0.0,
                last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # channel_reports table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS channel_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                channel_name TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                issue_type TEXT NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # user_metadata table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS user_metadata (
                username TEXT PRIMARY KEY,
                expiry_date TEXT NOT NULL,
                expiry_timestamp INTEGER NOT NULL,
                alert_sent INTEGER DEFAULT 0,
                last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # vod_reports table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS vod_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                title TEXT NOT NULL,
                media_type TEXT NOT NULL,
                issue_type TEXT NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # app_reports table - issues with the player app itself (TiviMate,
        # Sky Glass, etc.) rather than a specific piece of content.
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS app_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                app_name TEXT NOT NULL,
                issue_type TEXT NOT NULL,
                issue_notes TEXT DEFAULT '',
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # portal_users table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS portal_users (
                username TEXT PRIMARY KEY,
                password TEXT NOT NULL,
                expiry_date TEXT NOT NULL,
                expiry_timestamp INTEGER NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # live_channels table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS live_channels (
                stream_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # vod_library table - a manually-maintained catalog of movies/shows
        # already available on the IPTV panel. Since there's no API access
        # to the reseller panel, this list is built by the admin (bulk
        # pasting titles) and used to flag "already available" matches
        # when someone searches to submit a request.
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS vod_library (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                normalized_title TEXT NOT NULL,
                media_type TEXT NOT NULL,
                year TEXT,
                added_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # renewal_jobs table - every line renewal (self or a referred
        # friend's line) creates a job here that the admin must manually
        # accept, since the actual line extension has to be done by hand on
        # the real IPTV reseller panel. Accepting a job adds 365 days to
        # whatever the account's expiry already was (matching how the panel
        # itself extends a renewed line), rather than 365 days from today.
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS renewal_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                renewal_type TEXT NOT NULL,
                referrer_username TEXT,
                connections TEXT,
                order_id TEXT,
                amount TEXT,
                status TEXT DEFAULT 'Pending',
                previous_expiry_date TEXT,
                new_expiry_date TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                completed_at DATETIME
            )
        ''')

        # new_line_jobs table - when a referrer pays to create a new friend
        # line, the local portal account is NOT created immediately. It
        # only gets created once the admin has actually set the real line
        # up on the IPTV panel and clicks "Accept" here - same manual
        # confirmation pattern as renewal_jobs.
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS new_line_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                referrer_username TEXT NOT NULL,
                friend_username TEXT NOT NULL,
                friend_password TEXT NOT NULL,
                first_name TEXT,
                last_name TEXT,
                phone TEXT,
                order_id TEXT,
                amount TEXT,
                status TEXT DEFAULT 'Pending',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                completed_at DATETIME
            )
        ''')

        # announcements table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS announcements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message TEXT NOT NULL,
                active INTEGER DEFAULT 1,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # spotify_orders table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS spotify_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                portal_username TEXT NOT NULL,
                spotify_username TEXT NOT NULL,
                spotify_password TEXT NOT NULL,
                amount REAL NOT NULL,
                discount_used REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'Pending',
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # referral_friends table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS referral_friends (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                referrer_username TEXT NOT NULL,
                friend_username TEXT NOT NULL,
                friend_password TEXT NOT NULL,
                expiry_timestamp INTEGER NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # activity_log table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS activity_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT,
                action TEXT,
                ip_address TEXT,
                user_agent TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # pending_users table for registration approvals
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS pending_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                email TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # referral_transactions table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS referral_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,         -- the referrer
                friend_username TEXT,          -- the friend (if applicable)
                type TEXT NOT NULL,            -- 'NEW_FRIEND' or 'FRIEND_RENEWAL'
                amount REAL NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Migration for vod_reports.issue_notes
        try:
            cursor.execute("ALTER TABLE vod_reports ADD COLUMN issue_notes TEXT DEFAULT ''")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        # Migration: allow requests to specify a particular season/episode of
        # a TV show, instead of only ever requesting the whole series.
        try:
            cursor.execute("ALTER TABLE requests ADD COLUMN season_number INTEGER")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")
        try:
            cursor.execute("ALTER TABLE requests ADD COLUMN episode_number INTEGER")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        # Traces a vod_library entry back to its real panel ID (stream_id
        # for movies, series_id for TV shows), so a season/episode-specific
        # request can later be checked against the panel's actual episode
        # list for that exact show - only ever looked up on demand for a
        # specific pending request, never bulk-fetched for the whole catalog.
        try:
            cursor.execute("ALTER TABLE vod_library ADD COLUMN external_id TEXT")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        # Lets the admin dismiss an "expiry reminder" to-do item once they've
        # handled it (manually or via payment) without it reappearing until
        # the account's expiry actually changes again.
        try:
            cursor.execute("ALTER TABLE portal_users ADD COLUMN expiry_reminder_dismissed_for INTEGER")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        try:
            cursor.execute("ALTER TABLE portal_users ADD COLUMN iptv_password TEXT")
        except sqlite3.OperationalError:
            pass

        # completed_at powers the 30-day auto-cleanup of old completed
        # requests. requested_from_supplier_at is a manual "I've placed the
        # order" timestamp the admin sets, which starts the 14-day
        # follow-up reminder clock (rather than starting it from the
        # moment the user originally asked).
        try:
            cursor.execute("ALTER TABLE requests ADD COLUMN completed_at DATETIME")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")
        try:
            cursor.execute("ALTER TABLE requests ADD COLUMN requested_from_supplier_at DATETIME")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        # Expiry date for Spotify orders so the admin can track when each
        # subscription runs out and get a reminder in the To-Do list.
        try:
            cursor.execute("ALTER TABLE spotify_orders ADD COLUMN expiry_date TEXT")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        def _table_columns(table_name):
            cursor.execute(f"PRAGMA table_info({table_name})")
            return {row[1] for row in cursor.fetchall()}

        def _add_column_if_missing(table_name, column_name, column_decl):
            if column_name not in _table_columns(table_name):
                cursor.execute(
                    f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_decl}"
                )

        sports_columns = _table_columns("sports_team_subscriptions")
        if sports_columns:
            for col_name, col_decl in (
                ("next_fixture_json", "TEXT"),
                ("next_channel", "TEXT"),
                ("fixture_updated_at", "DATETIME"),
                ("crest_url", "TEXT"),
            ):
                _add_column_if_missing("sports_team_subscriptions", col_name, col_decl)

        # Free-text notes field so the admin can record things like
        # "changed password on 01/08/2026" against a specific order.
        try:
            cursor.execute("ALTER TABLE spotify_orders ADD COLUMN notes TEXT DEFAULT ''")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        try:
            cursor.execute("ALTER TABLE live_channels ADD COLUMN category_id TEXT")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        try:
            cursor.execute("ALTER TABLE live_channels ADD COLUMN category_name TEXT")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        # Channel logos, pulled from the panel's stream_icon field when
        # syncing, so channel reports can show a logo the same way movie/TV
        # requests show a poster.
        try:
            cursor.execute("ALTER TABLE live_channels ADD COLUMN logo_url TEXT")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        # Same season/episode granularity for VOD fault reports, so people
        # can report an issue with one specific episode instead of only
        # ever reporting against the whole show.
        try:
            cursor.execute("ALTER TABLE vod_reports ADD COLUMN season_number INTEGER")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")
        try:
            cursor.execute("ALTER TABLE vod_reports ADD COLUMN episode_number INTEGER")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        # Lets a portal_users account be linked to a specific Telegram chat,
        # so the admin can message that individual person directly (renewal
        # reminders, request updates, etc.) rather than everything going to
        # the admin's own single alert chat.
        try:
            cursor.execute("ALTER TABLE portal_users ADD COLUMN telegram_chat_id TEXT")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"DATABASE UPDATE NOTICE: {e}")

        # One-time linking tokens: a user gets a t.me deep link containing
        # one of these tokens; when they open it and message the bot, our
        # webhook matches the token back to their username and saves their
        # chat_id above. Telegram bots can't message someone who has never
        # messaged them first, so this "click to start a chat" step is
        # required - there's no way to skip straight to just a username.
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS telegram_link_tokens (
                token TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                used INTEGER DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS suggestions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                suggestion TEXT NOT NULL,
                status TEXT DEFAULT 'Pending',
                admin_reply TEXT DEFAULT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Sports team subscriptions — users pick teams and get Telegram
        # alerts 30 minutes before each match.
        cursor.execute('''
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
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS user_theme_preferences (
                username TEXT PRIMARY KEY,
                theme_mode TEXT NOT NULL DEFAULT 'default',
                theme_team_id INTEGER,
                theme_team_name TEXT,
                theme_seasonal_id TEXT,
                overlay_mode TEXT NOT NULL DEFAULT 'off',
                overlay_season TEXT,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        theme_pref_columns = _table_columns("user_theme_preferences")
        if theme_pref_columns:
            _add_column_if_missing("user_theme_preferences", "theme_mode", "TEXT NOT NULL DEFAULT 'default'")
            _add_column_if_missing("user_theme_preferences", "theme_team_id", "INTEGER")
            _add_column_if_missing("user_theme_preferences", "theme_team_name", "TEXT")
            _add_column_if_missing("user_theme_preferences", "theme_seasonal_id", "TEXT")
            _add_column_if_missing("user_theme_preferences", "overlay_mode", "TEXT NOT NULL DEFAULT 'off'")
            _add_column_if_missing("user_theme_preferences", "overlay_season", "TEXT")
            _add_column_if_missing("user_theme_preferences", "updated_at", "DATETIME DEFAULT CURRENT_TIMESTAMP")
            _add_column_if_missing("user_theme_preferences", "overlay_explicit", "INTEGER NOT NULL DEFAULT 0")
        if "crest_url" not in _table_columns("sports_team_subscriptions"):
            _add_column_if_missing("sports_team_subscriptions", "crest_url", "TEXT")

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS portal_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        for setting_key, setting_value in (
            ("seasonal_overlay_mode", "off"),
            ("seasonal_overlay_season", ""),
            ("service_status", "green"),
            ("service_status_note", ""),
        ):
            cursor.execute(
                """
                INSERT OR IGNORE INTO portal_settings (key, value, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                """,
                (setting_key, setting_value),
            )

        # Connection upgrade jobs — separate from renewal_jobs since adding
        # a connection doesn't extend the subscription, it just increases
        # the number of simultaneous streams on the line.
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS connection_upgrade_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                order_id TEXT,
                amount REAL NOT NULL,
                discount_used REAL DEFAULT 0.0,
                status TEXT DEFAULT 'Pending',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Unique index on referral_friends to prevent duplicates
        try:
            cursor.execute('''
                CREATE UNIQUE INDEX IF NOT EXISTS idx_referral_unique
                ON referral_friends (LOWER(referrer_username), LOWER(friend_username))
            ''')
        except sqlite3.OperationalError as e:
            print(f"REFERRAL INDEX NOTICE: {e}")

        # NEW: unique index on payments.order_id so a real PayPal order_id
        # can never be logged/credited twice (replay protection).
        try:
            cursor.execute('''
                CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_order_id_unique
                ON payments (order_id)
            ''')
        except sqlite3.OperationalError as e:
            print(f"PAYMENTS ORDER_ID INDEX NOTICE: {e}")

        # Unique index on vod_library so importing the same title twice
        # (e.g. re-pasting a list) doesn't create duplicate catalog rows.
        try:
            cursor.execute('''
                CREATE UNIQUE INDEX IF NOT EXISTS idx_vod_library_unique
                ON vod_library (normalized_title, media_type)
            ''')
        except sqlite3.OperationalError as e:
            print(f"VOD LIBRARY INDEX NOTICE: {e}")

        conn.commit()

    # Theme and settings migrations used to run on every dashboard read.
    # Keep them here so they execute once at process startup.
    from portal_settings import migrate_portal_settings
    from portal_themes import migrate_theme_schema

    with connect_db(DB_FILE) as conn:
        migrate_theme_schema(conn)
        migrate_portal_settings(conn)


# NOTE: the static UK channel seed list has been removed. Live channels are
# now pulled directly from the real IPTV panel via the "Sync Live Channels
# From Panel" button in the admin panel, the same way movies/series are.

# Trigger DB init
init_db()
NOTIFICATION_QUEUE = Queue()
CACHED_CHANNELS = []


def normalize_title(title):
    """
    Reduce a title down to just lowercase letters/numbers so that small
    differences in punctuation/spacing/formatting ("Spider-Man" vs
    "Spiderman" vs "spider man") still match against the VOD library.
    """
    return re.sub(r'[^a-z0-9]', '', (title or '').lower())


def log_activity(username, action):
    """Record a simple audit log entry."""
    try:
        ip = request.headers.get('X-Forwarded-For', request.remote_addr)
        ua = request.headers.get('User-Agent', '')
    except RuntimeError:
        ip = ''
        ua = ''
    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO activity_log (username, action, ip_address, user_agent)
                VALUES (?, ?, ?, ?)
            ''', (username, action, ip, ua))
            conn.commit()
    except Exception as e:
        print(f"ACTIVITY LOG ERROR: {e}")


def build_telegram_inline_keyboard(buttons):
    """
    buttons: list of (label, callback_data) tuples. Each becomes its own
    row (stacked vertically) so they're easy to tap on a phone. Returns
    the reply_markup dict Telegram expects, or None if no buttons given.
    """
    if not buttons:
        return None
    return {"inline_keyboard": [[{"text": label, "callback_data": data}] for label, data in buttons]}


def send_telegram_alert_direct(message_text, buttons=None):
    """
    Send a formatted text message to Telegram using environment tokens.
    Optional `buttons`: list of (label, callback_data) tuples - shows as
    tappable inline buttons under the message that trigger real actions via
    the /telegram_webhook callback handler, without needing to log in.
    """
    try:
        bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
        chat_id = os.environ.get('TELEGRAM_CHAT_ID')

        if not bot_token or not chat_id:
            print("TELEGRAM NOTICE: Missing secure environment keys.", flush=True)
            return False

        api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

        payload = {
            "chat_id": chat_id,
            "text": message_text,
            "parse_mode": "HTML"
        }
        reply_markup = build_telegram_inline_keyboard(buttons)
        if reply_markup:
            payload["reply_markup"] = reply_markup

        response = requests.post(api_url, json=payload, timeout=8)
        print(f"TELEGRAM DIRECT PUSH CODE: {response.status_code}", flush=True)
        return response.status_code == 200
    except Exception as e:
        print(f"TELEGRAM DIRECT PUSH ERROR: {e}", flush=True)
        return False


# --- PER-USER TELEGRAM MESSAGING ---
# The admin's existing TELEGRAM_CHAT_ID is a single fixed chat (the admin's
# own alerts). This section is separate: it lets individual portal users
# link their OWN Telegram account, so the admin can message that specific
# person directly (renewal reminders, request updates, etc.).
#
# Telegram bots can never message someone who hasn't messaged the bot
# first - there's no way around this, it's a platform-wide rule. So linking
# works via a one-time t.me deep link: the user clicks it from the
# dashboard, Telegram opens a chat with the bot and auto-sends "/start
# <token>", and our webhook matches that token back to their username.

TELEGRAM_BOT_USERNAME = None


def fetch_telegram_bot_username():
    """Ask Telegram who this bot is, once at startup, so we can build
    t.me/<username>?start=... links without needing it set manually."""
    global TELEGRAM_BOT_USERNAME
    bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
    if not bot_token:
        return
    try:
        resp = requests.get(f"https://api.telegram.org/bot{bot_token}/getMe", timeout=8)
        if resp.status_code == 200:
            TELEGRAM_BOT_USERNAME = resp.json().get('result', {}).get('username')
            print(f"TELEGRAM: Bot resolved as @{TELEGRAM_BOT_USERNAME}", flush=True)
        else:
            print(f"TELEGRAM: getMe failed with HTTP {resp.status_code}", flush=True)
    except Exception as e:
        print(f"TELEGRAM: getMe error - {type(e).__name__}", flush=True)


def register_telegram_webhook():
    """
    One-time setup at startup: tells Telegram to POST incoming messages to
    our /telegram_webhook route, so we can catch people starting a chat
    with the bot via their personal linking token.

    Requires PUBLIC_APP_URL to be set (your Render URL, e.g.
    https://simplyrocksportal.onrender.com) - skipped harmlessly if not set.
    """
    bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
    public_url = os.environ.get('PUBLIC_APP_URL')
    if not bot_token or not public_url:
        print("TELEGRAM WEBHOOK: Skipped - TELEGRAM_BOT_TOKEN or PUBLIC_APP_URL not set.", flush=True)
        return
    try:
        webhook_url = f"{public_url.rstrip('/')}/telegram_webhook"
        resp = requests.post(
            f"https://api.telegram.org/bot{bot_token}/setWebhook",
            data={"url": webhook_url},
            timeout=8
        )
        print(f"TELEGRAM WEBHOOK: registered at {webhook_url} -> HTTP {resp.status_code}", flush=True)
    except Exception as e:
        print(f"TELEGRAM WEBHOOK REGISTRATION ERROR: {type(e).__name__}", flush=True)


def send_telegram_message_raw(chat_id, text):
    """Send a plain message to a specific Telegram chat_id (not the admin's
    fixed alert chat - this is for messaging an individual linked user)."""
    try:
        bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
        if not bot_token:
            return False
        resp = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
            timeout=8
        )
        return resp.status_code == 200
    except Exception as e:
        print(f"SEND_TELEGRAM_MESSAGE_RAW ERROR: {type(e).__name__}", flush=True)
        return False


def send_telegram_message_to_user(username, text):
    """
    Send a Telegram message to a specific portal user, IF they've linked
    their Telegram. Returns (success, message) - message explains why it
    failed (not linked, send error, etc.) so callers can show something
    useful rather than just silently doing nothing.
    """
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT telegram_chat_id FROM portal_users WHERE LOWER(username) = LOWER(?)",
                (username.lower(),)
            )
            row = cursor.fetchone()
    except Exception as e:
        print("SEND_TELEGRAM_MESSAGE_TO_USER DB ERROR:", e)
        return False, "Could not look up this user's Telegram link."

    if not row or not row['telegram_chat_id']:
        return False, f"'{username}' hasn't linked their Telegram yet."

    ok = send_telegram_message_raw(row['telegram_chat_id'], text)
    return ok, ("Message sent." if ok else "Telegram rejected the message - it may need re-linking.")


def verify_xtream_credentials(dns, username, password):
    """
    Authenticate a customer DIRECTLY against the real IPTV panel - the exact
    same check TiviMate/IPTV Smarters do when you type in your DNS +
    username + password. This uses the person's OWN credentials (not the
    reseller admin login), so it only succeeds if they genuinely have a
    real, active line on the panel.

    On success, the local portal_users record is automatically created (if
    it doesn't exist) or refreshed (if it does) via upsert_portal_user_from_panel(),
    so someone with a real line can just log in and "appear" in the portal
    without needing to be manually added first - but without real DNS
    access, no local account is ever created or updated at all.
    """
    dns_base = (dns or DEFAULT_DNS or '').strip()
    if not dns_base:
        print("VERIFY_XTREAM_CREDENTIALS ERROR: no DNS configured to check against.")
        return False, None

    try:
        url = f"{dns_base.rstrip('/')}/player_api.php"
        resp = requests.get(
            url,
            params={'username': username.strip(), 'password': password.strip()},
            headers={'User-Agent': XTREAM_USER_AGENT},
            timeout=15
        )
    except requests.exceptions.RequestException:
        print("VERIFY_XTREAM_CREDENTIALS ERROR: could not reach the panel.")
        return False, None

    if resp.status_code != 200:
        print(f"VERIFY_XTREAM_CREDENTIALS: panel returned HTTP {resp.status_code}.")
        return False, None

    try:
        data = resp.json()
    except ValueError:
        print("VERIFY_XTREAM_CREDENTIALS ERROR: panel response wasn't valid JSON.")
        return False, None

    user_info = data.get('user_info') or {}
    auth_ok = user_info.get('auth') == 1
    status_ok = str(user_info.get('status') or '').strip().lower() == 'active'

    if not (auth_ok and status_ok):
        return False, None

    # Real, active line confirmed by the panel itself - auto-provision the
    # local portal_users record so the rest of the portal's features
    # (wallet, referrals, requests, admin visibility) work for this user.
    upsert_portal_user_from_panel(username.strip(), password.strip(), user_info)

    return True, user_info


def upsert_portal_user_from_panel(username, password, user_info):
    """
    Called only after a successful LIVE panel authentication. Creates the
    local portal_users record on someone's first-ever login, or refreshes
    it on subsequent logins - keeping their expiry date in sync with
    whatever the real panel says, automatically, every time they log in.
    """
    raw_exp = user_info.get('exp_date')
    exp_ts = 0
    if raw_exp is not None and str(raw_exp).strip().lower() not in ('', 'null', '0', 'none', 'false'):
        try:
            candidate = int(raw_exp)
            if candidate >= 100000000:
                exp_ts = candidate
        except (TypeError, ValueError):
            pass

    expiry_date_str = datetime.fromtimestamp(exp_ts).strftime('%Y-%m-%d') if exp_ts > 0 else 'Unlimited'
    hashed = generate_password_hash(password)

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO portal_users (username, password, expiry_date, expiry_timestamp)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET
                    password = excluded.password,
                    expiry_date = excluded.expiry_date,
                    expiry_timestamp = excluded.expiry_timestamp
            ''', (username, hashed, expiry_date_str, exp_ts))
            conn.commit()
    except Exception as e:
        print("UPSERT_PORTAL_USER_FROM_PANEL ERROR:", e)


# --- XTREAM CODES API (REAL RESELLER PANEL INTEGRATION) ---
# This is the same API that apps like TiviMate/IPTV Smarters use when you
# type in your DNS + username + password - it's a standard format almost
# every IPTV reseller panel speaks, reached via player_api.php. We use the
# RESELLER_USERNAME/RESELLER_PASSWORD credentials (any working line's
# login works) to pull the real VOD movie list and series list.

def fetch_xtream_api(action, extra_params=None, timeout=60):
    """
    Call the Xtream Codes-compatible reseller panel API and return the
    parsed JSON response. Raises an exception on failure - callers should
    catch and report a friendly error.

    IMPORTANT: this deliberately never lets the username/password reach an
    exception message, a log line, or anything else that could get printed
    or stored - only the action name and HTTP status code are ever surfaced.
    """
    if not RESELLER_PANEL_URL or not RESELLER_USERNAME or not RESELLER_PASSWORD:
        raise RuntimeError(
            "Reseller panel isn't configured. Set RESELLER_USER and RESELLER_PASS "
            "environment variables (RESELLER_PANEL_URL is already set in the code)."
        )

    url = f"{RESELLER_PANEL_URL.rstrip('/')}/player_api.php"
    params = {
        'username': RESELLER_USERNAME,
        'password': RESELLER_PASSWORD,
        'action': action
    }
    if extra_params:
        params.update(extra_params)

    headers = {'User-Agent': XTREAM_USER_AGENT}

    try:
        resp = requests.get(url, params=params, headers=headers, timeout=timeout)
    except requests.exceptions.RequestException:
        # Re-raise as a clean error with no URL/credentials attached.
        raise RuntimeError(f"Could not connect to the IPTV panel for action '{action}'.") from None

    if resp.status_code != 200:
        # Deliberately does NOT include resp.url (which contains the
        # username/password as query params) anywhere in this message.
        raise RuntimeError(
            f"IPTV panel returned HTTP {resp.status_code} for action '{action}'. "
            f"This usually means the username/password isn't a valid line login, "
            f"or the panel doesn't support this API action."
        )

    return resp.json()


def fetch_xtream_api_as_user(dns, username, password, action, extra_params=None, timeout=20):
    """
    Same idea as fetch_xtream_api(), but authenticates as a specific portal
    user's own line (their real DNS login) instead of the reseller account -
    used for the web player, which needs to see exactly the channels/EPG
    that user's own line actually has access to.
    """
    url = f"{dns.rstrip('/')}/player_api.php"
    params = {'username': username, 'password': password, 'action': action}
    if extra_params:
        params.update(extra_params)

    try:
        resp = requests.get(url, params=params, headers={'User-Agent': XTREAM_USER_AGENT}, timeout=timeout)
    except requests.exceptions.RequestException:
        raise RuntimeError("Could not connect to the IPTV panel.") from None

    if resp.status_code != 200:
        raise RuntimeError(f"Panel returned HTTP {resp.status_code}.")

    return resp.json()


def parse_xtream_title(raw_name):
    """
    Xtream panel entries are often messy - things like
    "Gladiator (2000) [4K]" or "Breaking Bad HEVC MULTI". This does a
    best-effort cleanup to pull out a clean title and, if present, a year.
    It won't be perfect for every naming convention your provider uses, but
    combined with normalize_title()'s punctuation-stripping when matching,
    it catches the vast majority of real-world cases.
    """
    name = (raw_name or '').strip()

    # Strip common bracketed quality/language/codec tags.
    name = re.sub(
        r'\s*[\[\(](?:4K|UHD|FHD|HD|SD|HDR|HEVC|MULTI[- ]?AUDIO|DUAL[- ]?AUDIO|VOSTFR|SUBBED|SUBS?)[\]\)]\s*',
        ' ', name, flags=re.IGNORECASE
    )

    year = None
    # Trailing "(YYYY)" is the cleanest signal.
    match = re.search(r'\((\d{4})\)\s*$', name)
    if match:
        year = match.group(1)
        name = name[:match.start()].strip()
    else:
        # Fall back to a bare trailing 19xx/20xx year with no brackets.
        match2 = re.search(r'\b(19|20)\d{2}\b\s*$', name)
        if match2:
            year = match2.group(0)
            name = name[:match2.start()].strip()

    name = re.sub(r'\s+', ' ', name).strip(' -_')
    return name, year


def get_wallet_balance(username):
    """Real server-side wallet balance lookup - never trust a client-claimed balance."""
    with connect_db(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("""
            SELECT earned_balance, spent_balance
            FROM referral_wallets
            WHERE LOWER(username) = LOWER(?)
        """, (username.lower(),))
        row = cursor.fetchone()
        if not row:
            return 0.0
        return (row['earned_balance'] or 0.0) - (row['spent_balance'] or 0.0)


def accept_renewal_job(job_id):
    """
    Accept a pending renewal job: add 365 days to the account's PREVIOUS
    expiry (not from today), update portal_users, mirror the new expiry
    into referral_friends if this was a friend renewal, and mark the job
    Completed. Returns (success, message_or_data).
    """
    with connect_db(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute("SELECT * FROM renewal_jobs WHERE id = ?", (job_id,))
        job = cursor.fetchone()
        if not job:
            return False, "Renewal job not found."
        if job['status'] == 'Completed':
            return False, "This renewal job has already been completed."

        username = job['username']

        cursor.execute(
            "SELECT expiry_timestamp FROM portal_users WHERE LOWER(username) = LOWER(?)",
            (username.lower(),)
        )
        user_row = cursor.fetchone()
        if not user_row:
            return False, f"Portal account '{username}' not found - can't extend its expiry."

        previous_ts = user_row['expiry_timestamp'] or 0
        previous_readable = datetime.fromtimestamp(previous_ts).strftime('%Y-%m-%d') if previous_ts > 0 else 'None'

        # Add 365 days to whatever the expiry already was, matching how the
        # real panel extends a line. If there's no valid prior expiry to
        # build from (brand new/blank account), fall back to extending from
        # today instead of adding 365 days to a meaningless zero value.
        base_ts = previous_ts if previous_ts > 0 else int(time.time())
        new_ts = base_ts + (365 * 86400)
        new_readable = datetime.fromtimestamp(new_ts).strftime('%Y-%m-%d')

        cursor.execute('''
            UPDATE portal_users
            SET expiry_date = ?, expiry_timestamp = ?
            WHERE LOWER(username) = LOWER(?)
        ''', (new_readable, new_ts, username.lower()))

        # Keep the referral_friends tracking table in sync for friend renewals,
        # since that's what the "Friends You Referred" dashboard list reads from.
        if job['renewal_type'] == 'friend':
            cursor.execute('''
                UPDATE referral_friends
                SET expiry_timestamp = ?
                WHERE LOWER(friend_username) = LOWER(?)
            ''', (new_ts, username.lower()))

        cursor.execute('''
            UPDATE renewal_jobs
            SET status = 'Completed',
                previous_expiry_date = ?,
                new_expiry_date = ?,
                completed_at = CURRENT_TIMESTAMP
            WHERE id = ?
        ''', (previous_readable, new_readable, job_id))

        conn.commit()

    return True, {
        'username': username,
        'previous_expiry_date': previous_readable,
        'new_expiry_date': new_readable
    }


def accept_new_line_job(job_id):
    """
    Accept a pending new-line job: this is where the local portal_users
    account actually gets created for the first time (using the username/
    password that were generated and shown to the referrer at request
    time), plus the referral_friends tracking row. Returns
    (success, message_or_data).
    """
    with connect_db(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute("SELECT * FROM new_line_jobs WHERE id = ?", (job_id,))
        job = cursor.fetchone()
        if not job:
            return False, "New line job not found."
        if job['status'] == 'Completed':
            return False, "This job has already been completed."

        friend_username = job['friend_username']
        friend_password = job['friend_password']
        referrer = job['referrer_username']

        # Re-check uniqueness right before creating, in the unlikely event
        # something else claimed this username between request and accept.
        cursor.execute(
            "SELECT 1 FROM portal_users WHERE LOWER(username) = LOWER(?)",
            (friend_username.lower(),)
        )
        if cursor.fetchone():
            return False, f"Username '{friend_username}' is already in use - can't create the account."

        expiry_ts = int(time.time()) + 365 * 86400
        expiry_date = datetime.fromtimestamp(expiry_ts).strftime('%Y-%m-%d')
        hashed = generate_password_hash(friend_password)

        cursor.execute('''
            INSERT INTO portal_users (username, password, expiry_date, expiry_timestamp)
            VALUES (?, ?, ?, ?)
        ''', (friend_username, hashed, expiry_date, expiry_ts))

        cursor.execute('''
            INSERT INTO referral_friends (referrer_username, friend_username, friend_password, expiry_timestamp)
            VALUES (?, ?, ?, ?)
        ''', (referrer, friend_username, friend_password, expiry_ts))

        cursor.execute('''
            UPDATE new_line_jobs
            SET status = 'Completed', completed_at = CURRENT_TIMESTAMP
            WHERE id = ?
        ''', (job_id,))

        conn.commit()

    return True, {
        'friend_username': friend_username,
        'referrer_username': referrer,
        'expiry_date': expiry_date
    }


# --- SPORTS FIXTURES ---
# Uses football-data.org API (free tier, 10 calls/min).
# Competition IDs: PL = Premier League, ELC = Championship

FOOTBALL_COMPETITIONS = {
    'PL': 'Premier League',
    'FAC': 'FA Cup',
    'COC': 'Carabao Cup',
    'CL': 'Champions League',
    'EL': 'Europa League',
    'EC': 'European Championship',
    'WC': 'World Cup',
    'ELC': 'Championship',
}

# Competitions where we skip the EPG channel lookup
NO_CHANNEL_LOOKUP_COMPS = {'COC', 'EC', 'WC'}

def _football_api(path):
    """Make a request to the football-data.org API."""
    if not FOOTBALL_API_KEY:
        return None
    try:
        resp = requests.get(
            f'https://api.football-data.org/v4/{path}',
            headers={'X-Auth-Token': FOOTBALL_API_KEY},
            timeout=8
        )
        if resp.status_code == 200:
            return resp.json()
        print(f"FOOTBALL API {path}: HTTP {resp.status_code}")
    except Exception as e:
        print(f"FOOTBALL API ERROR: {e}")
    return None


def refresh_team_fixture(team_id, team_name):
    """
    Fetch the next fixture for a team across ALL competitions using the
    team-specific endpoint (one API call instead of one per competition).
    """
    if not FOOTBALL_API_KEY:
        print(f"SPORTS: No FOOTBALL_API_KEY set", flush=True)
        return

    today = datetime.now().strftime('%Y-%m-%d')
    end = (datetime.now() + timedelta(days=60)).strftime('%Y-%m-%d')

    # Single call gets matches across all competitions for this team
    data = _football_api(
        f'teams/{team_id}/matches?dateFrom={today}&dateTo={end}&status=SCHEDULED,TIMED'
    )

    if not data:
        # Fallback without status filter
        data = _football_api(f'teams/{team_id}/matches?dateFrom={today}&dateTo={end}')

    all_matches = []
    if data:
        all_matches = data.get('matches', [])
        print(f"SPORTS: {team_name} has {len(all_matches)} upcoming matches", flush=True)
    else:
        print(f"SPORTS: No match data for {team_name} (id={team_id})", flush=True)

    # Find the earliest upcoming match
    upcoming = [m for m in all_matches if m.get('utcDate', '') >= today + 'T00:00:00Z']
    upcoming.sort(key=lambda x: x.get('utcDate', ''))
    next_match = upcoming[0] if upcoming else None

    if next_match:
        print(f"SPORTS: Next match for {team_name}: {next_match['homeTeam'].get('name')} vs {next_match['awayTeam'].get('name')} on {next_match.get('utcDate')}", flush=True)
    else:
        print(f"SPORTS: No upcoming match found for {team_name}", flush=True)

    def parse_match(m):
        utc_date = m.get('utcDate', '')
        try:
            dt_utc = datetime.strptime(utc_date, '%Y-%m-%dT%H:%M:%SZ')
            dt_local = dt_utc + timedelta(hours=1)
            date_display = dt_local.strftime('%A %d %B')
            time_display = dt_local.strftime('%H:%M')
        except Exception:
            dt_utc = None
            date_display = utc_date[:10]
            time_display = utc_date[11:16]

        home = m['homeTeam'].get('shortName') or m['homeTeam'].get('name', '')
        away = m['awayTeam'].get('shortName') or m['awayTeam'].get('name', '')
        comp_code = m.get('competition', {}).get('code', '')

        channel = None
        if dt_utc and comp_code not in NO_CHANNEL_LOOKUP_COMPS:
            try:
                channel = find_match_channel(home, away, dt_utc)
            except Exception:
                pass

        return {
            'home': home,
            'away': away,
            'home_id': m['homeTeam'].get('id'),
            'away_id': m['awayTeam'].get('id'),
            'home_crest': m['homeTeam'].get('crest', ''),
            'away_crest': m['awayTeam'].get('crest', ''),
            'date': date_display,
            'time': time_display,
            'utc_date': utc_date,
            'competition': m.get('competition', {}).get('name', ''),
            'comp_code': comp_code,
            'channel': channel,
        }

    # Take next 3 matches
    next_3 = [parse_match(m) for m in upcoming[:3]]
    fixtures_json = json.dumps(next_3) if next_3 else None
    # Keep next_channel as the channel for the very next match (for notifications)
    first_channel = next_3[0]['channel'] if next_3 else None

    crest_url = ''
    for match in upcoming[:3]:
        home = match.get('homeTeam') or {}
        away = match.get('awayTeam') or {}
        if home.get('id') == team_id and home.get('crest'):
            crest_url = home.get('crest')
            break
        if away.get('id') == team_id and away.get('crest'):
            crest_url = away.get('crest')
            break
    if not crest_url:
        team_info = _football_api(f'teams/{team_id}')
        if team_info:
            crest_url = team_info.get('crest') or ''
    if not crest_url:
        try:
            crest_url = f'https://crests.football-data.org/{int(team_id)}.png'
        except (TypeError, ValueError):
            crest_url = ''

    try:
        with connect_db(DB_FILE) as conn:
            conn.execute('''
                UPDATE sports_team_subscriptions
                SET next_fixture_json = ?, next_channel = ?, fixture_updated_at = CURRENT_TIMESTAMP
                WHERE team_id = ?
            ''', (fixtures_json, first_channel, team_id))
            if crest_url:
                conn.execute('''
                    UPDATE sports_team_subscriptions
                    SET crest_url = ?
                    WHERE team_id = ? AND (crest_url IS NULL OR crest_url = '')
                ''', (crest_url, team_id))
            conn.commit()
        print(f"SPORTS: Cached {len(next_3)} fixture(s) for {team_name}", flush=True)
    except Exception as e:
        print(f"SPORTS CACHE ERROR: {e}", flush=True)


def refresh_all_user_fixtures(username):
    """Refresh cached fixtures for all teams a user follows. Called on login."""
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT team_id, team_name FROM sports_team_subscriptions WHERE username = ?",
                (username,)
            )
            teams = cursor.fetchall()
        for team in teams:
            refresh_team_fixture(team['team_id'], team['team_name'])
    except Exception as e:
        print(f"REFRESH_ALL_USER_FIXTURES ERROR: {e}", flush=True)


def get_epg_credentials():
    """
    Get a valid customer username/password for EPG lookups.
    Uses the first portal user with a saved iptv_password.
    """
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT username, iptv_password FROM portal_users WHERE iptv_password IS NOT NULL AND iptv_password != '' LIMIT 1"
            )
            row = cursor.fetchone()
            if row:
                return row['username'], row['iptv_password']
    except Exception as e:
        print(f"GET_EPG_CREDENTIALS ERROR: {e}", flush=True)
    return None, None


def find_match_channel(home_name, away_name, match_utc_dt):
    """
    Find which channel a match is on. Two-stage approach:
    1. Check if team names appear directly in channel names (Live Football bouquet)
    2. Fall back to EPG lookup on Sky Sports / TNT Sports channels
    """
    TARGET_BOUQUETS = [
        'live football & major events',
        'live football',
        'major event',
        'uk sky sports',
        'uk tnt sports',
        'uk sky 5.1',
        'uk sky sports+',
        'foot other football',
    ]

    # Categories to search for channel-name matching (Live Football bouquet)
    CHANNEL_NAME_CATS = [
        'live football',
        'major event',
        'foot other football',
    ]

    import base64
    def decode_epg(s):
        try:
            return base64.b64decode(s).decode('utf-8', errors='replace')
        except Exception:
            return s or ''

    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT stream_id, name, category_name FROM live_channels")
            all_channels = cursor.fetchall()

        # Build name variants to search for
        home = home_name.lower()
        away = away_name.lower()
        # Short names e.g. "Aston Villa" -> "Villa", "West Ham United" -> "West Ham" or "Ham"
        home_words = home.split()
        away_words = away.split()
        home_short = home_words[-1] if home_words else home
        away_short = away_words[-1] if away_words else away
        # First two words e.g. "West Ham United" -> "West Ham"
        home_two = ' '.join(home_words[:2]) if len(home_words) >= 2 else home
        away_two = ' '.join(away_words[:2]) if len(away_words) >= 2 else away

        # STAGE 1: Check if team names are in channel name directly
        # e.g. "West Ham United vs Wrexham 8pm", "FOOT 02 | West Ham United vs Wrexham"
        for ch in all_channels:
            ch_name = ch['name'].lower()
            cat = (ch['category_name'] or '').lower()
            if not any(kw in cat for kw in CHANNEL_NAME_CATS):
                continue
            # Match if home AND away team names appear in channel name
            has_home = home in ch_name or home_two in ch_name or home_short in ch_name
            has_away = away in ch_name or away_two in ch_name or away_short in ch_name
            if has_home and has_away:
                print(f"EPG LOOKUP: Channel name match — '{ch['name']}'", flush=True)
                return ch['name']

        # STAGE 2: EPG lookup on Sky Sports / TNT channels
        priority_channels = [
            ch for ch in all_channels
            if any(kw in (ch['category_name'] or '').lower() for kw in TARGET_BOUQUETS)
        ]
        fallback_channels = [
            ch for ch in all_channels
            if ch not in priority_channels
            and any(kw in ch['name'].lower() for kw in ['sky sport', 'tnt sport', 'bt sport'])
        ]
        sport_channels = priority_channels + fallback_channels

        print(f"EPG LOOKUP: {home_name} vs {away_name} — {len(priority_channels)} priority + {len(fallback_channels)} fallback", flush=True)

        if not sport_channels:
            print("EPG LOOKUP: No channels found — run a channel sync", flush=True)
            return None

        epg_user, epg_pass = get_epg_credentials()
        if not epg_user or not epg_pass:
            print("EPG LOOKUP: No customer credentials available", flush=True)
            return None

        search_terms = [home, away, home_short, away_short]
        football_terms = [
            'premier league', 'championship', 'fa cup', 'carabao',
            'champions league', 'europa league', 'football', ' v ', ' vs '
        ]

        match_ts = int(match_utc_dt.timestamp())
        window_start = match_ts - 3600
        window_end = match_ts + 7200

        for ch in sport_channels[:60]:
            try:
                result = fetch_xtream_api_as_user(
                    DEFAULT_DNS, epg_user, epg_pass,
                    'get_short_epg', {'stream_id': ch['stream_id'], 'limit': 10}
                )
                listings = (result or {}).get('epg_listings', [])

                for listing in listings:
                    raw_title = listing.get('title') or ''
                    raw_desc = listing.get('description') or ''
                    title = decode_epg(raw_title).lower()
                    desc = decode_epg(raw_desc).lower()
                    text = title + ' ' + desc

                    try:
                        start_ts = int(listing.get('start_timestamp', 0))
                        end_ts = int(listing.get('stop_timestamp', 0))
                        if not (window_start <= start_ts <= window_end or
                                window_start <= end_ts <= window_end or
                                (start_ts <= window_start and end_ts >= window_end)):
                            continue
                    except Exception:
                        continue

                    has_team = any(t in text for t in search_terms if len(t) > 2)
                    has_football = any(t in text for t in football_terms)
                    if has_team and has_football:
                        print(f"EPG LOOKUP: Found '{ch['name']}' — title: '{decode_epg(raw_title)}'", flush=True)
                        return ch['name']
            except Exception:
                continue

        print(f"EPG LOOKUP: No channel found for {home_name} vs {away_name}", flush=True)

    except Exception as e:
        print(f"FIND_MATCH_CHANNEL ERROR: {e}", flush=True)

    return None



    import base64
    def decode_epg(s):
        try:
            return base64.b64decode(s).decode('utf-8', errors='replace')
        except Exception:
            return s or ''

    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT stream_id, name, category_name FROM live_channels")
            all_channels = cursor.fetchall()

        # Filter to target bouquets first, then fall back to name keywords
        priority_channels = [
            ch for ch in all_channels
            if any(kw in (ch['category_name'] or '').lower() for kw in TARGET_BOUQUETS)
        ]
        fallback_channels = [
            ch for ch in all_channels
            if ch not in priority_channels
            and any(kw in ch['name'].lower() for kw in ['sky sport', 'tnt sport', 'bt sport'])
        ]
        sport_channels = priority_channels + fallback_channels

        print(f"EPG LOOKUP: {home_name} vs {away_name} — {len(priority_channels)} priority + {len(fallback_channels)} fallback channels", flush=True)

        if not sport_channels:
            print("EPG LOOKUP: No channels found — run a channel sync", flush=True)
            return None

        search_terms = [home_name.lower(), away_name.lower()]
        football_terms = [
            'premier league', 'championship', 'fa cup', 'carabao',
            'champions league', 'europa league', 'football', ' v ', ' vs '
        ]

        match_ts = int(match_utc_dt.timestamp())
        window_start = match_ts - 3600
        window_end = match_ts + 7200

        # Get valid customer credentials for EPG API call
        epg_user, epg_pass = get_epg_credentials()
        if not epg_user or not epg_pass:
            print("EPG LOOKUP: No customer credentials available — user needs to log in first", flush=True)
            return None

        for ch in sport_channels[:60]:
            try:
                result = fetch_xtream_api_as_user(
                    DEFAULT_DNS, epg_user, epg_pass,
                    'get_short_epg', {'stream_id': ch['stream_id'], 'limit': 10}
                )
                listings = (result or {}).get('epg_listings', [])

                for listing in listings:
                    raw_title = listing.get('title') or ''
                    raw_desc = listing.get('description') or ''
                    title = decode_epg(raw_title).lower()
                    desc = decode_epg(raw_desc).lower()
                    text = title + ' ' + desc

                    try:
                        start_ts = int(listing.get('start_timestamp', 0))
                        end_ts = int(listing.get('stop_timestamp', 0))
                        if not (window_start <= start_ts <= window_end or
                                window_start <= end_ts <= window_end or
                                (start_ts <= window_start and end_ts >= window_end)):
                            continue
                    except Exception:
                        continue

                    has_team = any(t in text for t in search_terms)
                    has_football = any(t in text for t in football_terms)
                    if has_team and has_football:
                        print(f"EPG LOOKUP: Found '{ch['name']}' — title: '{decode_epg(raw_title)}'", flush=True)
                        return ch['name']
            except Exception:
                continue

        print(f"EPG LOOKUP: No channel found for {home_name} vs {away_name}", flush=True)

    except Exception as e:
        print(f"FIND_MATCH_CHANNEL ERROR: {e}", flush=True)

    return None

def send_sports_notifications():
    """
    Called from the background sync loop. Checks for matches starting in the
    next 30-35 minutes and sends a Telegram alert to any subscribed users.
    The 5-minute window prevents double-sending if the sync runs slightly late.
    """
    if not FOOTBALL_API_KEY:
        return
    try:
        now_utc = datetime.utcnow()
        window_start = now_utc + timedelta(minutes=28)
        window_end = now_utc + timedelta(minutes=35)
        date_str = now_utc.strftime('%Y-%m-%d')

        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT DISTINCT team_id, team_name FROM sports_team_subscriptions")
            all_teams = cursor.fetchall()

        if not all_teams:
            return

        # Fetch today's matches for both competitions
        todays_matches = []
        for comp_id in FOOTBALL_COMPETITIONS:
            data = _football_api(
                f'competitions/{comp_id}/matches?dateFrom={date_str}&dateTo={date_str}&status=SCHEDULED,TIMED'
            )
            if data:
                todays_matches.extend(data.get('matches', []))

        for match in todays_matches:
            try:
                match_dt = datetime.strptime(match['utcDate'], '%Y-%m-%dT%H:%M:%SZ')
            except Exception:
                continue

            if not (window_start <= match_dt <= window_end):
                continue

            home_id = match['homeTeam'].get('id')
            away_id = match['awayTeam'].get('id')
            home_name = match['homeTeam'].get('shortName') or match['homeTeam'].get('name', '')
            away_name = match['awayTeam'].get('shortName') or match['awayTeam'].get('name', '')
            comp = match.get('competition', {}).get('name', '')

            # Local kick-off time (BST = UTC+1 in summer)
            local_dt = match_dt + timedelta(hours=1)
            ko_str = local_dt.strftime('%H:%M')

            # Try to find the channel from EPG
            channel_line = ''
            try:
                channel = find_match_channel(home_name, away_name, match_dt)
                if channel:
                    channel_line = f"📺 Showing on: <b>{channel}</b>\n"
                else:
                    channel_line = "📺 Check your TV guide for the channel.\n"
            except Exception:
                channel_line = "📺 Check your TV guide for the channel.\n"

            # Find subscribed users for either team
            with connect_db(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT s.username
                    FROM sports_team_subscriptions s
                    WHERE s.team_id IN (?, ?)
                ''', (home_id, away_id))
                subscribers = [r['username'] for r in cursor.fetchall()]

            msg = (
                f"⚽ <b>Match Alert — 30 minutes to kick-off!</b>\n\n"
                f"<b>{home_name} vs {away_name}</b>\n"
                f"🏆 {comp}\n"
                f"⏰ Kick-off: <b>{ko_str}</b>\n\n"
                f"{channel_line}"
                f"🎬 Open your IPTV Player to watch."
            )

            for username in subscribers:
                send_telegram_message_to_user(username, msg)
                print(f"SPORTS: Notified {username} — {home_name} vs {away_name} at {ko_str}", flush=True)

    except Exception as e:
        print(f"SEND_SPORTS_NOTIFICATIONS ERROR: {e}", flush=True)


def perform_vod_library_sync():
    """
    Core VOD library sync logic - pulls movies + series from the real panel
    and refreshes the vod_library catalog. Has no Flask/session dependency
    so it can be called both from the admin "Sync" button and from the
    automatic background sync task. Returns a stats dict. Raises RuntimeError
    or requests exceptions on failure - callers handle those.
    """
    movies_added = 0
    movies_updated = 0
    series_added = 0
    series_updated = 0

    # --- Movies (VOD) ---
    epg_user, epg_pass = get_epg_credentials()
    if not epg_user:
        raise RuntimeError('No customer credentials available for VOD sync.')
    vod_streams = fetch_xtream_api_as_user(DEFAULT_DNS, epg_user, epg_pass, 'get_vod_streams')
    if isinstance(vod_streams, list):
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            for item in vod_streams:
                raw_name = (item.get('name') or '').strip()
                if not raw_name:
                    continue
                title, year = parse_xtream_title(raw_name)
                if not title:
                    continue
                norm = normalize_title(title)
                stream_id = item.get('stream_id')

                cursor.execute(
                    "SELECT id FROM vod_library WHERE normalized_title = ? AND media_type = 'movie'",
                    (norm,)
                )
                existed = cursor.fetchone() is not None

                cursor.execute('''
                    INSERT INTO vod_library (title, normalized_title, media_type, year, external_id)
                    VALUES (?, ?, 'movie', ?, ?)
                    ON CONFLICT(normalized_title, media_type) DO UPDATE SET
                        title = excluded.title,
                        year = excluded.year,
                        external_id = excluded.external_id
                ''', (title, norm, year, str(stream_id) if stream_id is not None else None))

                if existed:
                    movies_updated += 1
                else:
                    movies_added += 1
            conn.commit()

    # --- Series ---
    series_list = fetch_xtream_api_as_user(DEFAULT_DNS, epg_user, epg_pass, 'get_series')
    if isinstance(series_list, list):
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            for item in series_list:
                raw_name = (item.get('name') or '').strip()
                if not raw_name:
                    continue
                title, year = parse_xtream_title(raw_name)
                if not title:
                    continue
                norm = normalize_title(title)
                series_id = item.get('series_id')

                cursor.execute(
                    "SELECT id FROM vod_library WHERE normalized_title = ? AND media_type = 'tv'",
                    (norm,)
                )
                existed = cursor.fetchone() is not None

                cursor.execute('''
                    INSERT INTO vod_library (title, normalized_title, media_type, year, external_id)
                    VALUES (?, ?, 'tv', ?, ?)
                    ON CONFLICT(normalized_title, media_type) DO UPDATE SET
                        title = excluded.title,
                        year = excluded.year,
                        external_id = excluded.external_id
                ''', (title, norm, year, str(series_id) if series_id is not None else None))

                if existed:
                    series_updated += 1
                else:
                    series_added += 1
            conn.commit()

    # Cross-reference pending media requests against what's now on the
    # system, auto-completing and notifying anyone whose request just got
    # fulfilled by this sync.
    requests_auto_matched = auto_match_pending_requests()

    return {
        'movies_added': movies_added,
        'movies_updated': movies_updated,
        'series_added': series_added,
        'series_updated': series_updated,
        'requests_auto_matched': requests_auto_matched,
    }


def series_episode_is_available(series_id, season_number, episode_number=None):
    """
    Targeted lookup against the panel's actual episode list for ONE
    specific show (via get_series_info) - only ever called for a specific
    pending request that needs checking, never for the whole catalog.
    Returns True if the given season (and episode, if specified) is
    actually present on the panel.
    """
    if not series_id:
        return False
    try:
        info = fetch_xtream_api('get_series_info', {'series_id': series_id})
    except Exception as e:
        print(f"SERIES_EPISODE_IS_AVAILABLE ERROR: {type(e).__name__}")
        return False

    if not isinstance(info, dict):
        return False

    episodes_by_season = info.get('episodes') or {}
    season_key = str(season_number)
    if season_key not in episodes_by_season:
        return False

    if episode_number is None:
        # Whole season requested - the season existing at all is enough.
        return True

    for ep in episodes_by_season[season_key]:
        try:
            if int(ep.get('episode_num')) == int(episode_number):
                return True
        except (TypeError, ValueError):
            continue

    return False


def auto_match_pending_requests():
    """
    After a VOD library sync, cross-reference still-pending media requests
    against what's now on the system - if a match is found, the request is
    marked Completed and the requester is notified via Telegram, exactly
    like clicking "Mark Added" manually.

    Movies and "entire series" TV requests are matched just by the title
    existing in the catalog. A request for a SPECIFIC season/episode gets a
    real, targeted check against the panel's actual episode list for that
    exact show (series_episode_is_available) - so requesting "just season
    3" only auto-resolves once season 3 specifically is actually there,
    not just because the show exists at all.
    """
    matched_count = 0
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute("SELECT normalized_title, media_type, external_id FROM vod_library")
            library_rows = cursor.fetchall()
            movie_titles = {r['normalized_title'] for r in library_rows if r['media_type'] == 'movie'}
            tv_by_title = {
                r['normalized_title']: r['external_id']
                for r in library_rows if r['media_type'] == 'tv'
            }

            cursor.execute("SELECT * FROM requests WHERE status = 'Pending'")
            pending_requests = [dict(row) for row in cursor.fetchall()]

        matched_requests = []
        for req in pending_requests:
            norm = normalize_title(req['title'])
            media_type = (req['media_type'] or '').lower()
            is_matched = False

            if media_type == 'movie':
                is_matched = norm in movie_titles
            elif media_type == 'tv':
                if norm not in tv_by_title:
                    is_matched = False
                elif not req['season_number']:
                    # Whole series requested - title existing is enough.
                    is_matched = True
                else:
                    # Specific season/episode - do the real, targeted check.
                    series_id = tv_by_title[norm]
                    is_matched = series_episode_is_available(
                        series_id, req['season_number'], req['episode_number']
                    )

            if is_matched:
                matched_requests.append(req)

        if matched_requests:
            with connect_db(DB_FILE) as conn:
                cursor = conn.cursor()
                for req in matched_requests:
                    cursor.execute(
                        "UPDATE requests SET status = 'Completed', completed_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (req['id'],)
                    )
                    matched_count += 1
                conn.commit()

        for req in matched_requests:
            send_telegram_message_to_user(
                req['username'],
                f"🎉 Good news! Your request for \"{req['title']}\" has been added to the system."
            )
            log_activity(
                req['username'],
                f"Auto-matched request '{req['title']}' as added during library sync"
            )
    except Exception as e:
        print("AUTO_MATCH_PENDING_REQUESTS ERROR:", e)

    return matched_count


def cleanup_old_completed_requests(retention_days=30):
    """
    Deletes media requests that were marked Completed more than
    `retention_days` days ago, so the Media Requests Queue doesn't grow
    forever with old fulfilled requests. Only ever touches Completed
    requests with a recorded completed_at - pending requests are never
    touched by this regardless of age.
    """
    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(f"""
                DELETE FROM requests
                WHERE status = 'Completed'
                  AND completed_at IS NOT NULL
                  AND completed_at < datetime('now', '-{int(retention_days)} days')
            """)
            deleted = cursor.rowcount
            conn.commit()
        return deleted
    except Exception as e:
        print("CLEANUP_OLD_COMPLETED_REQUESTS ERROR:", e)
        return 0


def send_renewal_reminders():
    """Send Telegram renewal reminders to users expiring within 7 days."""
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("""
                SELECT username, telegram_chat_id, expiry_date, expiry_reminder_dismissed_for
                FROM portal_users WHERE telegram_chat_id IS NOT NULL AND expiry_date IS NOT NULL
            """)
            users = cursor.fetchall()

        today = datetime.now()
        reminded = 0
        for user in users:
            try:
                exp_dt = datetime.strptime(user['expiry_date'], '%d/%m/%Y')
            except (ValueError, TypeError):
                continue
            days_left = (exp_dt - today).days
            if days_left > 7 or days_left < 0:
                continue
            if user['expiry_reminder_dismissed_for'] == user['expiry_date']:
                continue
            msg = (
                f"⏰ <b>Renewal Reminder</b>\n\n"
                f"Your IPTV subscription expires in <b>{days_left} day{'s' if days_left != 1 else ''}</b> "
                f"({user['expiry_date']}).\n\n"
                f"Renew now to avoid any interruption 👇\n"
                f"{os.environ.get('PUBLIC_APP_URL', '').rstrip('/')}/dashboard"
            )
            send_telegram_message_to_user(user['username'], msg)
            with connect_db(DB_FILE) as conn:
                conn.execute(
                    "UPDATE portal_users SET expiry_reminder_dismissed_for = ? WHERE username = ?",
                    (user['expiry_date'], user['username'])
                )
                conn.commit()
            reminded += 1

        if reminded:
            print(f"AUTO SYNC: Sent renewal reminders to {reminded} user(s).", flush=True)
    except Exception as e:
        print(f"SEND_RENEWAL_REMINDERS ERROR: {type(e).__name__}: {e}", flush=True)


def perform_live_channels_sync():
    """
    Core live channels sync logic. Uses customer credentials from portal_users
    since the reseller panel doesn't expose get_live_streams.
    """
    # Get a valid customer credential
    epg_user, epg_pass = get_epg_credentials()
    if not epg_user or not epg_pass:
        raise RuntimeError("No customer credentials available. A user must log in first before syncing channels.")

    try:
        live_streams = fetch_xtream_api_as_user(DEFAULT_DNS, epg_user, epg_pass, 'get_live_streams')
    except Exception as e:
        raise RuntimeError(f"Could not fetch live streams: {e}")

    if not isinstance(live_streams, list) or not live_streams:
        raise RuntimeError("Panel returned no live channels - nothing was changed.")

    # Also fetch category names
    try:
        categories_raw = fetch_xtream_api_as_user(DEFAULT_DNS, epg_user, epg_pass, 'get_live_categories') or []
        category_map = {str(c.get('category_id')): c.get('category_name', '') for c in categories_raw}
    except Exception:
        category_map = {}

    channel_count = 0
    with connect_db(DB_FILE) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM live_channels")

        for item in live_streams:
            name = (item.get('name') or '').strip()
            raw_stream_id = item.get('stream_id')
            logo_url = (item.get('stream_icon') or '').strip()
            category_id = str(item.get('category_id') or '')
            category_name = category_map.get(category_id, '')
            if not name or raw_stream_id is None:
                continue

            cursor.execute('''
                INSERT INTO live_channels (stream_id, name, logo_url, category_id, category_name)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(stream_id) DO UPDATE SET
                    name = excluded.name,
                    logo_url = excluded.logo_url,
                    category_id = excluded.category_id,
                    category_name = excluded.category_name
            ''', (str(raw_stream_id), name, logo_url or None, category_id, category_name))
            channel_count += 1

        conn.commit()

    print(f"CHANNEL SYNC: {channel_count} channels synced using {epg_user}", flush=True)
    return {'channel_count': channel_count}


# --- AUTOMATIC PANEL SYNC (every 3 days) ---
# Keeps the VOD library (movies/series) and live channel list up to date
# without anyone needing to click the manual "Sync" buttons. Runs as a
# background thread so it doesn't block normal web requests.

AUTO_SYNC_INTERVAL_SECONDS = 3 * 24 * 60 * 60  # 3 days


def auto_sync_loop():
    # Wait a bit after startup before the first run, partly so the app is
    # fully up before doing any work, and partly so every name this thread
    # calls is guaranteed to already exist (this function is only started
    # after the whole file has finished loading, so this is just an extra
    # safety margin, not a strict requirement).
    time.sleep(60)

    while True:
        if not get_epg_credentials()[0]:
            print("AUTO SYNC: Skipped - no customer login saved yet (a user must log in once).", flush=True)
        else:
            try:
                print("AUTO SYNC: Starting scheduled VOD/series sync...", flush=True)
                vod_stats = perform_vod_library_sync()
                print(
                    f"AUTO SYNC: VOD library done - "
                    f"{vod_stats['movies_added']} new movies ({vod_stats['movies_updated']} refreshed), "
                    f"{vod_stats['series_added']} new series ({vod_stats['series_updated']} refreshed), "
                    f"{vod_stats['requests_auto_matched']} request(s) auto-matched.",
                    flush=True
                )
                log_activity(
                    "System (auto-sync)",
                    f"Automatic VOD library sync: {vod_stats['movies_added']} new movies, "
                    f"{vod_stats['series_added']} new series, "
                    f"{vod_stats['requests_auto_matched']} requests auto-matched"
                )
            except Exception as e:
                print(f"AUTO SYNC: VOD library sync failed - {type(e).__name__}: {e}", flush=True)

            try:
                print("AUTO SYNC: Starting scheduled live channel sync...", flush=True)
                channel_stats = perform_live_channels_sync()
                print(f"AUTO SYNC: Live channels done - {channel_stats['channel_count']} channels.", flush=True)
                log_activity(
                    "System (auto-sync)",
                    f"Automatic live channel sync: {channel_stats['channel_count']} channels"
                )
            except Exception as e:
                print(f"AUTO SYNC: Live channel sync failed - {type(e).__name__}: {e}", flush=True)

        # Cleanup doesn't depend on the panel, so it always runs even if
        # no customer login is saved yet.
        try:
            deleted_count = cleanup_old_completed_requests()
            if deleted_count:
                print(f"AUTO SYNC: Cleaned up {deleted_count} old completed request(s).", flush=True)
        except Exception as e:
            print(f"AUTO SYNC: Request cleanup failed - {type(e).__name__}: {e}", flush=True)

        try:
            send_renewal_reminders()
        except Exception as e:
            print(f"AUTO SYNC: Renewal reminders failed - {type(e).__name__}: {e}", flush=True)

        time.sleep(AUTO_SYNC_INTERVAL_SECONDS)


# Started unconditionally at module load (not inside `if __name__ == '__main__'`)
# so it also runs under gunicorn on Render, not just when run directly.
_auto_sync_thread = Thread(target=auto_sync_loop, daemon=True)
_auto_sync_thread.start()

def _sports_notification_loop():
    """Runs every 5 minutes to check for upcoming matches and notify subscribers."""
    time.sleep(90)  # short initial delay
    while True:
        try:
            send_sports_notifications()
        except Exception as e:
            print(f"SPORTS NOTIFICATION LOOP ERROR: {e}", flush=True)
        time.sleep(300)  # 5 minutes

_sports_thread = Thread(target=_sports_notification_loop, daemon=True)
_sports_thread.start()


def _sports_fixture_refresh_loop():
    """Refreshes cached fixtures for all followed teams every 3 hours."""
    time.sleep(120)  # initial delay
    while True:
        try:
            print("SPORTS: Starting scheduled fixture refresh...", flush=True)
            with connect_db(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT DISTINCT team_id, team_name FROM sports_team_subscriptions")
                teams = cursor.fetchall()
            for team in teams:
                try:
                    refresh_team_fixture(team['team_id'], team['team_name'])
                except Exception as e:
                    print(f"SPORTS FIXTURE REFRESH ERROR {team['team_name']}: {e}", flush=True)
            print(f"SPORTS: Fixture refresh done for {len(teams)} team(s)", flush=True)
        except Exception as e:
            print(f"SPORTS FIXTURE REFRESH LOOP ERROR: {e}", flush=True)
        time.sleep(10800)  # 3 hours

_sports_fixture_thread = Thread(target=_sports_fixture_refresh_loop, daemon=True)
_sports_fixture_thread.start()

# Resolve the bot's own @username (needed to build t.me linking links) and
# register the webhook so Telegram forwards incoming messages to us - both
# needed for the per-user Telegram linking feature.
fetch_telegram_bot_username()
register_telegram_webhook()
