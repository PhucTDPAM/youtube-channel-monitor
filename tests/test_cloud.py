"""Kiểm thử phần chạy online. FakeTurso mô phỏng giao thức HTTP của Turso trên SQLite thật."""
import base64
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from monitor import db, maintenance, notifier, reports, scanner, server
from monitor.turso import TursoConnection, TursoError


def _to_cell(value):
    if value is None:
        return {"type": "null"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    return {"type": "text", "value": value}


def _from_cell(cell):
    if cell["type"] == "null":
        return None
    if cell["type"] == "integer":
        return int(cell["value"])
    return cell["value"]


class FakeTurso(BaseHTTPRequestHandler):
    path_db = None
    streams = {}
    requests_seen = []
    next_status = []

    def log_message(self, *args):
        pass

    def _run(self, conn, stmt):
        if "named_args" in stmt:
            params = {a["name"]: _from_cell(a["value"]) for a in stmt["named_args"]}
        else:
            params = [_from_cell(a) for a in stmt.get("args", [])]
        cursor = conn.execute(stmt["sql"], params)
        cols = [{"name": d[0]} for d in cursor.description or []]
        rows = [[_to_cell(v) for v in row] for row in cursor.fetchall()]
        return {"cols": cols, "rows": rows, "affected_row_count": max(cursor.rowcount, 0)}

    def do_POST(self):
        if self.headers.get("Authorization") != "Bearer secret":
            self.send_error(401)
            return
        if FakeTurso.next_status:
            self.send_error(FakeTurso.next_status.pop(0))
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeTurso.requests_seen.append(body)
        baton = body.get("baton")
        conn = FakeTurso.streams.pop(baton, None) or sqlite3.connect(FakeTurso.path_db, isolation_level=None, check_same_thread=False, timeout=5)
        results, closed = [], False
        for request in body["requests"]:
            if request["type"] == "close":
                closed = True
                results.append({"type": "ok", "response": {"type": "close"}})
            elif request["type"] == "execute":
                try:
                    results.append({"type": "ok", "response": {"type": "execute", "result": self._run(conn, request["stmt"])}})
                except sqlite3.Error as err:
                    results.append({"type": "error", "error": {"message": str(err)}})
            else:
                outcomes, errors = [], []
                for index, step in enumerate(request["batch"]["steps"]):
                    condition = step.get("condition")
                    if condition and errors[condition["step"]] is not None or (condition and outcomes[condition["step"]] is None):
                        outcomes.append(None)
                        errors.append(None)
                        continue
                    try:
                        outcomes.append(self._run(conn, step["stmt"]))
                        errors.append(None)
                    except sqlite3.Error as err:
                        outcomes.append(None)
                        errors.append({"message": str(err)})
                results.append({"type": "ok", "response": {"type": "batch", "result": {
                    "step_results": outcomes, "step_errors": errors}}})
        new_baton = None
        if closed:
            if conn.in_transaction:
                conn.rollback()
            conn.close()
        else:
            new_baton = f"b{len(FakeTurso.requests_seen)}"
            FakeTurso.streams[new_baton] = conn
        data = json.dumps({"baton": new_baton, "base_url": None, "results": results}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class TursoCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeTurso)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        FakeTurso.path_db = str(Path(self.dir.name) / "remote.db")
        FakeTurso.requests_seen = []
        FakeTurso.streams = {}
        FakeTurso.next_status = []
        self.conn = TursoConnection(self.url, "secret")
        db.ensure_remote_schema(self.conn)
        FakeTurso.requests_seen = []

    def remote(self, sql, *params):
        conn = sqlite3.connect(FakeTurso.path_db)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


class ConnectionTest(TursoCase):
    def test_rows_behave_like_sqlite(self):
        with self.conn:
            self.conn.execute("INSERT INTO channels(channel_id,name,manual_total) VALUES(?,?,?)", ("UC1", "Kênh Một", 2.5))
        row = self.conn.execute("SELECT channel_id,name,active,manual_total,last_error FROM channels").fetchone()
        self.assertEqual(row["name"], "Kênh Một")
        self.assertEqual(row[0], "UC1")
        self.assertEqual(row["active"], 1)
        self.assertEqual(row["manual_total"], 2.5)
        self.assertEqual(dict(row)["last_error"], None)

    def test_named_parameters(self):
        with self.conn:
            self.conn.execute("INSERT INTO channels(channel_id) VALUES('UC1')")
        rows = self.conn.execute("SELECT channel_id FROM channels WHERE channel_id=:id", {"id": "UC1"}).fetchall()
        self.assertEqual(len(rows), 1)

    def test_writes_are_sent_once_at_commit(self):
        with self.conn:
            for index in range(50):
                self.conn.execute("INSERT INTO channels(channel_id) VALUES(?)", (f"UC{index}",))
            self.assertEqual(FakeTurso.requests_seen, [])
        self.assertEqual(len(FakeTurso.requests_seen), 1)
        self.assertEqual(self.remote("SELECT COUNT(*) FROM channels"), [(50,)])

    def test_failed_statement_rolls_back_everything(self):
        with self.assertRaises(TursoError):
            with self.conn:
                self.conn.execute("INSERT INTO channels(channel_id) VALUES('UC1')")
                self.conn.execute("INSERT INTO khong_co(x) VALUES(1)")
        self.assertEqual(self.remote("SELECT COUNT(*) FROM channels"), [(0,)])

    def test_failure_in_later_chunk_rolls_back_earlier_chunks(self):
        conn = TursoConnection(self.url, "secret", chunk_size=3)
        with self.assertRaises(TursoError):
            with conn:
                for index in range(7):
                    conn.execute("INSERT INTO channels(channel_id) VALUES(?)", (f"UC{index}",))
                conn.execute("INSERT INTO khong_co(x) VALUES(1)")
        self.assertEqual(self.remote("SELECT COUNT(*) FROM channels"), [(0,)])

    def test_large_commit_is_split_but_atomic(self):
        conn = TursoConnection(self.url, "secret", chunk_size=3)
        with conn:
            for index in range(10):
                conn.execute("INSERT INTO channels(channel_id) VALUES(?)", (f"UC{index}",))
        self.assertEqual(len(FakeTurso.requests_seen), 4)
        self.assertEqual(self.remote("SELECT COUNT(*) FROM channels"), [(10,)])

    def test_exception_discards_pending_writes(self):
        with self.assertRaises(ValueError):
            with self.conn:
                self.conn.execute("INSERT INTO channels(channel_id) VALUES('UC1')")
                raise ValueError
        self.conn.commit()
        self.assertEqual(self.remote("SELECT COUNT(*) FROM channels"), [(0,)])

    def test_wrong_token_never_leaks_into_error(self):
        conn = TursoConnection(self.url, "khoa-sai-bi-mat")
        with self.assertRaises(TursoError) as caught:
            conn.execute("SELECT 1")
        self.assertNotIn("khoa-sai-bi-mat", str(caught.exception))

    def test_read_retries_temporary_failure(self):
        FakeTurso.next_status = [503]
        with mock.patch("monitor.turso.time.sleep"):
            self.assertEqual(self.conn.execute("SELECT 1 AS n").fetchone()["n"], 1)


class ScanClient:
    def __init__(self, uploads):
        self.items = uploads

    def uploads(self, playlist):
        return self.items.get(playlist, [])

    def public_ids(self, ids):
        return set()

    def channel_stats(self, ids):
        return {i: {"subscribers": 10, "total_views": 100, "video_count": 1} for i in ids}

    def video_stats(self, ids):
        return {i: {"views": 5, "likes": 1, "comments": 0} for i in ids}


class ScanOnTursoTest(TursoCase):
    def setUp(self):
        super().setUp()
        with self.conn:
            self.conn.execute("INSERT INTO channels(channel_id,name,uploads_playlist) VALUES('UC1','Một','PL1')")
        self.video = {"video_id": "v1", "title": "Tựa đề", "published_at": "2026-11-01T00:00:00Z"}

    def scan(self, uploads, checker=lambda _: db.DETAIL_PRIVATE, now="2026-11-03 10:00:00"):
        return scanner.run_scan(ScanClient(uploads), "schedule", conn=self.conn, detail_checker=checker, now_fn=lambda: now)

    def test_scan_and_reports_work(self):
        self.scan({"PL1": [self.video]})
        self.assertEqual(reports.overview(self.conn)["public"], 1)
        self.assertEqual(self.remote("SELECT views FROM videos"), [(5,)])
        self.assertEqual(self.remote("SELECT COUNT(*) FROM video_stats"), [(1,)])

        self.scan({"PL1": []}, now="2026-11-03 12:00:00")
        overview = reports.overview(self.conn)
        self.assertEqual((overview["public"], overview["hidden"], overview["new_hidden"]), (0, 1, 1))
        self.assertEqual(reports.hidden_videos(self.conn)[0]["detail"], db.DETAIL_PRIVATE)

    def test_scan_round_trips_do_not_grow_with_video_count(self):
        videos = [{"video_id": f"v{i}", "title": "t", "published_at": "2026-11-01T00:00:00Z"} for i in range(300)]
        self.scan({"PL1": videos})
        FakeTurso.requests_seen = []
        self.scan({"PL1": videos}, now="2026-11-03 12:00:00")
        self.assertLess(len(FakeTurso.requests_seen), 25)

    def test_unknown_page_does_not_erase_known_detail(self):
        self.scan({"PL1": [self.video]})
        self.scan({"PL1": []}, now="2026-11-03 12:00:00")
        self.scan({"PL1": []}, checker=lambda _: db.DETAIL_UNKNOWN, now="2026-11-04 13:00:00")
        self.assertEqual(self.remote("SELECT detail,detail_checked_at FROM videos"), [(db.DETAIL_PRIVATE, "2026-11-04 13:00:00")])

    def test_scan_in_progress_expires(self):
        with self.conn:
            self.conn.execute("INSERT INTO runs(run_id,started_at) VALUES('r1',?)", (db.now_vn(),))
        self.assertTrue(reports.scan_in_progress(self.conn))
        with self.conn:
            self.conn.execute("UPDATE runs SET started_at='2020-01-01 00:00:00'")
        self.assertFalse(reports.scan_in_progress(self.conn))


class CopyTablesTest(TursoCase):
    def test_round_trip_local_to_remote_and_back(self):
        local = db.connect(Path(self.dir.name) / "local.db")
        self.addCleanup(local.close)
        with local:
            local.execute("INSERT INTO channels(channel_id,name) VALUES('UC1','Một')")
            for index in range(12):
                local.execute("INSERT INTO video_stats(video_id,at,views) VALUES('v','2026-11-01 00:00:00',?)", (index,))
        counts = maintenance.copy_tables(local, self.conn, page=5)
        self.assertEqual(counts["video_stats"], 12)
        self.assertEqual(self.remote("SELECT MAX(views) FROM video_stats"), [(11,)])

        back = db.connect(Path(self.dir.name) / "back.db")
        self.addCleanup(back.close)
        self.assertEqual(maintenance.copy_tables(self.conn, back, page=5), counts)
        self.assertEqual(back.execute("SELECT name FROM channels").fetchone()["name"], "Một")


class NotifierTest(unittest.TestCase):
    def test_telegram_is_preferred_when_configured(self):
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch.object(notifier, "send_telegram", return_value=True) as telegram, \
                mock.patch.object(notifier, "send_toast") as toast:
            self.assertTrue(notifier.send("a", "b", "u"))
        telegram.assert_called_once()
        toast.assert_not_called()

    def test_telegram_error_does_not_reveal_token(self):
        error = urllib.error.URLError("bot-token-bi-mat")
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "bot-token-bi-mat", "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch("urllib.request.urlopen", side_effect=error), \
                self.assertLogs("monitor", level="ERROR") as logs:
            self.assertFalse(notifier.send_telegram("a", "b", "u"))
        self.assertNotIn("bot-token-bi-mat", "".join(logs.output))


class HostedWebTest(TursoCase):
    def setUp(self):
        super().setUp()
        env = {"TURSO_DATABASE_URL": self.url, "TURSO_AUTH_TOKEN": "secret", "MONITOR_PASSWORD": "mat-khau",
               "SCAN_INTERVAL_MINUTES": "120", "GITHUB_DISPATCH_TOKEN": "gh", "GITHUB_REPOSITORY_NAME": "a/b"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.reset_state)
        server.configure()
        self.web = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        self.base = f"http://127.0.0.1:{self.web.server_port}"

    @staticmethod
    def reset_state():
        server.State.hosted = False
        server.State.password = None
        server.State.client = None
        server.State.interval = 0
        server.State.dispatch_token = None
        server.State.dispatch_repo = None

    def call(self, path, method="GET", body=None, password="mat-khau", headers=None):
        merged = dict(headers or {})
        if password:
            merged["Authorization"] = "Basic " + base64.b64encode(f"x:{password}".encode()).decode()
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            merged["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, data=data, method=method, headers=merged)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as err:
            return err.code, err.read()

    def test_requires_password_even_for_static_page(self):
        self.assertEqual(self.call("/", password=None)[0], 401)
        self.assertEqual(self.call("/api/overview", password="sai")[0], 401)
        self.assertEqual(self.call("/")[0], 200)

    def test_locked_when_password_is_missing(self):
        server.State.password = None
        self.assertEqual(self.call("/", password=None)[0], 401)

    def test_status_reads_schedule_from_database(self):
        with self.conn:
            self.conn.execute("INSERT INTO runs(run_id,started_at,finished_at) VALUES('r1',?,?)", (db.now_vn(), db.now_vn()))
        status = json.loads(self.call("/api/status")[1])
        self.assertEqual(status["latest_run_id"], "r1")
        self.assertEqual(status["poll_seconds"], 60)
        self.assertIsNotNone(status["next_scan"])
        self.assertFalse(status["scanning"])

    def test_scan_button_dispatches_github_workflow(self):
        with mock.patch.object(server, "dispatch_scan") as dispatch:
            code, raw = self.call("/api/scan", "POST", {})
        self.assertEqual(code, 202)
        self.assertTrue(json.loads(raw)["queued"])
        dispatch.assert_called_once()

    def test_scan_button_refuses_while_running(self):
        with self.conn:
            self.conn.execute("INSERT INTO runs(run_id,started_at) VALUES('r1',?)", (db.now_vn(),))
        with mock.patch.object(server, "dispatch_scan") as dispatch:
            self.assertEqual(self.call("/api/scan", "POST", {})[0], 409)
        dispatch.assert_not_called()

    def test_forwarded_host_accepted_for_same_origin_post(self):
        with mock.patch.object(server, "dispatch_scan"):
            code, _ = self.call("/api/scan", "POST", {}, headers={"Origin": "https://monitor.example", "X-Forwarded-Host": "monitor.example"})
            self.assertEqual(code, 202)
            code, _ = self.call("/api/scan", "POST", {}, headers={"Origin": "https://evil.example", "X-Forwarded-Host": "monitor.example"})
            self.assertEqual(code, 403)


if __name__ == "__main__":
    unittest.main()
