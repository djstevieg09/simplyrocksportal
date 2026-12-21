"""Verification for matchday, admin overlay/status, light mode, and dashboard partials."""
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TEST_DB = os.path.join(tempfile.gettempdir(), "simplyrocks_upgrade_test.db")
os.environ["PORTAL_DB_FILE"] = TEST_DB
if os.path.exists(TEST_DB):
    os.remove(TEST_DB)

from matchday import get_matchday_fixtures, london_today  # noqa: E402
from portal_core import DB_FILE, init_db  # noqa: E402
from portal_settings import migrate_portal_settings  # noqa: E402
from portal_themes import migrate_theme_schema, resolve_theme_payload  # noqa: E402
from team_themes import light_palette, palette_contrast_report  # noqa: E402
import appy  # noqa: E402,F401
from portal_core import app  # noqa: E402

# If another test module imported portal_core first, keep using that DB file.
TEST_DB = DB_FILE

LONDON = ZoneInfo("Europe/London")
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _login(client, username="upgrade_tester", admin=False):
    with client.session_transaction() as sess:
        sess["logged_in"] = True
        sess["username"] = username
        sess["is_admin"] = admin


def _today_utc_kickoff(hour_london=15):
    local = datetime.now(LONDON).replace(hour=hour_london, minute=0, second=0, microsecond=0)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)
        init_db()
        app.config["TESTING"] = True
        app.config["SESSION_COOKIE_SECURE"] = False
        self.client = app.test_client()
        _login(self.client)

    def _insert_follow_and_channel(self, username="upgrade_tester"):
        kickoff = _today_utc_kickoff()
        fixture = {
            "home": "Aston Villa",
            "away": "Chelsea",
            "home_id": 58,
            "away_id": 61,
            "utc_date": kickoff,
            "date": "Today",
            "time": "15:00",
            "competition": "Premier League",
            "channel": "UK: SKY SPORTS MAIN EVENT",
        }
        with sqlite3.connect(TEST_DB) as conn:
            conn.execute(
                """
                INSERT INTO sports_team_subscriptions
                    (username, team_id, team_name, league, next_fixture_json, next_channel)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (username, 58, "Aston Villa", "Premier League", json.dumps([fixture]), fixture["channel"]),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO live_channels (stream_id, name, category_name)
                VALUES (?, ?, ?)
                """,
                ("1001", "UK: SKY SPORTS MAIN EVENT", "UK Sky Sports"),
            )
            conn.commit()
        return fixture

    def test_portal_settings_migration_is_idempotent(self):
        legacy = os.path.join(tempfile.gettempdir(), "simplyrocks_legacy_settings.db")
        if os.path.exists(legacy):
            os.remove(legacy)
        conn = sqlite3.connect(legacy)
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
        migrate_portal_settings(conn)
        migrate_theme_schema(conn)
        migrate_portal_settings(conn)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(user_theme_preferences)")}
        self.assertIn("overlay_explicit", cols)
        keys = {row[0] for row in conn.execute("SELECT key FROM portal_settings")}
        self.assertTrue({"seasonal_overlay_mode", "service_status", "service_status_note"} <= keys)
        user = conn.execute("SELECT username FROM portal_users WHERE username='legacy_user'").fetchone()
        self.assertEqual(user[0], "legacy_user")
        conn.close()

    def test_matchday_banner_and_channel_detection(self):
        fixture = self._insert_follow_and_channel()
        matches = get_matchday_fixtures(TEST_DB, "upgrade_tester")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["home"], "Aston Villa")
        self.assertEqual(matches[0]["channel"], "UK: SKY SPORTS MAIN EVENT")
        self.assertEqual(str(matches[0]["stream_id"]), "1001")
        self.assertIn("channel=", matches[0]["watch_url"])
        self.assertEqual(london_today().isoformat(), datetime.now(LONDON).date().isoformat())

        api = self.client.get("/sports/matchday").get_json()
        self.assertTrue(api["success"])
        self.assertTrue(api["matchday"])
        self.assertEqual(api["primary"]["away"], "Chelsea")
        self.assertEqual(api["primary"]["stream_id"], "1001")

        html = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("matchday-banner", html)
        self.assertIn("Aston Villa vs Chelsea", html)
        self.assertIn("Watch Live", html)
        self.assertIn("Open in TV Player", html)
        self.assertIn("UK: SKY SPORTS MAIN EVENT", html)
        self.assertIn(fixture["channel"], html)

        lookup = self.client.get("/ios_player/lookup_channel?q=UK:%20SKY%20SPORTS%20MAIN%20EVENT").get_json()
        self.assertTrue(lookup["success"])
        self.assertEqual(str(lookup["stream_id"]), "1001")

    def test_matchday_ignores_fixtures_on_other_london_dates(self):
        tomorrow = (datetime.now(LONDON) + timedelta(days=1)).astimezone(timezone.utc)
        fixture = {
            "home": "Aston Villa",
            "away": "Chelsea",
            "utc_date": tomorrow.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "channel": "UK: SKY SPORTS MAIN EVENT",
        }
        with sqlite3.connect(TEST_DB) as conn:
            conn.execute(
                """
                INSERT INTO sports_team_subscriptions
                    (username, team_id, team_name, league, next_fixture_json, next_channel)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("upgrade_tester", 58, "Aston Villa", "Premier League", json.dumps([fixture]), fixture["channel"]),
            )
            conn.commit()
        self.assertEqual(get_matchday_fixtures(TEST_DB, "upgrade_tester"), [])
        html = self.client.get("/dashboard").get_data(as_text=True)
        self.assertNotIn('id="matchday-banner"', html)

    def test_admin_seasonal_switch_and_user_override(self):
        _login(self.client, "upgrade_tester", admin=True)
        saved = self.client.post("/admin/set_seasonal_overlay", json={
            "overlay_mode": "manual",
            "overlay_season": "christmas",
        }).get_json()
        self.assertTrue(saved["success"])
        self.assertEqual(saved["overlay"]["overlay_mode"], "manual")
        self.assertEqual(saved["overlay"]["overlay_active"], "christmas")

        _login(self.client, "upgrade_tester", admin=False)
        self.client.post("/account/theme", json={"theme_mode": "team", "theme_team_id": 58, "theme_team_name": "Aston Villa"})
        inherited = self.client.get("/account/theme").get_json()
        self.assertTrue(inherited["overlay_inherited"])
        self.assertEqual(inherited["overlay_source"], "admin")
        self.assertEqual(inherited["overlay_active"], "christmas")

        turned_off = self.client.post("/account/theme", json={"overlay_mode": "off"}).get_json()
        self.assertFalse(turned_off["overlay_inherited"])
        self.assertEqual(turned_off["overlay_source"], "user")
        self.assertIsNone(turned_off["overlay_active"])

        own = self.client.post("/account/theme", json={
            "overlay_mode": "manual",
            "overlay_season": "halloween",
        }).get_json()
        self.assertEqual(own["overlay_active"], "halloween")
        self.assertEqual(own["overlay_source"], "user")

        inherit_again = self.client.post("/account/theme", json={"overlay_mode": "inherit"}).get_json()
        self.assertTrue(inherit_again["overlay_inherited"])
        self.assertEqual(inherit_again["overlay_active"], "christmas")

        admin_html = None
        _login(self.client, "admin_user", admin=True)
        admin_page = self.client.get("/admin")
        self.assertEqual(admin_page.status_code, 200)
        admin_html = admin_page.get_data(as_text=True)
        self.assertIn("Site-wide seasonal overlay", admin_html)
        self.assertIn("/admin/set_seasonal_overlay", admin_html)
        self.assertIn("Live service status", admin_html)

    def test_service_status_pill_api_and_rendering(self):
        status = self.client.get("/service_status").get_json()
        self.assertTrue(status["success"])
        self.assertEqual(status["status"], "green")
        self.assertEqual(status["label"], "All Systems Operational")

        html = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("service-status-pill", html)
        self.assertIn("All Systems Operational", html)

        denied = app.test_client()
        _login(denied, "admin_user", admin=False)
        forbidden = denied.post("/admin/set_service_status", json={"status": "red", "note": "Nope"})
        self.assertEqual(forbidden.status_code, 403)

        _login(self.client, "admin_user", admin=True)
        saved = self.client.post("/admin/set_service_status", json={
            "status": "amber",
            "note": "Sky Sports EPG is delayed until 18:00",
        }).get_json()
        self.assertTrue(saved["success"])
        self.assertEqual(saved["service_status"]["status"], "amber")
        self.assertTrue(saved["service_status"]["show_note"])

        _login(self.client, "upgrade_tester", admin=False)
        amber = self.client.get("/service_status").get_json()
        self.assertEqual(amber["status"], "amber")
        self.assertEqual(amber["label"], "Minor Issues")
        dash = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("Minor Issues", dash)
        self.assertIn("Sky Sports EPG is delayed until 18:00", dash)
        self.assertIn("service-status-banner", dash)

        _login(self.client, "admin_user", admin=True)
        red = self.client.post("/admin/set_service_status", json={
            "status": "red",
            "note": "Portal maintenance this evening",
        }).get_json()
        self.assertEqual(red["service_status"]["label"], "Outage / Maintenance")

    def test_light_mode_theme_resolution(self):
        palette = light_palette()
        report = palette_contrast_report(palette)
        self.assertGreaterEqual(report["text_on_bg"], 4.5)
        self.assertGreaterEqual(report["text_on_surface"], 4.5)
        self.assertGreaterEqual(report["muted_on_surface"], 4.5)
        self.assertGreaterEqual(report["accent_text_on_accent"], 4.5)
        self.assertGreaterEqual(report["highlight_on_surface"], 3.0)

        switched = self.client.post("/account/theme", json={"theme_mode": "light"}).get_json()
        self.assertTrue(switched["success"])
        self.assertEqual(switched["theme_mode"], "light")
        self.assertEqual(switched["theme_name"], "Light")
        self.assertEqual(switched["palette"]["bg_surface"].lower(), "#ffffff")
        self.assertEqual(switched["palette"]["text"].lower(), "#0f172a")

        resolved = resolve_theme_payload(TEST_DB, "upgrade_tester")
        self.assertEqual(resolved["theme_mode"], "light")
        html = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn('data-theme="light"', html)
        self.assertIn("Light", html)

    def test_dashboard_renders_with_partials_intact(self):
        html = self.client.get("/dashboard").get_data(as_text=True)
        for marker in (
            'id="dash-home"',
            'id="dash-report"',
            'id="dash-player"',
            'id="dash-sports"',
            'id="dash-requests"',
            'id="dash-renew"',
            'id="dash-spotify"',
            'id="dash-refer"',
            'id="dash-suggestions"',
            'id="dash-downloads"',
            'id="dash-themes"',
            'id="dash-account"',
            'id="dash-sidebar"',
            'id="home-fixtures"',
            'id="themes-tab-root"',
            "/static/portal-theme.js",
            "bottom-tabs",
        ):
            self.assertIn(marker, html)
        partial_dir = os.path.join(REPO_ROOT, "templates", "dashboard")
        expected = [
            "_head_inner.html", "_body_start.html", "_banners.html", "_topbar.html",
            "_sidebar.html", "_content_start.html", "_home.html", "_report.html",
            "_player.html", "_sport.html", "_requests.html", "_billing.html",
            "_refer.html", "_suggestions.html", "_downloads.html", "_themes.html",
            "_account.html", "_content_end.html", "_modals.html", "_scripts.html",
            "_mobile_bar.html",
        ]
        for name in expected:
            self.assertTrue(os.path.exists(os.path.join(partial_dir, name)), name)
        with open(os.path.join(REPO_ROOT, "templates", "dashboard.html"), encoding="utf-8") as handle:
            shell = handle.read()
        self.assertIn("{% include 'dashboard/_home.html' %}", shell)
        self.assertLess(len(shell), 4000)

    def test_locked_dns_and_entry_file_unchanged(self):
        from portal_core import DEFAULT_DNS, RESELLER_PANEL_URL
        from routes_player import BACKUP_DNS
        self.assertEqual(DEFAULT_DNS, "http://simplyrocks.org:80")
        self.assertEqual(BACKUP_DNS, "http://simplyapple.xyz")
        self.assertEqual(RESELLER_PANEL_URL, "http://theservice.rocks")
        self.assertTrue(os.path.exists(os.path.join(REPO_ROOT, "appy.py")))
        self.assertFalse(os.path.exists(os.path.join(REPO_ROOT, "app.py")))


if __name__ == "__main__":
    unittest.main()
