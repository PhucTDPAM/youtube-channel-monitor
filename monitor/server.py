"""Web server không cần thư viện ngoài: API JSON, trang tĩnh và lịch quét tự động.

Chạy: python -m monitor.server
"""
import base64
import hmac
import json
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import db, maintenance, notifier, reports, scanner, service
from .youtube import YouTubeClient, YouTubeError, parse_channel_input

WEB = db.ROOT / "web"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
BACKGROUND_TICK_SECONDS = 30
log = logging.getLogger("monitor")


class MonitorServer(ThreadingHTTPServer):
    # Trên Windows, cờ này cho phép hai server cùng giữ một cổng và trả lời lẫn lộn.
    allow_reuse_address = False


def load_env(path=db.ROOT / ".env"):
    if not Path(path).exists():
        return
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class State:
    client = None
    password = None
    interval = 0
    next_scan = None
    last_error = None
    base_url = "http://127.0.0.1:8787"
    hosted = False
    dispatch_token = None
    dispatch_repo = None


def configure():
    """Đọc cấu hình từ biến môi trường. Dùng chung cho server trên máy và bản online."""
    key = os.environ.get("YOUTUBE_API_KEY")
    State.client = YouTubeClient(key) if key else None
    State.password = os.environ.get("MONITOR_PASSWORD") or None
    State.interval = int(os.environ.get("SCAN_INTERVAL_MINUTES", "60"))
    State.hosted = db.is_hosted()
    State.dispatch_token = os.environ.get("GITHUB_DISPATCH_TOKEN") or None
    State.dispatch_repo = os.environ.get("GITHUB_REPOSITORY_NAME") or None
    if os.environ.get("MONITOR_PUBLIC_URL"):
        State.base_url = os.environ["MONITOR_PUBLIC_URL"].rstrip("/")


def dispatch_scan():
    """Bản online không chạy được luồng nền: nhờ GitHub Actions chạy đợt quét."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{State.dispatch_repo}/actions/workflows/monitor.yml/dispatches",
        data=b'{"ref":"main"}', method="POST",
        headers={"Authorization": f"Bearer {State.dispatch_token}", "Accept": "application/vnd.github+json",
                 "User-Agent": "channel-monitor"})
    with urllib.request.urlopen(request, timeout=15):
        pass


def start_scan(trigger):
    """Chạy nền. Trả về False nếu thiếu khoá API hoặc đang có đợt quét khác."""
    if not State.client or scanner.is_scanning():
        return False

    def work():
        try:
            State.last_error = None
            run_id = scanner.run_scan(State.client, trigger)
        except Exception as err:
            State.last_error = f"{type(err).__name__}: {err}"
            log.exception("Lỗi đợt quét")
            return
        if run_id:
            _notify(run_id)

    threading.Thread(target=work, daemon=True).start()
    return True


def _notify(run_id):
    conn = db.connect()
    try:
        notifier.notify_run(conn, run_id, State.base_url)
    except Exception:
        log.exception("Lỗi gửi thông báo")
    finally:
        conn.close()


def background_tick():
    """Một vòng nền: bảo trì hằng ngày và quét khi đến hạn.

    Hạn quét tính từ đợt gần nhất trong CSDL, nên sau khi máy ngủ hoặc tắt
    server sẽ quét bù ngay thay vì chờ đủ một chu kỳ nữa.
    """
    conn = db.connect()
    try:
        maintenance.run_daily(conn)
        if not State.client or State.interval <= 0:
            State.next_scan = None
            return
        run = reports.latest_run(conn)
    finally:
        conn.close()
    last = datetime.strptime(run["started_at"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=db.VN).timestamp() if run else 0
    due = last + State.interval * 60
    if time.time() >= due:
        if start_scan("schedule"):
            State.next_scan = time.time() + State.interval * 60
    else:
        State.next_scan = due


def background():
    while True:
        try:
            background_tick()
        except Exception:
            log.exception("Lỗi tác vụ nền")
        time.sleep(BACKGROUND_TICK_SECONDS)


class Handler(BaseHTTPRequestHandler):
    server_version = "ChannelMonitor"

    def log_message(self, *args):
        pass

    def _json(self, payload, code=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        if State.hosted and not State.password:
            return False  # Bản online thiếu mật khẩu thì khoá lại, không bao giờ mở tự do.
        if not State.password:
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                _, _, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
            except ValueError:
                return False
            return hmac.compare_digest(given.encode(), State.password.encode())
        return False

    def _guard(self, write=False):
        """Xác thực; với thao tác ghi còn chặn yêu cầu từ website khác (CSRF)."""
        if not self._authorized():
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Channel Monitor", charset="UTF-8"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        host = self.headers.get("Host", "")
        if State.hosted:
            host = self.headers.get("X-Forwarded-Host") or host
        if not State.password and host.rsplit(":", 1)[0].strip("[]") not in LOOPBACK:
            self._json({"error": "Host không hợp lệ"}, 403)
            return False
        if write:
            origin = self.headers.get("Origin")
            if (origin and urlparse(origin).netloc != host) or "application/json" not in self.headers.get("Content-Type", ""):
                self._json({"error": "Yêu cầu không hợp lệ"}, 403)
                return False
        return True

    def do_GET(self):
        if not self._guard():
            return
        url = urlparse(self.path)
        if url.path in STATIC:
            name, mime = STATIC[url.path]
            body = (WEB / name).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src https://i.ytimg.com data:; frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        conn = db.connect()
        try:
            self._api_get(conn, url.path, query)
        finally:
            conn.close()

    def _api_get(self, conn, path, query):
        if path == "/api/status":
            run = reports.latest_run(conn)
            next_scan, scanning = State.next_scan, scanner.is_scanning()
            if State.hosted:
                scanning = reports.scan_in_progress(conn)
                next_scan = None
                if run and State.interval > 0:
                    started = datetime.strptime(run["started_at"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=db.VN)
                    next_scan = started.timestamp() + State.interval * 60
            self._json({
                "scanning": scanning,
                "has_api_key": bool(State.client),
                "interval_minutes": State.interval,
                "next_scan": int(next_scan) if next_scan else None,
                "last_error": State.last_error,
                "now": db.now_vn(),
                "latest_run_id": run["run_id"] if run else None,
                # Mỗi lượt hỏi đều tốn hạn mức của Turso nên bản online hỏi thưa hơn.
                "poll_seconds": 60 if State.hosted else 5,
                "hosted": State.hosted,
            })
        elif path == "/api/overview":
            self._json(reports.overview(conn))
        elif path == "/api/channels":
            self._json(reports.channels(conn, include_inactive=query.get("all") == "1"))
        elif path == "/api/hidden":
            self._json(reports.hidden_videos(conn))
        elif path == "/api/daily":
            self._json(reports.daily(conn))
        elif path == "/api/published":
            date = query.get("date") or db.now_vn()[:10]
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                return self._json({"error": "Ngày không hợp lệ"}, 400)
            self._json(reports.published_on(conn, date))
        elif path == "/api/channel":
            detail = reports.channel_detail(conn, query.get("id", ""))
            if detail is None:
                return self._json({"error": "Không tìm thấy kênh"}, 404)
            self._json(detail)
        elif path == "/api/video":
            detail = reports.video_detail(conn, query.get("id", ""))
            if detail is None:
                return self._json({"error": "Không tìm thấy video"}, 404)
            self._json(detail)
        elif path == "/api/settings":
            self._json({**notifier.get_settings(conn), "autostart": service.autostart_enabled(),
                        "can_notify": notifier.can_send(), "hosted": State.hosted})
        elif path == "/api/runs":
            self._json(reports.runs(conn))
        elif path == "/api/run-logs":
            self._json(reports.run_logs(conn, query.get("run_id", "")))
        else:
            self._json({"error": "Không tìm thấy"}, 404)

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 100_000:
                return None
            data = json.loads(self.rfile.read(length) or b"{}")
            return data if isinstance(data, dict) else None
        except ValueError:
            return None

    def do_POST(self):
        if not self._guard(write=True):
            return
        path = urlparse(self.path).path
        body = self._body()
        if body is None:
            return self._json({"error": "Dữ liệu không hợp lệ"}, 400)
        if path == "/api/scan":
            if State.hosted:
                return self._dispatch()
            if not State.client:
                return self._json({"error": "Chưa cấu hình YOUTUBE_API_KEY"}, 409)
            if not start_scan("manual"):
                return self._json({"error": "Đang có đợt quét khác"}, 409)
            return self._json({"started": True}, 202)
        if path == "/api/channels":
            return self._add_channel(body)
        if path == "/api/notify-test":
            sent = notifier.send("YouTube Channel Monitor", "Thông báo đang hoạt động.", State.base_url)
            return self._json({"sent": sent}, 200 if sent else 502)
        self._json({"error": "Không tìm thấy"}, 404)

    def _dispatch(self):
        if not State.dispatch_token or not State.dispatch_repo:
            return self._json({"error": "Chưa cấu hình GITHUB_DISPATCH_TOKEN và GITHUB_REPOSITORY_NAME. Lịch quét tự động vẫn chạy."}, 409)
        conn = db.connect()
        try:
            if reports.scan_in_progress(conn):
                return self._json({"error": "Đang có đợt quét khác"}, 409)
        finally:
            conn.close()
        try:
            dispatch_scan()
        except urllib.error.HTTPError as err:
            log.error("GitHub từ chối yêu cầu quét: HTTP %s", err.code)
            return self._json({"error": f"GitHub từ chối yêu cầu quét (HTTP {err.code})"}, 502)
        except (urllib.error.URLError, TimeoutError) as err:
            log.error("Không gọi được GitHub: %s", type(err).__name__)
            return self._json({"error": "Không gọi được GitHub"}, 502)
        return self._json({"started": True, "queued": True}, 202)

    def _add_channel(self, body):
        channel_id, handle = parse_channel_input(body.get("input"))
        name, playlist = None, None
        if handle:
            if not State.client:
                return self._json({"error": "Cần YOUTUBE_API_KEY để tra @handle. Hãy dùng Channel ID (UC...)."}, 409)
            try:
                info = State.client.channel_by_handle(handle)
            except YouTubeError as err:
                return self._json({"error": str(err)}, 502)
            if not info:
                return self._json({"error": "Không tìm thấy kênh"}, 404)
            channel_id, name, playlist = info["channel_id"], info["name"], info["uploads_playlist"]
        if not channel_id:
            return self._json({"error": "Hãy nhập Channel ID (UC...), URL kênh hoặc @handle"}, 400)
        conn = db.connect()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO channels(channel_id,name,active,uploads_playlist) VALUES(?,?,1,?)"
                    " ON CONFLICT(channel_id) DO UPDATE SET active=1",
                    (channel_id, name or channel_id, playlist))
            return self._json({"channel_id": channel_id}, 201)
        finally:
            conn.close()

    def _patch_settings(self, body):
        if not body or any(k not in notifier.DEFAULTS or not isinstance(v, bool) for k, v in body.items()):
            return self._json({"error": "Cài đặt không hợp lệ"}, 400)
        conn = db.connect()
        try:
            for key, value in body.items():
                notifier.set_setting(conn, key, value)
            self._json(notifier.get_settings(conn))
        finally:
            conn.close()

    def do_PATCH(self):
        if not self._guard(write=True):
            return
        body = self._body()
        if urlparse(self.path).path == "/api/settings" and body is not None:
            return self._patch_settings(body)
        match = re.fullmatch(r"/api/channels/(UC[\w-]{22})", urlparse(self.path).path)
        if not match or body is None:
            return self._json({"error": "Yêu cầu không hợp lệ"}, 400)
        conn = db.connect()
        try:
            with conn:
                if "active" in body:
                    conn.execute("UPDATE channels SET active=? WHERE channel_id=?",
                                 (1 if body["active"] else 0, match.group(1)))
                if "manual_total" in body:
                    total = body["manual_total"]
                    if total is not None and (isinstance(total, bool) or not isinstance(total, (int, float)) or total < 0):
                        return self._json({"error": "Tổng video phải là số không âm"}, 400)
                    conn.execute("UPDATE channels SET manual_total=?, manual_total_since=? WHERE channel_id=?",
                                 (total, db.now_vn() if total is not None else None, match.group(1)))
            self._json({"ok": True})
        finally:
            conn.close()


def setup_logging():
    # pythonw không có console: mọi lỗi được ghi vào data/monitor.log.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    path = db.db_path().parent / "monitor.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def main():
    setup_logging()
    load_env()
    host = os.environ.get("MONITOR_HOST", "127.0.0.1")
    port = int(os.environ.get("MONITOR_PORT", "8787"))
    configure()
    if State.hosted:
        sys.exit("Đang có TURSO_DATABASE_URL: bản online quét bằng GitHub Actions, không chạy thêm server này.")
    if host not in LOOPBACK and not State.password:
        log.error("Thiếu MONITOR_PASSWORD khi mở ra ngoài máy")
        sys.exit("Mở ra ngoài máy (MONITOR_HOST) bắt buộc phải đặt MONITOR_PASSWORD.")
    State.base_url = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}"

    try:
        httpd = MonitorServer((host, port), Handler)
    except OSError as err:
        # Thường là đã có một server đang chạy: để nguyên server đó, không chạy trùng.
        log.warning("Không mở được cổng %s: %s", port, err)
        sys.exit(f"Không mở được cổng {port}: đã có server đang chạy?")

    conn = db.connect()
    scanner.finish_interrupted_runs(conn)
    conn.close()
    service.pid_file().write_text(str(os.getpid()))
    threading.Thread(target=background, daemon=True).start()
    log.info("Khởi động tại %s, khoá API: %s", State.base_url, "có" if State.client else "không")
    print(f"Channel Monitor: {State.base_url}")
    if not State.client:
        print("Chưa có YOUTUBE_API_KEY: chỉ xem dữ liệu, chưa quét được.")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
