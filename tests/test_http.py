"""Kiểm thử qua HTTP thật: YouTubeClient với API giả và các endpoint của web server."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from monitor import db, server, youtube

CID = "UC" + "a" * 22


class FakeApi(BaseHTTPRequestHandler):
    seen_keys = []
    quota = False

    def log_message(self, *args):
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        FakeApi.seen_keys.append((self.headers.get("X-Goog-Api-Key"), "key" in query))
        if FakeApi.quota:
            return self._send(403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})
        if url.path.endswith("/playlistItems"):
            if query["playlistId"] == "UUempty":
                return self._send(404, {"error": {"errors": [{"reason": "playlistNotFound"}]}})
            if query["playlistId"] == "UUbroken" and query.get("pageToken"):
                return self._send(400, {"error": {"errors": [{"reason": "badRequest"}]}})
            page = query.get("pageToken", "1")
            payload = {"items": [{
                "contentDetails": {"videoId": f"v{page}", "videoPublishedAt": "2026-11-01T00:00:00Z"},
                "snippet": {"title": f"Tiêu đề {page}"},
            }]}
            if page == "1":
                payload["nextPageToken"] = "2"
            return self._send(200, payload)
        if url.path.endswith("/videos") and query.get("part") == "statistics":
            return self._send(200, {"items": [{"id": "pub", "statistics": {"viewCount": "12", "likeCount": "3"}}]})
        if url.path.endswith("/channels") and query.get("part") == "statistics":
            return self._send(200, {"items": [{"id": CID, "statistics": {
                "viewCount": "900", "hiddenSubscriberCount": True, "subscriberCount": "0", "videoCount": "7"}}]})
        if url.path.endswith("/videos"):
            items = [{"id": "pub", "status": {"privacyStatus": "public"}},
                     {"id": "unl", "status": {"privacyStatus": "unlisted"}}]
            wanted = query["id"].split(",")
            return self._send(200, {"items": [i for i in items if i["id"] in wanted]})
        if url.path.endswith("/channels"):
            return self._send(200, {"items": [{
                "id": CID, "snippet": {"title": "Kênh A"},
                "contentDetails": {"relatedPlaylists": {"uploads": "UU" + CID[2:]}},
            }]})
        self._send(404, {})


class ClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.old_api = youtube.API
        youtube.API = f"http://127.0.0.1:{cls.httpd.server_port}/"
        cls.client = youtube.YouTubeClient("secret-key")

    @classmethod
    def tearDownClass(cls):
        youtube.API = cls.old_api
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        FakeApi.quota = False
        FakeApi.seen_keys = []

    def test_uploads_follows_pages_and_key_stays_out_of_url(self):
        items = self.client.uploads("UUok")
        self.assertEqual([i["video_id"] for i in items], ["v1", "v2"])
        self.assertEqual(items[0]["title"], "Tiêu đề 1")
        self.assertTrue(FakeApi.seen_keys)
        self.assertTrue(all(key == "secret-key" and not in_url for key, in_url in FakeApi.seen_keys))

    def test_empty_channel_returns_no_videos(self):
        self.assertEqual(self.client.uploads("UUempty"), [])

    def test_failure_mid_pagination_raises_instead_of_partial_list(self):
        with self.assertRaises(youtube.YouTubeError) as ctx:
            self.client.uploads("UUbroken")
        self.assertNotIn("secret-key", str(ctx.exception))

    def test_quota_raises_specific_error(self):
        FakeApi.quota = True
        with self.assertRaises(youtube.QuotaExceeded):
            self.client.uploads("UUok")

    def test_public_ids_ignores_unlisted_and_missing(self):
        self.assertEqual(self.client.public_ids(["pub", "unl", "gone"]), {"pub"})

    def test_statistics_parsing(self):
        self.assertEqual(self.client.video_stats(["pub"]), {"pub": {"views": 12, "likes": 3, "comments": None}})
        self.assertEqual(self.client.channel_stats([CID]),
                         {CID: {"subscribers": None, "total_views": 900, "video_count": 7}})

    def test_channels_lookup(self):
        self.assertEqual(self.client.channels([CID])[CID]["uploads_playlist"], "UU" + CID[2:])
        self.assertEqual(self.client.channel_by_handle("kenh")["channel_id"], CID)


class ScanClient:
    def channels(self, ids):
        return {i: {"channel_id": i, "name": "Kênh A", "uploads_playlist": "UU" + i[2:]} for i in ids}

    def uploads(self, playlist):
        return [{"video_id": "v1", "title": "T", "published_at": "2026-11-01T00:00:00Z"}]

    def public_ids(self, ids):
        return set()

    def video_stats(self, ids):
        return {i: {"views": 5, "likes": 1, "comments": 0} for i in ids}

    def channel_stats(self, ids):
        return {i: {"subscribers": 9, "total_views": 50, "video_count": 1} for i in ids}


class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.old_db = os.environ.get("MONITOR_DB")
        os.environ["MONITOR_DB"] = str(Path(cls.dir.name) / "web.db")
        db.connect().close()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        if cls.old_db is None:
            os.environ.pop("MONITOR_DB", None)
        else:
            os.environ["MONITOR_DB"] = cls.old_db
        cls.dir.cleanup()

    def setUp(self):
        server.State.client = None
        server.State.password = None

    def call(self, path, method="GET", body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        merged = {"Content-Type": "application/json"} if body is not None else {}
        merged.update(headers or {})
        request = urllib.request.Request(self.base + path, data=data, method=method, headers=merged)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                raw = response.read()
                return response.status, raw
        except urllib.error.HTTPError as err:
            return err.code, err.read()

    def test_01_pages_and_static_whitelist(self):
        self.assertEqual(self.call("/")[0], 200)
        self.assertEqual(self.call("/app.js")[0], 200)
        self.assertEqual(self.call("/../monitor/db.py")[0], 404)
        for path in ("overview", "channels", "hidden", "daily", "published", "runs", "status"):
            self.assertEqual(self.call(f"/api/{path}")[0], 200, path)
        self.assertEqual(self.call("/api/published?date=xxx")[0], 400)

    def test_02_add_toggle_and_edit_channel(self):
        self.assertEqual(self.call("/api/channels", "POST", {"input": "rác"})[0], 400)
        self.assertEqual(self.call("/api/channels", "POST", {"input": "@kenh"})[0], 409)
        self.assertEqual(self.call("/api/channels", "POST", {"input": "https://youtube.com/channel/" + CID})[0], 201)
        self.assertEqual(self.call(f"/api/channels/{CID}", "PATCH", {"manual_total": -1})[0], 400)
        self.assertEqual(self.call(f"/api/channels/{CID}", "PATCH", {"manual_total": 12})[0], 200)
        row = json.loads(self.call("/api/channels")[1])[0]
        self.assertEqual((row["manual_total"], row["total"]), (12, 12))
        self.assertIsNotNone(row["manual_total_since"])
        self.assertEqual(self.call(f"/api/channels/{CID}", "PATCH", {"active": False})[0], 200)
        self.assertEqual(json.loads(self.call("/api/channels")[1]), [])
        self.assertEqual(self.call(f"/api/channels/{CID}", "PATCH", {"active": True})[0], 200)

    def test_03_scan_requires_key_then_runs(self):
        self.assertEqual(self.call("/api/scan", "POST", {})[0], 409)
        server.State.client = ScanClient()
        self.assertEqual(self.call("/api/scan", "POST", {})[0], 202)
        for _ in range(100):
            status = json.loads(self.call("/api/status")[1])
            if not status["scanning"]:
                break
            time.sleep(0.05)
        overview = json.loads(self.call("/api/overview")[1])
        self.assertEqual((overview["public"], overview["latest_run"]["trigger"]), (1, "manual"))

    def test_04_stats_and_video_page(self):
        status, raw = self.call("/api/video?id=v1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["video"]["views"], 5)
        self.assertEqual(self.call("/api/video?id=khongco")[0], 404)
        detail = json.loads(self.call(f"/api/channel?id={CID}")[1])
        self.assertEqual(detail["channel"]["subscribers"], 9)

    def test_05_settings_api(self):
        settings = json.loads(self.call("/api/settings")[1])
        self.assertTrue(settings["notify_hidden"])
        self.assertFalse(settings["notify_new"])
        self.assertEqual(self.call("/api/settings", "PATCH", {"notify_new": True})[0], 200)
        self.assertTrue(json.loads(self.call("/api/settings")[1])["notify_new"])
        self.assertEqual(self.call("/api/settings", "PATCH", {"notify_new": "yes"})[0], 400)
        self.assertEqual(self.call("/api/settings", "PATCH", {"khac": True})[0], 400)
        self.assertEqual(self.call("/api/settings", "PATCH", {"notify_new": True}, {"Origin": "https://evil.example"})[0], 403)

    def test_06_second_server_cannot_share_port(self):
        first = server.MonitorServer(("127.0.0.1", 0), server.Handler)
        try:
            with self.assertRaises(OSError):
                server.MonitorServer(("127.0.0.1", first.server_port), server.Handler)
        finally:
            first.server_close()

    def test_07_schedule_catches_up_after_gap(self):
        server.State.client = ScanClient()
        server.State.interval = 60
        before = json.loads(self.call("/api/runs")[1])
        conn = db.connect()
        with conn:
            conn.execute("UPDATE runs SET started_at='2020-01-01 00:00:00'")
        conn.close()
        server.background_tick()
        for _ in range(100):
            if not json.loads(self.call("/api/status")[1])["scanning"] and len(json.loads(self.call("/api/runs")[1])) > len(before):
                break
            time.sleep(0.05)
        runs = json.loads(self.call("/api/runs")[1])
        self.assertEqual(len(runs), len(before) + 1)
        self.assertEqual(runs[0]["trigger"], "schedule")
        server.background_tick()
        self.assertEqual(len(json.loads(self.call("/api/runs")[1])), len(runs))

    def test_csrf_and_host_guard(self):
        self.assertEqual(self.call("/api/scan", "POST", {}, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call("/api/overview", headers={"Host": "evil.example"})[0], 403)

    def test_password_required_when_set(self):
        import base64
        server.State.password = "mat-khau"
        self.assertEqual(self.call("/")[0], 401)
        good = base64.b64encode(b"admin:mat-khau").decode()
        bad = base64.b64encode(b"admin:sai").decode()
        self.assertEqual(self.call("/", headers={"Authorization": "Basic " + bad})[0], 401)
        self.assertEqual(self.call("/", headers={"Authorization": "Basic " + good})[0], 200)


if __name__ == "__main__":
    unittest.main()
