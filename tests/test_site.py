"""Kiểm thử bản online chỉ dùng GitHub. Quan trọng nhất: không để lộ dữ liệu ở dạng đọc được."""
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

try:
    from monitor import site
except ImportError:  # Máy không cài cryptography.
    site = None

from monitor import db, notifier

SECRET_CHANNEL = "KenhBiMatXYZ"
SECRET_TITLE = "TieuDeBiMatABC"
CHANNEL_ID = "UC" + "a" * 22
PASSWORD = "mat-khau-thu"


@unittest.skipUnless(site, "Cần cryptography")
class SiteTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.conn = db.connect(Path(self.dir.name) / "m.db")
        self.addCleanup(self.conn.close)
        now = db.now_vn()
        with self.conn:
            self.conn.execute("INSERT INTO channels(channel_id,name,uploads_playlist) VALUES(?,?,'PL')", (CHANNEL_ID, SECRET_CHANNEL))
            self.conn.execute(
                "INSERT INTO videos(video_id,channel_id,title,published_at,first_seen,last_seen,status,status_changed)"
                " VALUES('vid1',?,?,'2026-11-01T00:00:00Z',?,?,?,?)", (CHANNEL_ID, SECRET_TITLE, now, now, db.IN_UPLOADS, now))
            self.conn.execute("INSERT INTO runs(run_id,started_at,finished_at) VALUES('r1',?,?)", (now, now))
            self.conn.execute("INSERT INTO scan_logs(at,run_id,channel_name,result) VALUES(?,'r1',?,'OK')", (now, SECRET_CHANNEL))
        self.out = Path(self.dir.name) / "_site"
        site.build_site(self.conn, self.out, PASSWORD)
        self.key = site.derive_key(PASSWORD, site.SITE_SALT)

    def read(self, name):
        return json.loads(site.unseal(self.key, (self.out / name).read_bytes()))

    def test_nothing_readable_in_published_files(self):
        for path in self.out.rglob("*"):
            if path.is_file():
                raw = path.read_bytes()
                for secret in (SECRET_CHANNEL, SECRET_TITLE, CHANNEL_ID, PASSWORD):
                    self.assertNotIn(secret.encode(), raw, path.name)

    def test_core_has_every_route_the_first_screen_needs(self):
        routes = self.read("core.enc")["routes"]
        for route in ("/api/status", "/api/overview", "/api/channels", "/api/channels?all=1",
                      "/api/hidden", "/api/daily", "/api/runs", "/api/settings"):
            self.assertIn(route, routes)
        self.assertTrue(routes["/api/status"]["static"])
        self.assertEqual(routes["/api/overview"]["public"], 1)

    def test_detail_routes_are_found_by_shard(self):
        for route in (f"/api/channel?id={CHANNEL_ID}", "/api/video?id=vid1", "/api/run-logs?run_id=r1",
                      f"/api/published?date={db.now_vn()[:10]}"):
            shard = self.read(f"s/{site.shard_of(route)}.enc")
            self.assertIn(route, shard)
        self.assertEqual(self.read(f"s/{site.shard_of('/api/video?id=vid1')}.enc")["/api/video?id=vid1"]["video"]["title"], SECRET_TITLE)

    def test_wrong_password_cannot_open(self):
        with self.assertRaises(Exception):
            site.unseal(site.derive_key("sai", site.SITE_SALT), (self.out / "core.enc").read_bytes())

    def test_index_is_relative_and_loads_login_first(self):
        html = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn('src="static.js"', html)
        self.assertIn('href="style.css"', html)
        self.assertNotIn('src="/app.js"', html)
        self.assertIn("Content-Security-Policy", html)
        self.assertTrue((self.out / ".nojekyll").exists())

    def test_probe_prints_only_counts(self):
        now = db.now_vn()
        with self.conn:
            self.conn.execute("UPDATE videos SET detail=?", (db.DETAIL_PRIVATE,))
        with mock.patch("builtins.print") as printed:
            site.print_probe(self.conn, checker=lambda _: db.DETAIL_PRIVATE)
        self.assertEqual(printed.call_args[0][0], "Kiểm tra phân loại: riêng tư 1/1, chưa rõ 0/1")

    def test_missing_password_stops(self):
        with self.assertRaises(SystemExit):
            site.derive_key("", site.SITE_SALT)


@unittest.skipUnless(site, "Cần cryptography")
class DatabaseStoreTest(unittest.TestCase):
    def test_refuses_to_start_without_saved_data(self):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "a/b"}), \
                mock.patch.object(site, "_gh", return_value='{"assets":[]}'), \
                tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(SystemExit):
                site.pull_database(Path(folder) / "x.db", PASSWORD)

    def test_seal_round_trip_uses_new_nonce(self):
        key = site.derive_key(PASSWORD, site.DB_SALT)
        first, second = site.seal(key, b"du lieu"), site.seal(key, b"du lieu")
        self.assertNotEqual(first, second)
        self.assertEqual(site.unseal(key, first), b"du lieu")

    def test_retention_keeps_recent_and_daily(self):
        today = datetime(2026, 11, 20)
        recent = [f"db-20261120-{h:02d}0000.enc" for h in range(23)]
        day_in_window = ["db-20261110-010000.enc", "db-20261110-020000.enc"]
        too_old = ["db-20261001-010000.enc"]
        deleted = site.assets_to_delete(recent + day_in_window + too_old, today)
        self.assertIn("db-20261120-220000.enc", set(recent) - set(deleted))
        self.assertIn("db-20261110-020000.enc", set(day_in_window) - set(deleted))

        many = [f"db-20261120-{h:02d}0000.enc" for h in range(24)] + day_in_window + too_old
        deleted = site.assets_to_delete(many, today)
        self.assertEqual(deleted, ["db-20261001-010000.enc", "db-20261110-010000.enc"])


class GithubNoticeTest(unittest.TestCase):
    ENV = {"MONITOR_NOTIFY_ISSUE": "1", "GITHUB_REPOSITORY": "a/b", "GITHUB_TOKEN": "t"}

    def test_public_notice_never_contains_channel_details(self):
        calls = []

        def fake_api(method, path, payload=None):
            calls.append((method, path, payload))
            return [{"number": 7, "title": notifier.ISSUE_TITLE}] if method == "GET" else {}

        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(notifier, "_github_api", fake_api):
            self.assertTrue(notifier.send("3 video vừa bị ẩn ở 1 kênh", f"{SECRET_CHANNEL}: 3", "https://x/#hidden"))
        self.assertEqual(calls[-1][1], "/issues/7/comments")
        self.assertNotIn(SECRET_CHANNEL, json.dumps(calls, ensure_ascii=False))
        self.assertIn("3 video vừa bị ẩn", calls[-1][2]["body"])

    def test_creates_issue_when_none_is_open(self):
        calls = []

        def fake_api(method, path, payload=None):
            calls.append((method, path))
            return [] if method == "GET" else {}

        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(notifier, "_github_api", fake_api):
            self.assertTrue(notifier.send("Tiêu đề", "chi tiết", ""))
        self.assertEqual(calls[-1], ("POST", "/issues"))


if __name__ == "__main__":
    unittest.main()
