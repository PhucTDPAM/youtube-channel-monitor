"""SQLite schema, kết nối và các hằng số trạng thái dùng chung."""
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VN = timezone(timedelta(hours=7))

# Trạng thái video
IN_UPLOADS = "IN_UPLOADS"
PUBLIC_NOT_LISTED = "PUBLIC_NOT_LISTED"
UNAVAILABLE = "UNAVAILABLE_UNKNOWN"

# Loại sự kiện (ngoài hai trạng thái ẩn ở trên)
NEW = "NEW_PUBLIC_UPLOAD"
REAPPEARED = "REAPPEARED"
STATUS_CHANGED = "STATUS_CHANGED"
HIDE_EVENTS = (UNAVAILABLE, PUBLIC_NOT_LISTED)

# Chi tiết video không công khai, lấy từ trang xem video
DETAIL_PRIVATE = "PRIVATE"
DETAIL_REMOVED = "REMOVED"
DETAIL_UNKNOWN = "UNKNOWN"

# Video được ghi nhận muộn hơn ngưỡng này so với giờ đăng thì không tính là "mới".
BASELINE_LAG_HOURS = 48

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    channel_id TEXT PRIMARY KEY,
    name TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    uploads_playlist TEXT,
    last_scan_at TEXT,
    last_scan_status TEXT,
    last_error TEXT,
    manual_total REAL,
    manual_total_since TEXT
);
CREATE TABLE IF NOT EXISTS videos (
    video_id TEXT PRIMARY KEY,
    channel_id TEXT NOT NULL,
    title TEXT,
    published_at TEXT,
    first_seen TEXT,
    last_seen TEXT,
    status TEXT NOT NULL,
    status_changed TEXT,
    hidden_since TEXT,
    detail TEXT,
    detail_checked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_videos_channel ON videos(channel_id, status);
CREATE INDEX IF NOT EXISTS idx_videos_published ON videos(published_at);
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    run_id TEXT,
    channel_id TEXT,
    channel_name TEXT,
    video_id TEXT,
    title TEXT,
    type TEXT NOT NULL,
    note TEXT,
    is_baseline INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_changes_run ON changes(run_id);
CREATE INDEX IF NOT EXISTS idx_changes_type ON changes(type, at);
CREATE INDEX IF NOT EXISTS idx_changes_channel ON changes(channel_id, type, at);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT,
    finished_at TEXT,
    channels_ok INTEGER DEFAULT 0,
    channels_error INTEGER DEFAULT 0,
    new_count INTEGER DEFAULT 0,
    hidden_count INTEGER DEFAULT 0,
    reappeared_count INTEGER DEFAULT 0,
    channels_hidden INTEGER DEFAULT 0,
    trigger TEXT,
    note TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at);
CREATE TABLE IF NOT EXISTS scan_logs (
    id INTEGER PRIMARY KEY,
    at TEXT,
    run_id TEXT,
    channel_id TEXT,
    channel_name TEXT,
    result TEXT,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_logs_run ON scan_logs(run_id);
CREATE TABLE IF NOT EXISTS video_stats (
    id INTEGER PRIMARY KEY,
    video_id TEXT NOT NULL,
    at TEXT NOT NULL,
    views INTEGER,
    likes INTEGER,
    comments INTEGER
);
CREATE INDEX IF NOT EXISTS idx_video_stats ON video_stats(video_id, at);
CREATE TABLE IF NOT EXISTS channel_stats (
    id INTEGER PRIMARY KEY,
    channel_id TEXT NOT NULL,
    at TEXT NOT NULL,
    subscribers INTEGER,
    total_views INTEGER,
    video_count INTEGER
);
CREATE INDEX IF NOT EXISTS idx_channel_stats ON channel_stats(channel_id, at);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


# Cột thêm sau phiên bản đầu: CSDL đã có sẽ được bổ sung khi kết nối.
ADDED_COLUMNS = {
    "videos": {"views": "INTEGER", "likes": "INTEGER", "comments": "INTEGER", "stats_at": "TEXT"},
    "channels": {"subscribers": "INTEGER", "total_views": "INTEGER", "video_count": "INTEGER", "stats_at": "TEXT"},
}


def _migrate(conn):
    for table, columns in ADDED_COLUMNS.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    conn.commit()


def db_path():
    return Path(os.environ.get("MONITOR_DB") or ROOT / "data" / "monitor.db")


def is_hosted():
    """True khi dữ liệu nằm trên Turso thay vì file SQLite trên máy."""
    return bool(os.environ.get("TURSO_DATABASE_URL"))


def ensure_remote_schema(conn):
    """Chỉ chạy khi cài đặt: mỗi yêu cầu web không nên tốn thêm lượt kiểm tra schema."""
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    conn.commit()
    _migrate(conn)


def connect(path=None):
    if path is None and is_hosted():
        from .turso import TursoConnection
        return TursoConnection(os.environ["TURSO_DATABASE_URL"], os.environ.get("TURSO_AUTH_TOKEN", ""))
    path = Path(path) if path else db_path()
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def now_vn():
    return datetime.now(VN).strftime("%Y-%m-%d %H:%M:%S")


def utc_to_vn(iso):
    """Đổi '2026-11-01T12:01:31Z' thành datetime giờ Việt Nam (không kèm tz)."""
    if not iso:
        return None
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(VN).replace(tzinfo=None)


def is_late_detection(published_at, seen_at):
    """True nếu video được phát hiện quá muộn để coi là video mới đăng."""
    published = utc_to_vn(published_at)
    if not published:
        return False
    seen = datetime.strptime(seen_at[:19], "%Y-%m-%d %H:%M:%S")
    return seen - published > timedelta(hours=BASELINE_LAG_HOURS)
