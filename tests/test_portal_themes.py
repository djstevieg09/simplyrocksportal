"""Verification for club themes, seasonal overlays, and SQLite migrations."""
import os
import sqlite3
import tempfile
import unittest
from datetime import date

# Use a throwaway DB before importing the Flask app.
TEST_DB = os.path.join(tempfile.gettempdir(), "simplyrocks_theme_test.db")
os.environ["PORTAL_DB_FILE"] = TEST_DB
if os.path.exists(TEST_DB):
    os.remove(TEST_DB)

from team_themes import (  # noqa: E402
    CHAMPIONSHIP_TEAMS,
    PREMIER_LEAGUE_TEAMS,
    lookup_palette,
    palette_contrast_report,
)
from seasonal_themes import (  # noqa: E402
    resolve_uk_season,
    seasonal_catalog,
    seasonal_contrast_ok,
    seasonal_palette,
)
from portal_themes import migrate_theme_schema  # noqa: E402
from portal_core import init_db  # noqa: E402
import appy  # noqa: E402,F401
from portal_core import app  # noqa: E402


def _login(client, username="theme_tester"):
    with client.session_transaction() as sess:
        sess["logged_in"] = True
        sess["username"] = username
        sess["is_admin"] = False


class ThemeLookupTests(unittest.TestCase):
    def test_premier_league_and_championship_palettes_and_contrast(self):
        names = PREMIER_LEAGUE_TEAMS + CHAMPIONSHIP_TEAMS
        self.assertEqual(len(PREMIER_LEAGUE_TEAMS), 20)
        self.assertEqual(len(CHAMPIONSHIP_TEAMS), 24)
        for name in names:
            palette = lookup_palette(team_name=name)
            self.assertEqual(palette["name"], name, name)
            report = palette_contrast_report(palette)
            self.assertGreaterEqual(report["text_on_bg"], 4.5, name)
            self.assertGreaterEqual(report["text_on_surface"], 4.5, name)
            self.assertGreaterEqual(report["muted_on_surface"], 4.5, name)
            self.assertGreaterEqual(report["accent_text_on_accent"], 4.5, name)
            self.assertGreaterEqual(report["highlight_on_surface"], 3.0, name)

    def test_approved_villa_and_birmingham_look(self):
        villa = lookup_palette(team_id=58)
        self.assertEqual(villa["bg_main"].lower(), "#4a0825")
        self.assertEqual(villa["bg_surface"].lower(), "#670e36")
        self.assertEqual(villa["highlight"].lower(), "#95bfe5")
        self.assertEqual(villa["accent"].lower(), "#fee505")
        blues = lookup_palette(team_id=332)
        self.assertEqual(blues["bg_main"].lower(), "#00257a")
        self.assertEqual(blues["bg_surface"].lower(), "#0033a0")
        self.assertEqual(blues["accent"].lower(), "#ffffff")
        self.assertEqual(blues["highlight"].lower(), "#93c5fd")

    def test_name_fallback_and_unknown_club(self):
        leeds = lookup_palette(team_name="Leeds United FC")
        self.assertEqual(leeds["name"], "Leeds United")
        city = lookup_palette(team_name="Manchester City")
        united = lookup_palette(team_name="Manchester United")
        self.assertNotEqual(city["bg_surface"], united["bg_surface"])
        unknown = lookup_palette(team_name="Newly Promoted FC")
        report = palette_contrast_report(unknown)
        self.assertGreaterEqual(report["text_on_surface"], 4.5)

    def test_seasonal_palettes_and_uk_auto_dates(self):
        catalog = seasonal_catalog()
        self.assertEqual(len(catalog), 8)
        for item in catalog:
            self.assertTrue(seasonal_contrast_ok(item["palette"]), item["id"])
        self.assertEqual(resolve_uk_season(date(2026, 12, 21)), "christmas")
        self.assertEqual(resolve_uk_season(date(2026, 12, 31)), "new_year")
        self.assertEqual(resolve_uk_season(date(2026, 2, 14)), "valentine")
        self.assertEqual(resolve_uk_season(date(2026, 3, 17)), "st_patrick")
        self.assertEqual(resolve_uk_season(date(2026, 4, 5)), "easter_spring")
        self.assertEqual(resolve_uk_season(date(2026, 7, 1)), "summer")
        self.assertEqual(resolve_uk_season(date(2026, 10, 31)), "halloween")
        self.assertEqual(resolve_uk_season(date(2026, 11, 5)), "bonfire")
        self.assertIsNone(resolve_uk_season(date(2026, 9, 10)))
        self.assertIsNotNone(seasonal_palette("christmas"))


class MigrationAndApiTests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)
        init_db()
        app.config["TESTING"] = True
        app.config["SESSION_COOKIE_SECURE"] = False
        self.client = app.test_client()
        _login(self.client)

    def test_migrations_on_existing_db_are_idempotent(self):
        legacy = os.path.join(tempfile.gettempdir(), "simplyrocks_legacy_theme.db")
        if os.path.exists(legacy):
            os.remove(legacy)
        conn = sqlite3.connect(legacy)
        conn.execute(
            """
            CREATE TABLE sports_team_subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                team_id INTEGER NOT NULL,
                team_name TEXT NOT NULL,
                league TEXT NOT NULL,
                UNIQUE(username, team_id)
            )
            """
        )
        conn.execute(
            "INSERT INTO sports_team_subscriptions (username, team_id, team_name, league) VALUES (?,?,?,?)",
            ("legacy_user", 58, "Aston Villa", "Premier League"),
        )
        conn.execute(
            """
            CREATE TABLE portal_users (
                username TEXT PRIMARY KEY,
                password TEXT NOT NULL,
                expiry_date TEXT NOT NULL,
                expiry_timestamp INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO portal_users (username, password, expiry_date, expiry_timestamp) VALUES (?,?,?,?)",
            ("legacy_user", "x", "Unlimited", 0),
        )
        conn.commit()
        migrate_theme_schema(conn)
        migrate_theme_schema(conn)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(sports_team_subscriptions)")}
        self.assertIn("crest_url", cols)
        pref_cols = {row[1] for row in conn.execute("PRAGMA table_info(user_theme_preferences)")}
        for col in ("theme_mode", "theme_team_id", "theme_seasonal_id", "overlay_mode", "overlay_season"):
            self.assertIn(col, pref_cols)
        row = conn.execute("SELECT team_name FROM sports_team_subscriptions WHERE username='legacy_user'").fetchone()
        self.assertEqual(row[0], "Aston Villa")
        user = conn.execute("SELECT username FROM portal_users WHERE username='legacy_user'").fetchone()
        self.assertEqual(user[0], "legacy_user")
        conn.close()

    def test_subscribe_one_team_auto_applies_theme(self):
        resp = self.client.post("/sports/subscribe", json={
            "team_id": 58,
            "team_name": "Aston Villa",
            "league": "Premier League",
            "crest": "https://crests.football-data.org/58.png",
        })
        data = resp.get_json()
        self.assertTrue(data["success"])
        self.assertTrue(data["theme"]["auto_applied"])
        self.assertEqual(data["theme"]["theme_mode"], "team")
        self.assertEqual(int(data["theme"]["theme_team_id"]), 58)
        self.assertFalse(data["theme"]["prompt"])
        self.assertEqual(data["theme"]["palette"]["bg_surface"].lower(), "#670e36")

        theme = self.client.get("/account/theme").get_json()
        self.assertEqual(theme["theme_mode"], "team")
        self.assertEqual(int(theme["theme_team_id"]), 58)
        self.assertTrue(theme["crest_url"])

    def test_subscribe_second_team_returns_prompt(self):
        self.client.post("/sports/subscribe", json={
            "team_id": 58, "team_name": "Aston Villa", "league": "Premier League",
        })
        resp = self.client.post("/sports/subscribe", json={
            "team_id": 332, "team_name": "Birmingham City", "league": "Championship",
        })
        data = resp.get_json()
        self.assertTrue(data["success"])
        self.assertTrue(data["theme"]["prompt"])
        self.assertEqual(data["theme"]["prompt_title"], "Which team would you like for your portal theme?")
        option_ids = {opt.get("theme_team_id") for opt in data["theme"]["options"]}
        self.assertIn(58, option_ids)
        self.assertIn(332, option_ids)
        # Current club theme stays until the user picks.
        self.assertEqual(int(data["theme"]["theme_team_id"]), 58)

        picked = self.client.post("/account/theme", json={
            "theme_mode": "team", "theme_team_id": 332,
        }).get_json()
        self.assertTrue(picked["success"])
        self.assertEqual(int(picked["theme_team_id"]), 332)
        self.assertEqual(picked["palette"]["bg_surface"].lower(), "#0033a0")

    def test_switch_theme_via_api_and_reset(self):
        self.client.post("/sports/subscribe", json={
            "team_id": 58, "team_name": "Aston Villa", "league": "Premier League",
        })
        switched = self.client.post("/account/theme", json={"theme_mode": "default"}).get_json()
        self.assertEqual(switched["theme_mode"], "default")
        self.assertEqual(switched["palette"]["bg_main"].lower(), "#0f172a")
        seasonal = self.client.post("/account/theme", json={
            "theme_mode": "seasonal", "theme_seasonal_id": "christmas",
        }).get_json()
        self.assertEqual(seasonal["theme_mode"], "seasonal")
        self.assertEqual(seasonal["theme_seasonal_id"], "christmas")
        club = self.client.post("/account/theme", json={
            "theme_mode": "team", "theme_team_id": 58,
        }).get_json()
        overlay = self.client.post("/account/theme", json={
            "overlay_mode": "manual", "overlay_season": "christmas",
        }).get_json()
        self.assertEqual(club["theme_mode"], "team")
        self.assertEqual(overlay["overlay_mode"], "manual")
        self.assertEqual(overlay["overlay_active"], "christmas")
        auto = self.client.post("/account/theme", json={"overlay_mode": "auto"}).get_json()
        self.assertEqual(auto["overlay_mode"], "auto")

    def test_unfollow_active_theme_team(self):
        self.client.post("/sports/subscribe", json={
            "team_id": 58, "team_name": "Aston Villa", "league": "Premier League",
        })
        only = self.client.post("/sports/unsubscribe", json={"team_id": 58}).get_json()
        self.assertTrue(only["success"])
        self.assertEqual(only["theme"]["theme_mode"], "default")

        self.client.post("/sports/subscribe", json={
            "team_id": 58, "team_name": "Aston Villa", "league": "Premier League",
        })
        self.client.post("/sports/subscribe", json={
            "team_id": 332, "team_name": "Birmingham City", "league": "Championship",
        })
        self.client.post("/account/theme", json={"theme_mode": "team", "theme_team_id": 58})
        remaining = self.client.post("/sports/unsubscribe", json={"team_id": 58}).get_json()
        self.assertEqual(remaining["theme"]["theme_mode"], "team")
        self.assertEqual(int(remaining["theme"]["theme_team_id"]), 332)
        self.assertFalse(remaining["theme"]["prompt"])

        self.client.post("/sports/subscribe", json={
            "team_id": 58, "team_name": "Aston Villa", "league": "Premier League",
        })
        self.client.post("/sports/subscribe", json={
            "team_id": 61, "team_name": "Chelsea", "league": "Premier League",
        })
        self.client.post("/account/theme", json={"theme_mode": "team", "theme_team_id": 332})
        prompt = self.client.post("/sports/unsubscribe", json={"team_id": 332}).get_json()
        self.assertTrue(prompt["theme"]["prompt"])
        remaining_ids = {int(team["team_id"]) for team in prompt["theme"]["followed_teams"]}
        self.assertEqual(remaining_ids, {58, 61})

    def test_dashboard_includes_themes_tab(self):
        resp = self.client.get("/dashboard")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("dash-themes", html)
        self.assertIn("Appearance / Portal Theme", html)
        self.assertIn("/static/portal-theme.js", html)
        self.assertIn("club-crest-watermark", html)

    def test_locked_dns_and_entry_file_unchanged(self):
        from portal_core import DEFAULT_DNS, RESELLER_PANEL_URL
        from routes_player import BACKUP_DNS
        self.assertEqual(DEFAULT_DNS, "http://simplyrocks.org:80")
        self.assertEqual(BACKUP_DNS, "http://simplyapple.xyz")
        self.assertEqual(RESELLER_PANEL_URL, "http://theservice.rocks")
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.assertTrue(os.path.exists(os.path.join(repo_root, "appy.py")))
        self.assertFalse(os.path.exists(os.path.join(repo_root, "app.py")))


if __name__ == "__main__":
    unittest.main()
