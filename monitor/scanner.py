"""Một đợt quét: đối chiếu uploads của từng kênh với kho video rồi ghi thay đổi."""
import threading
import uuid
from datetime import datetime, timedelta

from . import db
from .youtube import QuotaExceeded, YouTubeError, check_video_detail

DETAIL_RECHECK = timedelta(hours=24)
# Video mới đăng thay đổi nhanh nên lấy số liệu mỗi đợt; video cũ thưa hơn để tiết kiệm quota.
STATS_FRESH_DAYS = 7
STATS_OLD_HOURS = 6
_scan_lock = threading.Lock()


def scan_channel(conn, client, channel, run_id, now, detail_checker=check_video_detail):
    """Quét một kênh. Trả về thống kê; toàn bộ ghi trong transaction của người gọi."""
    uploads = client.uploads(channel["uploads_playlist"])
    uploads = list({item["video_id"]: item for item in uploads}.values())
    known = {row["video_id"]: row for row in conn.execute(
        "SELECT * FROM videos WHERE channel_id=?", (channel["channel_id"],))}
    is_first_scan = not known and not channel["last_scan_at"]
    stats = {"new": 0, "hidden": 0, "reappeared": 0, "baseline": 0}

    def event(video_id, title, kind, note, is_baseline=0):
        conn.execute(
            "INSERT INTO changes(at,run_id,channel_id,channel_name,video_id,title,type,note,is_baseline)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (now, run_id, channel["channel_id"], channel["name"], video_id, title, kind, note, is_baseline))

    seen = set()
    for item in uploads:
        video_id = item["video_id"]
        seen.add(video_id)
        row = known.get(video_id)
        if row is None:
            existing = conn.execute("SELECT 1 FROM videos WHERE video_id=?", (video_id,)).fetchone()
            conn.execute(
                "INSERT INTO videos(video_id,channel_id,title,published_at,first_seen,last_seen,status,status_changed)"
                " VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(video_id) DO UPDATE SET channel_id=excluded.channel_id,"
                " last_seen=excluded.last_seen, status=excluded.status",
                (video_id, channel["channel_id"], item["title"], item["published_at"], now, now, db.IN_UPLOADS, now))
            if existing:
                continue
            if is_first_scan:
                # Lần quét đầu chỉ dựng dữ liệu nền, không phải "video mới".
                stats["baseline"] += 1
            elif db.is_late_detection(item["published_at"], now):
                stats["baseline"] += 1
                event(video_id, item["title"], db.NEW, "Đăng đã lâu, mới được ghi nhận: không tính là video mới", 1)
            else:
                stats["new"] += 1
                event(video_id, item["title"], db.NEW, "Video mới được ghi nhận")
        elif row["status"] == db.IN_UPLOADS:
            conn.execute("UPDATE videos SET last_seen=?, title=? WHERE video_id=?", (now, item["title"], video_id))
        else:
            stats["reappeared"] += 1
            event(video_id, item["title"], db.REAPPEARED, f"{row['status']} → {db.IN_UPLOADS}")
            conn.execute(
                "UPDATE videos SET status=?, status_changed=?, last_seen=?, title=?, hidden_since=NULL,"
                " detail=NULL, detail_checked_at=NULL WHERE video_id=?",
                (db.IN_UPLOADS, now, now, item["title"], video_id))

    missing = [row for video_id, row in known.items() if video_id not in seen]
    # Xác nhận lại qua videos.list trước khi đổi trạng thái để tránh báo nhầm khi playlist trễ.
    public = client.public_ids([row["video_id"] for row in missing]) if missing else set()
    for row in missing:
        video_id = row["video_id"]
        status = db.PUBLIC_NOT_LISTED if video_id in public else db.UNAVAILABLE
        if row["status"] == db.IN_UPLOADS:
            stats["hidden"] += 1
            event(video_id, row["title"], status, _status_note(status))
            conn.execute("UPDATE videos SET status=?, status_changed=?, hidden_since=? WHERE video_id=?",
                         (status, now, now, video_id))
        elif row["status"] != status:
            event(video_id, row["title"], db.STATUS_CHANGED, f"{row['status']} → {status}. {_status_note(status)}")
            conn.execute("UPDATE videos SET status=?, status_changed=? WHERE video_id=?", (status, now, video_id))
        if status == db.PUBLIC_NOT_LISTED:
            conn.execute("UPDATE videos SET detail=NULL, detail_checked_at=NULL WHERE video_id=?", (video_id,))
        elif _detail_is_stale(row, now):
            detail = detail_checker(video_id)
            # Trang YouTube có thể chặn IP máy chủ: không đánh mất kết quả đã xác định trước đó.
            if detail == db.DETAIL_UNKNOWN and row["detail"] in (db.DETAIL_PRIVATE, db.DETAIL_REMOVED):
                detail = row["detail"]
            conn.execute("UPDATE videos SET detail=?, detail_checked_at=? WHERE video_id=?", (detail, now, video_id))

    conn.execute(
        "UPDATE channels SET last_scan_at=?, last_scan_status='OK', last_error=NULL WHERE channel_id=?",
        (now, channel["channel_id"]))
    summary = f"Đã đối chiếu {len(uploads)} video trong uploads"
    if stats["baseline"]:
        summary += f", {stats['baseline']} video nền"
    conn.execute(
        "INSERT INTO scan_logs(at,run_id,channel_id,channel_name,result,detail) VALUES(?,?,?,?,'OK',?)",
        (now, run_id, channel["channel_id"], channel["name"], summary))
    return stats


def _status_note(status):
    if status == db.PUBLIC_NOT_LISTED:
        return "API vẫn báo công khai nhưng video không còn trong uploads"
    return "Không còn công khai"


def _detail_is_stale(row, now):
    checked = row["detail_checked_at"]
    if row["detail"] in (None, db.DETAIL_UNKNOWN) or not checked:
        return True
    return datetime.strptime(now, "%Y-%m-%d %H:%M:%S") - datetime.strptime(checked, "%Y-%m-%d %H:%M:%S") >= DETAIL_RECHECK


def collect_stats(conn, client, now):
    """Lấy lượt xem của kênh và video. Chỉ thêm dòng lịch sử khi số liệu đổi.

    Gọi API xong mới ghi: lỗi giữa chừng không để lại dữ liệu dở.
    """
    now_dt = datetime.strptime(now, "%Y-%m-%d %H:%M:%S")
    old_cutoff = (now_dt - timedelta(hours=STATS_OLD_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    # published_at lưu theo UTC, giờ quét theo giờ Việt Nam.
    fresh_cutoff = (now_dt - timedelta(days=STATS_FRESH_DAYS, hours=7)).strftime("%Y-%m-%dT%H:%M:%S")
    # Đọc một lần cả số cũ, để không tốn một lượt mạng cho mỗi video khi dùng Turso.
    known_channels = {r["channel_id"]: r for r in conn.execute(
        "SELECT channel_id,subscribers,total_views,video_count FROM channels WHERE active=1")}
    known_videos = {r["video_id"]: r for r in conn.execute(
        f"""SELECT v.video_id,v.views,v.likes,v.comments FROM videos v JOIN channels c ON c.channel_id=v.channel_id
            WHERE c.active=1 AND v.status IN ('{db.IN_UPLOADS}','{db.PUBLIC_NOT_LISTED}')
              AND (v.stats_at IS NULL OR v.stats_at<=? OR v.published_at>=?)""", (old_cutoff, fresh_cutoff))}
    channel_data = client.channel_stats(list(known_channels)) if known_channels else {}
    video_data = client.video_stats(list(known_videos)) if known_videos else {}
    with conn:
        for channel_id, stats in channel_data.items():
            row = known_channels.get(channel_id)
            if not row or (row["subscribers"], row["total_views"], row["video_count"]) != (
                    stats["subscribers"], stats["total_views"], stats["video_count"]):
                conn.execute("INSERT INTO channel_stats(channel_id,at,subscribers,total_views,video_count) VALUES(?,?,?,?,?)",
                             (channel_id, now, stats["subscribers"], stats["total_views"], stats["video_count"]))
            conn.execute("UPDATE channels SET subscribers=?, total_views=?, video_count=?, stats_at=? WHERE channel_id=?",
                         (stats["subscribers"], stats["total_views"], stats["video_count"], now, channel_id))
        for video_id, stats in video_data.items():
            row = known_videos.get(video_id)
            if not row:
                continue
            if (row["views"], row["likes"], row["comments"]) != (stats["views"], stats["likes"], stats["comments"]):
                conn.execute("INSERT INTO video_stats(video_id,at,views,likes,comments) VALUES(?,?,?,?,?)",
                             (video_id, now, stats["views"], stats["likes"], stats["comments"]))
            conn.execute("UPDATE videos SET views=?, likes=?, comments=?, stats_at=? WHERE video_id=?",
                         (stats["views"], stats["likes"], stats["comments"], now, video_id))
    return len(channel_data), len(video_data)


def run_scan(client, trigger="manual", conn=None, detail_checker=check_video_detail, now_fn=db.now_vn):
    """Chạy một đợt quét. Trả về run_id, hoặc None nếu đang có đợt khác chạy."""
    if not _scan_lock.acquire(blocking=False):
        return None
    own_conn = conn is None
    conn = conn or db.connect()
    run_id = uuid.uuid4().hex[:8]
    try:
        conn.execute("INSERT INTO runs(run_id,started_at,trigger) VALUES(?,?,?)", (run_id, now_fn(), trigger))
        conn.commit()
        _resolve_playlists(conn, client, run_id, now_fn)
        channels = conn.execute("SELECT * FROM channels WHERE active=1 ORDER BY name").fetchall()
        totals = {"ok": 0, "error": 0, "new": 0, "hidden": 0, "reappeared": 0, "channels_hidden": 0}
        note = None
        for index, channel in enumerate(channels):
            if not channel["uploads_playlist"]:
                totals["error"] += 1
                _record_error(conn, channel, run_id, now_fn(), "Không tìm thấy kênh hoặc uploads playlist")
                continue
            try:
                with conn:
                    stats = scan_channel(conn, client, channel, run_id, now_fn(), detail_checker)
            except QuotaExceeded as err:
                note = str(err)
                for remaining in channels[index:]:
                    totals["error"] += 1
                    _record_error(conn, remaining, run_id, now_fn(), str(err))
                break
            except YouTubeError as err:
                # Giữ nguyên dữ liệu cũ của kênh: lỗi quét không được hiểu là video bị ẩn.
                totals["error"] += 1
                _record_error(conn, channel, run_id, now_fn(), str(err))
                continue
            totals["ok"] += 1
            totals["new"] += stats["new"]
            totals["hidden"] += stats["hidden"]
            totals["reappeared"] += stats["reappeared"]
            totals["channels_hidden"] += 1 if stats["hidden"] else 0
        if totals["ok"] and not note:
            try:
                collect_stats(conn, client, now_fn())
            except YouTubeError as err:
                # Thiếu lượt xem không làm hỏng kết quả ẩn/hiện của đợt quét.
                note = f"Không lấy được lượt xem: {err}"
        with conn:
            conn.execute(
                "UPDATE runs SET finished_at=?, channels_ok=?, channels_error=?, new_count=?, hidden_count=?,"
                " reappeared_count=?, channels_hidden=?, note=? WHERE run_id=?",
                (now_fn(), totals["ok"], totals["error"], totals["new"], totals["hidden"],
                 totals["reappeared"], totals["channels_hidden"], note, run_id))
        return run_id
    except Exception as err:
        with conn:
            conn.execute("UPDATE runs SET finished_at=?, note=? WHERE run_id=?",
                         (now_fn(), f"Lỗi: {type(err).__name__}: {err}", run_id))
        raise
    finally:
        if own_conn:
            conn.close()
        _scan_lock.release()


def is_scanning():
    return _scan_lock.locked()


def _resolve_playlists(conn, client, run_id, now_fn):
    missing = [r["channel_id"] for r in conn.execute(
        "SELECT channel_id FROM channels WHERE active=1 AND (uploads_playlist IS NULL OR name IS NULL)")]
    if not missing:
        return
    try:
        found = client.channels(missing)
    except YouTubeError:
        return  # Từng kênh thiếu playlist sẽ được ghi lỗi trong vòng quét.
    with conn:
        for channel_id, info in found.items():
            conn.execute("UPDATE channels SET name=COALESCE(?,name), uploads_playlist=? WHERE channel_id=?",
                         (info["name"], info["uploads_playlist"], channel_id))


def _record_error(conn, channel, run_id, now, message):
    with conn:
        conn.execute("UPDATE channels SET last_scan_status='ERROR', last_error=? WHERE channel_id=?",
                     (message, channel["channel_id"]))
        conn.execute(
            "INSERT INTO scan_logs(at,run_id,channel_id,channel_name,result,detail) VALUES(?,?,?,?,'ERROR',?)",
            (now, run_id, channel["channel_id"], channel["name"], message))


def finish_interrupted_runs(conn):
    with conn:
        conn.execute("UPDATE runs SET finished_at=started_at, note='Bị gián đoạn' WHERE finished_at IS NULL")
