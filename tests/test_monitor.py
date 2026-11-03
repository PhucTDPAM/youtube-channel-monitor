import os
import tempfile
import unittest
from pathlib import Path

from monitor import db, maintenance, notifier, reports, scanner
from monitor.importer import vn_time
from monitor.youtube import QuotaExceeded, YouTubeError, classify_playability, parse_channel_input

CID = "UC" + "a" * 22
OTHER = "UC" + "b" * 22


class FakeClient:
    def __init__(self):
        self.uploads_by_playlist = {}
        self.public = set()
        self.fail = {}
        self.views = {}
        self.channel_views = {}
        self.stats_error = None
        self.stats_requests = []

    def channels(self, ids):
        return {i: {"channel_id": i, "name": "Kênh " + i[-1], "uploads_playlist": "UU" + i[2:]} for i in ids}

    def uploads(self, playlist):
        if playlist in self.fail:
            raise self.fail[playlist]
        return self.uploads_by_playlist.get(playlist, [])

    def public_ids(self, ids):
        return self.public & set(ids)

    def video_stats(self, ids):
        if self.stats_error:
            raise self.stats_error
        self.stats_requests.append(sorted(ids))
        return {i: {"views": self.views[i], "likes": 1, "comments": 2} for i in ids if i in self.views}

    def channel_stats(self, ids):
        if self.stats_error:
            raise self.stats_error
        return {i: {"subscribers": 10, "total_views": self.channel_views[i], "video_count": 1}
                for i in ids if i in self.channel_views}


def video(video_id, published="2026-11-01T00:00:00Z", title=None):
    return {"video_id": video_id, "title": title or video_id, "published_at": published}


class ScannerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.dir.name) / "t.db")
        with self.conn:
            self.conn.execute("INSERT INTO channels(channel_id,name,active) VALUES(?,?,1)", (CID, "A"))
        self.client = FakeClient()
        self.playlist = "UU" + CID[2:]
        self.clock = "2026-11-01 12:00:00"
        self.details = []

    def tearDown(self):
        self.conn.close()
        self.dir.cleanup()

    def scan(self, at=None):
        if at:
            self.clock = at

        def checker(video_id):
            self.details.append(video_id)
            return db.DETAIL_PRIVATE

        return scanner.run_scan(self.client, conn=self.conn, detail_checker=checker, now_fn=lambda: self.clock)

    def status(self, video_id):
        return self.conn.execute("SELECT * FROM videos WHERE video_id=?", (video_id,)).fetchone()

    def events(self, kind):
        return self.conn.execute("SELECT * FROM changes WHERE type=?", (kind,)).fetchall()

    def test_first_scan_is_baseline_not_new(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("v2")]
        run_id = self.scan()
        self.assertEqual(self.events(db.NEW), [])
        run = self.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        self.assertEqual((run["new_count"], run["channels_ok"]), (0, 1))
        self.assertEqual(self.status("v1")["status"], db.IN_UPLOADS)

    def test_new_video_counted_and_late_detection_excluded(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.scan()
        self.client.uploads_by_playlist[self.playlist] = [
            video("v1"),
            video("fresh", "2026-11-02T00:00:00Z"),
            video("old", "2026-06-01T00:00:00Z"),
        ]
        run_id = self.scan("2026-11-02 12:00:00")
        flags = {e["video_id"]: e["is_baseline"] for e in self.events(db.NEW)}
        self.assertEqual(flags, {"fresh": 0, "old": 1})
        self.assertEqual(self.conn.execute("SELECT new_count FROM runs WHERE run_id=?", (run_id,)).fetchone()[0], 1)
        day = reports.daily(self.conn)["days"][0]
        self.assertEqual((day["new"], day["baseline"]), (1, 1))

    def test_last_seen_refreshes_every_scan(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.scan()
        self.scan("2026-11-01 13:00:00")
        self.assertEqual(self.status("v1")["last_seen"], "2026-11-01 13:00:00")

    def test_hide_then_reappear(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("v2")]
        self.scan()
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.scan("2026-11-01 13:00:00")
        hidden = self.status("v2")
        self.assertEqual((hidden["status"], hidden["hidden_since"], hidden["detail"]),
                         (db.UNAVAILABLE, "2026-11-01 13:00:00", db.DETAIL_PRIVATE))
        self.assertEqual(hidden["last_seen"], "2026-11-01 12:00:00")
        self.assertEqual(reports.overview(self.conn)["new_hidden"], 1)

        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("v2")]
        self.scan("2026-11-01 14:00:00")
        back = self.status("v2")
        self.assertEqual((back["status"], back["hidden_since"], back["detail"]), (db.IN_UPLOADS, None, None))
        self.assertEqual(len(self.events(db.REAPPEARED)), 1)

    def test_public_but_not_in_uploads_is_not_private(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("v2")]
        self.scan()
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.client.public = {"v2"}
        self.scan("2026-11-01 13:00:00")
        self.assertEqual(self.status("v2")["status"], db.PUBLIC_NOT_LISTED)
        self.assertEqual(self.details, [])

    def test_status_flap_keeps_hidden_since_and_single_hide_event(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("v2")]
        self.scan()
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.scan("2026-11-01 13:00:00")
        self.client.public = {"v2"}
        self.scan("2026-11-01 14:00:00")
        self.client.public = set()
        self.scan("2026-11-01 15:00:00")
        self.assertEqual(self.status("v2")["hidden_since"], "2026-11-01 13:00:00")
        self.assertEqual(len(self.events(db.UNAVAILABLE)), 1)
        self.assertEqual(len(self.events(db.STATUS_CHANGED)), 2)
        self.assertEqual(reports.daily(self.conn)["days"][0]["hidden"], 1)

    def test_api_error_does_not_mark_videos_hidden(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.scan()
        self.client.fail[self.playlist] = YouTubeError("YouTube API lỗi 500")
        run_id = self.scan("2026-11-01 13:00:00")
        self.assertEqual(self.status("v1")["status"], db.IN_UPLOADS)
        channel = self.conn.execute("SELECT * FROM channels").fetchone()
        self.assertEqual((channel["last_scan_status"], channel["last_error"]), ("ERROR", "YouTube API lỗi 500"))
        self.assertEqual(channel["last_scan_at"], "2026-11-01 12:00:00")
        self.assertEqual(self.conn.execute("SELECT channels_error FROM runs WHERE run_id=?", (run_id,)).fetchone()[0], 1)

    def test_quota_stops_run_and_marks_remaining_channels(self):
        with self.conn:
            self.conn.execute("INSERT INTO channels(channel_id,name,active) VALUES(?,?,1)", (OTHER, "B"))
        self.client.fail[self.playlist] = QuotaExceeded("hết quota")
        run_id = self.scan()
        run = self.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        self.assertEqual((run["channels_ok"], run["channels_error"], run["note"]), (0, 2, "hết quota"))

    def test_inactive_channel_excluded_from_totals(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("v2")]
        self.scan()
        with self.conn:
            self.conn.execute("UPDATE channels SET active=0 WHERE channel_id=?", (CID,))
        overview = reports.overview(self.conn)
        self.assertEqual((overview["public"], overview["channels_active"]), (0, 0))

    def test_manual_total_reconciliation(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.scan()
        with self.conn:
            self.conn.execute("UPDATE channels SET manual_total=10, manual_total_since='2026-11-01 12:30:00'")
        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("v2", "2026-11-01T06:00:00Z")]
        self.scan("2026-11-01 13:00:00")
        row = reports.channels(self.conn)[0]
        self.assertEqual((row["total"], row["unreconciled"], row["total_warning"]), (11, 9, False))
        with self.conn:
            self.conn.execute("UPDATE channels SET manual_total=0")
        row = reports.channels(self.conn)[0]
        self.assertEqual((row["unreconciled"], row["total_warning"]), (0, True))

    def test_channel_detail_separates_hidden_and_recent(self):
        self.client.uploads_by_playlist[self.playlist] = [
            video("old", "2026-10-01T00:00:00Z"), video("newer", "2026-10-20T00:00:00Z"), video("gone")]
        self.scan()
        self.client.uploads_by_playlist[self.playlist] = [
            video("old", "2026-10-01T00:00:00Z"), video("newer", "2026-10-20T00:00:00Z")]
        self.scan("2026-11-01 13:00:00")
        detail = reports.channel_detail(self.conn, CID)
        self.assertEqual([v["video_id"] for v in detail["hidden"]], ["gone"])
        self.assertEqual(detail["hidden"][0]["is_new"], 1)
        self.assertEqual([v["video_id"] for v in detail["recent"]], ["newer", "old"])
        self.assertEqual(detail["channel"]["hidden_count"], 1)
        self.assertIsNone(reports.channel_detail(self.conn, "UCkhongco"))

    def test_published_on_uses_vietnam_day(self):
        self.client.uploads_by_playlist[self.playlist] = [
            video("before", "2026-11-01T16:59:59Z"),
            video("start", "2026-11-01T17:00:00Z"),
            video("end", "2026-11-02T16:59:59Z"),
            video("after", "2026-11-02T17:00:00Z"),
        ]
        self.scan("2026-11-03 09:00:00")
        got = {v["video_id"] for v in reports.published_on(self.conn, "2026-11-02")["videos"]}
        self.assertEqual(got, {"start", "end"})


class StatsTest(ScannerTest):
    def rows(self, video_id):
        return [r["views"] for r in self.conn.execute("SELECT views FROM video_stats WHERE video_id=? ORDER BY id", (video_id,))]

    def test_history_only_grows_when_numbers_change(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1", "2026-11-01T00:00:00Z")]
        self.client.views = {"v1": 100}
        self.scan()
        self.scan("2026-11-01 13:00:00")
        self.client.views = {"v1": 150}
        self.scan("2026-11-01 14:00:00")
        self.assertEqual(self.rows("v1"), [100, 150])
        row = self.status("v1")
        self.assertEqual((row["views"], row["stats_at"]), (150, "2026-11-01 14:00:00"))

    def test_old_video_is_fetched_less_often(self):
        self.client.uploads_by_playlist[self.playlist] = [
            video("old", "2026-01-01T00:00:00Z"), video("fresh", "2026-11-01T00:00:00Z")]
        self.client.views = {"old": 1, "fresh": 2}
        self.scan()
        self.client.stats_requests.clear()
        self.scan("2026-11-01 13:00:00")
        self.assertEqual(self.client.stats_requests, [["fresh"]])
        self.client.stats_requests.clear()
        self.scan("2026-11-01 18:00:00")
        self.assertEqual(self.client.stats_requests, [["fresh", "old"]])

    def test_hidden_video_keeps_last_views_and_is_not_requested(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("v2")]
        self.client.views = {"v1": 1, "v2": 500}
        self.scan()
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.client.stats_requests.clear()
        self.scan("2026-11-01 13:00:00")
        self.assertEqual(self.status("v2")["views"], 500)
        self.assertNotIn("v2", self.client.stats_requests[0])
        self.assertEqual(reports.hidden_videos(self.conn)[0]["views"], 500)

    def test_stats_failure_keeps_scan_result_and_writes_note(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.client.stats_error = YouTubeError("YouTube API lỗi 500")
        run_id = self.scan()
        run = self.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        self.assertEqual((run["channels_ok"], run["channels_error"]), (1, 0))
        self.assertIn("Không lấy được lượt xem", run["note"])
        self.assertEqual(self.status("v1")["status"], db.IN_UPLOADS)

    def test_growth_and_video_detail(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1", "2026-11-01T00:00:00Z")]
        self.client.views = {"v1": 100}
        self.client.channel_views = {CID: 1000}
        self.scan("2020-01-01 12:00:00")
        self.client.views = {"v1": 175}
        self.client.channel_views = {CID: 1075}
        self.scan(db.now_vn())
        detail = reports.channel_detail(self.conn, CID)
        self.assertEqual(detail["growing"][0]["growth"], 75)
        self.assertEqual(detail["channel"]["views_24h"], 75)
        self.assertEqual([h["total_views"] for h in detail["history"]], [1000, 1075])
        self.assertEqual([h["views"] for h in reports.video_detail(self.conn, "v1")["history"]], [100, 175])
        self.assertIsNone(reports.video_detail(self.conn, "khongco"))

    def test_thin_stats_keeps_last_of_old_days_only(self):
        with self.conn:
            for at, value in [("2026-01-01 08:00:00", 1), ("2026-01-01 20:00:00", 2), ("2026-10-30 08:00:00", 3), ("2026-10-30 20:00:00", 4)]:
                self.conn.execute("INSERT INTO video_stats(video_id,at,views) VALUES('v',?,?)", (at, value))
        maintenance.thin_stats(self.conn, "2026-11-01 00:00:00")
        self.assertEqual(self.rows("v"), [2, 3, 4])


class NotifierTest(ScannerTest):
    def hide_two(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("v2"), video("v3")]
        self.scan()
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        return self.scan("2026-11-01 13:00:00")

    def test_hidden_message_and_click_target(self):
        run_id = self.hide_two()
        sent = []
        self.assertTrue(notifier.notify_run(self.conn, run_id, "http://x", lambda *a: sent.append(a) or True))
        self.assertEqual(sent, [("2 video vừa bị ẩn ở 1 kênh", "Kênh a: 2", "http://x/#hidden/new")])

    def test_quiet_when_nothing_happened(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.assertIsNone(notifier.build_message(self.conn, self.scan()))

    def test_setting_disables_hidden_alert(self):
        run_id = self.hide_two()
        notifier.set_setting(self.conn, "notify_hidden", False)
        self.assertIsNone(notifier.build_message(self.conn, run_id))

    def test_new_videos_silent_by_default_then_enabled(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.scan()
        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("v2", "2026-11-01T04:00:00Z")]
        run_id = self.scan("2026-11-01 13:00:00")
        self.assertIsNone(notifier.build_message(self.conn, run_id))
        notifier.set_setting(self.conn, "notify_new", True)
        self.assertEqual(notifier.build_message(self.conn, run_id)[0], "1 video mới ở 1 kênh")

    def test_error_alert_only_when_it_starts(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.scan()
        self.client.fail[self.playlist] = YouTubeError("lỗi")
        first = self.scan("2026-11-01 13:00:00")
        second = self.scan("2026-11-01 14:00:00")
        self.assertEqual(notifier.build_message(self.conn, first)[0], "1 kênh quét lỗi")
        self.assertIsNone(notifier.build_message(self.conn, second))

    def test_baseline_events_are_not_reported_as_new(self):
        self.client.uploads_by_playlist[self.playlist] = [video("v1")]
        self.scan()
        self.client.uploads_by_playlist[self.playlist] = [video("v1"), video("cu", "2026-01-01T00:00:00Z")]
        notifier.set_setting(self.conn, "notify_new", True)
        self.assertIsNone(notifier.build_message(self.conn, self.scan("2026-11-01 13:00:00")))


class MaintenanceTest(unittest.TestCase):
    def test_backup_daily_and_prune(self):
        with tempfile.TemporaryDirectory() as folder:
            old = os.environ.get("MONITOR_DB")
            os.environ["MONITOR_DB"] = str(Path(folder) / "m.db")
            try:
                conn = db.connect()
                with conn:
                    conn.execute("INSERT INTO channels(channel_id,name) VALUES('UCx','K')")
                for day in range(1, 18):
                    self.assertIsNotNone(maintenance.backup(conn, f"2026-10-{day:02d}"))
                self.assertIsNone(maintenance.backup(conn, "2026-10-17"))
                files = sorted(p.name for p in maintenance.backup_dir().glob("*.db"))
                self.assertEqual((len(files), files[0], files[-1]), (14, "monitor-2026-10-04.db", "monitor-2026-10-17.db"))
                copy = db.connect(maintenance.backup_dir() / files[-1])
                self.assertEqual(copy.execute("SELECT name FROM channels").fetchone()[0], "K")
                copy.close()
                conn.close()
            finally:
                if old is None:
                    os.environ.pop("MONITOR_DB", None)
                else:
                    os.environ["MONITOR_DB"] = old


class MigrationTest(unittest.TestCase):
    def test_existing_database_gets_new_columns(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.db"
            raw = sqlite3.connect(path)
            raw.execute("""CREATE TABLE videos (video_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, title TEXT, published_at TEXT,
                first_seen TEXT, last_seen TEXT, status TEXT NOT NULL, status_changed TEXT, hidden_since TEXT,
                detail TEXT, detail_checked_at TEXT)""")
            raw.execute("INSERT INTO videos(video_id,channel_id,status) VALUES('v','c','IN_UPLOADS')")
            raw.commit(); raw.close()
            conn = db.connect(path)
            row = conn.execute("SELECT views, stats_at, status FROM videos").fetchone()
            self.assertEqual((row["views"], row["stats_at"], row["status"]), (None, None, "IN_UPLOADS"))
            conn.close()


class HelpersTest(unittest.TestCase):
    def test_classify_playability(self):
        self.assertEqual(classify_playability("LOGIN_REQUIRED", "Private video"), db.DETAIL_PRIVATE)
        self.assertEqual(classify_playability("ERROR", "Video unavailable"), db.DETAIL_REMOVED)
        self.assertEqual(classify_playability("UNPLAYABLE", "Video unavailable"), db.DETAIL_UNKNOWN)
        self.assertEqual(classify_playability("LOGIN_REQUIRED", "Sign in to confirm your age"), db.DETAIL_UNKNOWN)

    def test_parse_channel_input(self):
        self.assertEqual(parse_channel_input(CID), (CID, None))
        self.assertEqual(parse_channel_input("https://www.youtube.com/channel/" + CID + "/videos"), (CID, None))
        self.assertEqual(parse_channel_input("https://youtube.com/@BonBon.TV"), (None, "BonBon.TV"))
        self.assertEqual(parse_channel_input("rác"), (None, None))

    def test_vn_time(self):
        self.assertEqual(vn_time("02-11-2026 14:42"), "2026-11-02 14:42:00")
        self.assertEqual(vn_time("2026-11-02 14:42:01"), "2026-11-02 14:42:01")


if __name__ == "__main__":
    unittest.main()
