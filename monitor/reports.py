"""Mọi số liệu trên web đều tính từ videos/changes để chỉ có một nguồn sự thật.

Chỉ kênh đang theo dõi (active=1) mới được tính vào tổng.
"""
from datetime import datetime, timedelta

from . import db

HIDE_SQL = "('{}','{}')".format(*db.HIDE_EVENTS)


def _dicts(rows):
    return [dict(row) for row in rows]


def latest_run(conn):
    row = conn.execute(
        "SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY started_at DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def scan_in_progress(conn, max_minutes=20):
    """Bản online không có tiến trình chung: xem đợt mới nhất đã xong chưa.

    Đợt bị ngắt không bao giờ có giờ kết thúc, nên chỉ tin trong một khoảng thời gian.
    """
    row = conn.execute("SELECT started_at,finished_at FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
    if not row or row["finished_at"] or not row["started_at"]:
        return False
    started = datetime.strptime(row["started_at"][:19], "%Y-%m-%d %H:%M:%S")
    return datetime.strptime(db.now_vn(), "%Y-%m-%d %H:%M:%S") - started < timedelta(minutes=max_minutes)


def channels(conn, include_inactive=False):
    run = latest_run(conn)
    run_id = run["run_id"] if run else ""
    rows = _dicts(conn.execute(f"""
        SELECT c.*,
          COALESCE(SUM(v.status='{db.IN_UPLOADS}'),0) AS public_count,
          COALESCE(SUM(v.status<>'{db.IN_UPLOADS}'),0) AS hidden_count,
          (SELECT COUNT(*) FROM changes e WHERE e.channel_id=c.channel_id AND e.run_id=:run AND e.type IN {HIDE_SQL}) AS new_hidden,
          (SELECT COUNT(*) FROM changes e WHERE e.channel_id=c.channel_id AND e.run_id=:run AND e.type='{db.REAPPEARED}') AS reappeared,
          (SELECT COUNT(*) FROM changes e WHERE e.channel_id=c.channel_id AND e.run_id=:run AND e.type='{db.NEW}' AND e.is_baseline=0) AS new_public,
          (SELECT COUNT(*) FROM changes e WHERE e.channel_id=c.channel_id AND e.type='{db.NEW}' AND e.is_baseline=0
             AND e.at>=c.manual_total_since) AS new_since_manual
        FROM channels c LEFT JOIN videos v ON v.channel_id=c.channel_id
        {'' if include_inactive else 'WHERE c.active=1'}
        GROUP BY c.channel_id
    """, {"run": run_id}))
    baseline = _views_day_ago(conn)
    for row in rows:
        before = baseline.get(row["channel_id"])
        row["views_24h"] = row["total_views"] - before if before is not None and row["total_views"] is not None else None
        tracked = row["public_count"] + row["hidden_count"]
        row["hidden_rate"] = row["hidden_count"] / tracked if tracked else 0
        if row["manual_total"] is None:
            row["total"] = row["unreconciled"] = None
            row["total_warning"] = False
        else:
            row["total"] = row["manual_total"] + row["new_since_manual"]
            row["unreconciled"] = max(0, row["total"] - tracked)
            row["total_warning"] = row["total"] < tracked
    rows.sort(key=lambda r: (-r["new_hidden"], -r["hidden_count"], (r["name"] or "").lower()))
    return rows


def _day_ago():
    return (datetime.strptime(db.now_vn(), "%Y-%m-%d %H:%M:%S") - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")


def _views_day_ago(conn):
    """Tổng lượt xem của mỗi kênh tại mốc 24 giờ trước, nếu đã có dữ liệu từ lúc đó."""
    return {r["channel_id"]: r["total_views"] for r in conn.execute("""
        SELECT channel_id, total_views FROM channel_stats WHERE id IN (
          SELECT MAX(id) FROM channel_stats WHERE at<=? GROUP BY channel_id)""", (_day_ago(),))}


def overview(conn):
    rows = channels(conn)
    with_manual = [r for r in rows if r["total"] is not None]
    public = sum(r["public_count"] for r in rows)
    hidden = sum(r["hidden_count"] for r in rows)
    details = _dicts(conn.execute(f"""
        SELECT COALESCE(v.detail, CASE WHEN v.status='{db.PUBLIC_NOT_LISTED}' THEN 'NOT_LISTED' ELSE 'UNKNOWN' END) AS detail,
               COUNT(*) AS n
        FROM videos v JOIN channels c ON c.channel_id=v.channel_id
        WHERE c.active=1 AND v.status<>'{db.IN_UPLOADS}' GROUP BY 1 ORDER BY n DESC"""))
    return {
        "channels_active": len(rows),
        "channels_error": sum(1 for r in rows if r["last_scan_status"] == "ERROR"),
        "public": public,
        "hidden": hidden,
        "hidden_rate": hidden / (public + hidden) if public + hidden else 0,
        "new_hidden": sum(r["new_hidden"] for r in rows),
        "hidden_details": details,
        "reconcile": {
            # Chỉ so trên cùng nhóm kênh có số nhập tay, tránh so hai tập khác nhau.
            "channels": len(with_manual),
            "channels_missing": len(rows) - len(with_manual),
            "total": sum(r["total"] for r in with_manual),
            "tracked": sum(r["public_count"] + r["hidden_count"] for r in with_manual),
            "unreconciled": sum(r["unreconciled"] for r in with_manual),
            "warnings": [r["name"] for r in with_manual if r["total_warning"]],
        },
        "latest_run": latest_run(conn),
    }


def hidden_videos(conn):
    run = latest_run(conn)
    rows = _dicts(conn.execute(f"""
        SELECT v.video_id, v.channel_id, c.name AS channel_name, v.title, v.published_at, v.status,
               v.detail, v.hidden_since, v.last_seen, v.views,
               EXISTS(SELECT 1 FROM changes e WHERE e.video_id=v.video_id AND e.run_id=:run AND e.type IN {HIDE_SQL}) AS is_new
        FROM videos v JOIN channels c ON c.channel_id=v.channel_id
        WHERE c.active=1 AND v.status<>'{db.IN_UPLOADS}'
        ORDER BY v.hidden_since DESC, c.name
    """, {"run": run["run_id"] if run else ""}))
    return rows


def daily(conn, days=30):
    """Ma trận theo ngày và theo kênh. Video nền được tách riêng khỏi "mới"."""
    active = {r["channel_id"]: r["name"] for r in conn.execute("SELECT channel_id,name FROM channels WHERE active=1")}
    events = conn.execute(f"""
        SELECT substr(at,1,10) AS day, channel_id, type, is_baseline, COUNT(*) AS n FROM changes
        WHERE type IN ('{db.NEW}','{db.REAPPEARED}','{db.UNAVAILABLE}','{db.PUBLIC_NOT_LISTED}')
        GROUP BY 1,2,3,4""").fetchall()
    all_days = {}
    by_channel = {cid: {"channel_id": cid, "name": name, "days": {}, "hidden": 0, "reappeared": 0, "new": 0}
                  for cid, name in active.items()}
    for event in events:
        day = all_days.setdefault(event["day"], {"day": event["day"], "hidden": 0, "reappeared": 0, "new": 0, "baseline": 0})
        if event["type"] == db.NEW:
            key = "baseline" if event["is_baseline"] else "new"
        elif event["type"] == db.REAPPEARED:
            key = "reappeared"
        else:
            key = "hidden"
        if event["channel_id"] not in active:
            continue
        day[key] += event["n"]
        row = by_channel[event["channel_id"]]
        cell = row["days"].setdefault(event["day"], {"hidden": 0, "reappeared": 0, "new": 0})
        if key != "baseline":
            cell[key] += event["n"]
            row[key] += event["n"]
    ordered = sorted(all_days.values(), key=lambda d: d["day"], reverse=True)[:days]
    rows = sorted(by_channel.values(), key=lambda r: (-r["hidden"], -r["new"], (r["name"] or "").lower()))
    return {"days": ordered, "channels": rows}


def published_on(conn, date_str):
    """Video đăng trong một ngày theo giờ Việt Nam, cùng tình trạng từng kênh."""
    day = datetime.strptime(date_str, "%Y-%m-%d")
    # published_at lưu theo UTC: ngày VN bắt đầu lúc 17:00 UTC của hôm trước.
    start = (day - timedelta(hours=7)).strftime("%Y-%m-%dT%H:%M:%S")
    end = (day + timedelta(hours=17)).strftime("%Y-%m-%dT%H:%M:%S")
    videos = _dicts(conn.execute("""
        SELECT v.video_id, v.channel_id, c.name AS channel_name, v.title, v.published_at, v.status, v.detail, v.views
        FROM videos v JOIN channels c ON c.channel_id=v.channel_id
        WHERE c.active=1 AND v.published_at>=? AND v.published_at<? ORDER BY v.published_at""", (start, end)))
    today = db.now_vn()[:10]
    counts = {}
    for video in videos:
        counts[video["channel_id"]] = counts.get(video["channel_id"], 0) + 1
    rows = []
    for channel in conn.execute("SELECT * FROM channels WHERE active=1 ORDER BY name"):
        count = counts.get(channel["channel_id"], 0)
        scanned = channel["last_scan_at"] or ""
        if count:
            state = "POSTED"
        elif channel["last_scan_status"] == "ERROR":
            state = "ERROR"
        elif scanned[:10] < date_str:
            state = "NOT_SCANNED"
        else:
            state = "NOT_POSTED"
        rows.append({"channel_id": channel["channel_id"], "name": channel["name"], "count": count,
                     "state": state, "last_scan_at": channel["last_scan_at"]})
    rows.sort(key=lambda r: (-r["count"], (r["name"] or "").lower()))
    return {"date": date_str, "is_today": date_str == today, "channels": rows, "videos": videos}


def channel_detail(conn, channel_id, recent_limit=24):
    """Một kênh: số liệu, video đang ẩn và video đăng gần đây. None nếu không có."""
    summary = next((r for r in channels(conn, include_inactive=True) if r["channel_id"] == channel_id), None)
    if not summary:
        return None
    run = latest_run(conn)
    hidden = _dicts(conn.execute(f"""
        SELECT v.video_id, v.channel_id, v.title, v.published_at, v.status, v.detail, v.hidden_since, v.last_seen, v.views,
               EXISTS(SELECT 1 FROM changes e WHERE e.video_id=v.video_id AND e.run_id=? AND e.type IN {HIDE_SQL}) AS is_new
        FROM videos v WHERE v.channel_id=? AND v.status<>'{db.IN_UPLOADS}' ORDER BY v.hidden_since DESC""",
        (run["run_id"] if run else "", channel_id)))
    recent = _dicts(conn.execute(f"""
        SELECT video_id, channel_id, title, published_at, status, detail, views FROM videos
        WHERE channel_id=? AND status='{db.IN_UPLOADS}' ORDER BY published_at DESC LIMIT ?""",
        (channel_id, recent_limit)))
    growing = _dicts(conn.execute(f"""
        SELECT * FROM (
          SELECT v.video_id, v.title, v.views, v.published_at,
                 v.views - (SELECT s.views FROM video_stats s WHERE s.video_id=v.video_id AND s.at<=? ORDER BY s.at DESC, s.id DESC LIMIT 1) AS growth
          FROM videos v WHERE v.channel_id=? AND v.status='{db.IN_UPLOADS}' AND v.views IS NOT NULL)
        WHERE growth>0 ORDER BY growth DESC LIMIT 10""", (_day_ago(), channel_id)))
    history = list(reversed(_dicts(conn.execute(
        "SELECT at, subscribers, total_views FROM channel_stats WHERE channel_id=? ORDER BY at DESC, id DESC LIMIT 2000",
        (channel_id,)))))
    return {"channel": summary, "hidden": hidden, "recent": recent, "growing": growing, "history": history}


def video_detail(conn, video_id):
    """Một video và lịch sử lượt xem. None nếu không có."""
    row = conn.execute("""
        SELECT v.*, c.name AS channel_name FROM videos v JOIN channels c ON c.channel_id=v.channel_id
        WHERE v.video_id=?""", (video_id,)).fetchone()
    if not row:
        return None
    history = list(reversed(_dicts(conn.execute(
        "SELECT at, views, likes, comments FROM video_stats WHERE video_id=? ORDER BY at DESC, id DESC LIMIT 2000", (video_id,)))))
    return {"video": dict(row), "history": history}


def runs(conn, limit=100):
    return _dicts(conn.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)))


def run_logs(conn, run_id):
    return _dicts(conn.execute(
        "SELECT at,channel_name,result,detail FROM scan_logs WHERE run_id=? ORDER BY at, id", (run_id,)))
