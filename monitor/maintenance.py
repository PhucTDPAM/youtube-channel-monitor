"""Việc bảo trì hằng ngày: sao lưu CSDL và rút gọn lịch sử lượt xem cũ."""
import sqlite3
from datetime import datetime, timedelta

from . import db

KEEP_BACKUPS = 14
DETAIL_DAYS = 90
TABLES = ("channels", "videos", "changes", "runs", "scan_logs", "video_stats", "channel_stats", "settings")


def backup_dir():
    return db.db_path().parent / "backups"


def backup(conn, day=None):
    """Mỗi ngày một bản. Trả về đường dẫn nếu vừa tạo, None nếu hôm nay đã có."""
    day = day or db.now_vn()[:10]
    folder = backup_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"monitor-{day}.db"
    if target.exists():
        return None
    # Ghi ra file tạm rồi đổi tên, để bản sao lưu dở không bị coi là đã xong.
    partial = target.with_suffix(".tmp")
    copy = sqlite3.connect(partial)
    try:
        conn.backup(copy)
    finally:
        copy.close()
    partial.replace(target)
    for old in sorted(folder.glob("monitor-*.db"))[:-KEEP_BACKUPS]:
        old.unlink()
    return target


def thin_stats(conn, now=None):
    """Sau 90 ngày chỉ giữ số cuối của mỗi ngày, để CSDL không lớn mãi."""
    now = now or db.now_vn()
    cutoff = (datetime.strptime(now, "%Y-%m-%d %H:%M:%S") - timedelta(days=DETAIL_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    with conn:
        conn.execute("""
            DELETE FROM video_stats WHERE at<? AND id NOT IN (
              SELECT MAX(id) FROM video_stats WHERE at<? GROUP BY video_id, substr(at,1,10))""", (cutoff, cutoff))
        conn.execute("""
            DELETE FROM channel_stats WHERE at<? AND id NOT IN (
              SELECT MAX(id) FROM channel_stats WHERE at<? GROUP BY channel_id, substr(at,1,10))""", (cutoff, cutoff))


def copy_tables(source, target, page=500):
    """Chép mọi bảng, dùng cho cả đưa dữ liệu lên Turso và sao lưu từ Turso về file."""
    counts = {}
    for table in TABLES:
        last, total = 0, 0
        while True:
            rows = source.execute(
                f"SELECT rowid AS copy_rowid, * FROM {table} WHERE rowid>? ORDER BY rowid LIMIT ?", (last, page)).fetchall()
            if not rows:
                break
            with target:
                for row in rows:
                    columns = [c for c in row.keys() if c != "copy_rowid"]
                    target.execute(
                        f"INSERT OR REPLACE INTO {table}({','.join(columns)}) VALUES({','.join('?' * len(columns))})",
                        [row[c] for c in columns])
            last = rows[-1]["copy_rowid"]
            total += len(rows)
        counts[table] = total
    return counts


def run_daily(conn):
    if not conn.execute("SELECT 1 FROM channels LIMIT 1").fetchone():
        return None
    created = backup(conn)
    if created:
        thin_stats(conn)
    return created
