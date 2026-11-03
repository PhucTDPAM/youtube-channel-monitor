"""Bản online chỉ dùng GitHub: Actions quét, dữ liệu mã hoá trong Release, web tĩnh trên Pages.

python -m monitor.site cycle              Lấy CSDL, quét, thông báo, lưu lại, tạo trang trong _site/
python -m monitor.site seed <file.db>     Đưa CSDL trên máy lên lần đầu

Repo là public nên log, thông báo và mọi file đưa lên đều không được chứa tên kênh hay tiêu đề
video ở dạng đọc được. Mọi dữ liệu đều mã hoá bằng DATA_PASSWORD, mật khẩu không nằm trong repo.
"""
import base64
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import db, maintenance, notifier, reports, scanner
from .youtube import YouTubeClient, check_video_detail

ITERATIONS = 600_000
# Muối không cần bí mật, và phải cố định để trình duyệt nhớ được khoá qua các lần cập nhật.
SITE_SALT = b"youtube-channel-monitor/site/v1"
DB_SALT = b"youtube-channel-monitor/db/v1"
RELEASE_TAG = "db"
ASSET_RE = re.compile(r"db-(\d{8})-\d{6}\.enc")
KEEP_LATEST = 24
KEEP_DAILY_DAYS = 14
PUBLISHED_DAYS = 30
POLL_SECONDS = 300
SITE_INTERVAL_MINUTES = 60


def derive_key(password, salt):
    if not password:
        sys.exit("Thiếu DATA_PASSWORD")
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS, 32)


def seal(key, data):
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, gzip.compress(data, mtime=0), None)


def unseal(key, blob):
    return gzip.decompress(AESGCM(key).decrypt(blob[:12], blob[12:], None))


def shard_of(route):
    return hashlib.sha256(route.encode("utf-8")).hexdigest()[:2]


def core_routes(conn):
    run = reports.latest_run(conn)
    next_scan = None
    if run:
        started = datetime.strptime(run["started_at"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=db.VN)
        next_scan = int(started.timestamp()) + SITE_INTERVAL_MINUTES * 60
    return {
        "/api/status": {
            "scanning": False, "has_api_key": True, "interval_minutes": SITE_INTERVAL_MINUTES,
            "next_scan": next_scan, "last_error": None, "now": db.now_vn(),
            "latest_run_id": run["run_id"] if run else None,
            "poll_seconds": POLL_SECONDS, "hosted": True, "static": True,
        },
        "/api/overview": reports.overview(conn),
        "/api/channels": reports.channels(conn),
        "/api/channels?all=1": reports.channels(conn, include_inactive=True),
        "/api/hidden": reports.hidden_videos(conn),
        "/api/daily": reports.daily(conn),
        "/api/runs": reports.runs(conn),
        "/api/settings": {**notifier.get_settings(conn), "autostart": False, "can_notify": False,
                          "hosted": True, "static": True},
    }


def detail_routes(conn):
    """Từng trang chi tiết, gom theo mảnh để trình duyệt chỉ tải phần cần xem."""
    routes = {}
    today = datetime.strptime(db.now_vn()[:10], "%Y-%m-%d")
    for back in range(PUBLISHED_DAYS):
        day = (today - timedelta(days=back)).strftime("%Y-%m-%d")
        routes[f"/api/published?date={day}"] = reports.published_on(conn, day)
    for row in conn.execute("SELECT channel_id FROM channels").fetchall():
        routes[f"/api/channel?id={row['channel_id']}"] = reports.channel_detail(conn, row["channel_id"])
    for row in conn.execute("SELECT video_id FROM videos").fetchall():
        routes[f"/api/video?id={row['video_id']}"] = reports.video_detail(conn, row["video_id"])
    for run in reports.runs(conn):
        routes[f"/api/run-logs?run_id={run['run_id']}"] = reports.run_logs(conn, run["run_id"])
    return routes


def _dump(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _site_index():
    html = (db.ROOT / "web" / "index.html").read_text(encoding="utf-8")
    head = ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'self'; img-src https://i.ytimg.com data:\">\n"
            "<meta name=\"referrer\" content=\"no-referrer\">\n<meta name=\"robots\" content=\"noindex\">\n")
    # Đường dẫn tương đối vì Pages phục vụ trang trong thư mục con mang tên repo.
    return (html.replace('<link rel="stylesheet" href="/style.css">', head + '<link rel="stylesheet" href="style.css">')
            .replace('<script src="/app.js"></script>', '<script src="static.js"></script>'))


def build_site(conn, out, password):
    out = Path(out)
    shutil.rmtree(out, ignore_errors=True)
    (out / "s").mkdir(parents=True)
    key = derive_key(password, SITE_SALT)
    build = os.urandom(6).hex()
    (out / "core.enc").write_bytes(seal(key, _dump({"build": build, "routes": core_routes(conn)})))
    shards = {}
    for route, payload in detail_routes(conn).items():
        shards.setdefault(shard_of(route), {})[route] = payload
    for name, routes in shards.items():
        (out / "s" / f"{name}.enc").write_bytes(seal(key, _dump(routes)))
    (out / "meta.json").write_text(json.dumps({
        "salt": base64.b64encode(SITE_SALT).decode(), "iterations": ITERATIONS}), encoding="utf-8")
    (out / "index.html").write_text(_site_index(), encoding="utf-8")
    for name in ("app.js", "static.js", "style.css"):
        shutil.copy(db.ROOT / "web" / name, out / name)
    (out / ".nojekyll").write_text("", encoding="utf-8")
    return len(shards)


def _gh(*args):
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True, encoding="utf-8").stdout


def _repo():
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not repo:
        sys.exit("Thiếu GITHUB_REPOSITORY")
    return repo


def _asset_names():
    data = json.loads(_gh("release", "view", RELEASE_TAG, "--repo", _repo(), "--json", "assets"))
    return sorted(a["name"] for a in data["assets"] if ASSET_RE.fullmatch(a["name"]))


def assets_to_delete(names, today):
    """Giữ các bản mới nhất và bản cuối của mỗi ngày trong 14 ngày gần đây."""
    ordered = sorted(names)
    keep = set(ordered[-KEEP_LATEST:])
    cutoff = (today - timedelta(days=KEEP_DAILY_DAYS)).strftime("%Y%m%d")
    last_of_day = {}
    for name in ordered:
        last_of_day[ASSET_RE.fullmatch(name).group(1)] = name
    keep.update(name for day, name in last_of_day.items() if day >= cutoff)
    return [name for name in ordered if name not in keep]


def pull_database(target, password):
    """Không có dữ liệu hợp lệ thì dừng hẳn: quét trên CSDL rỗng sẽ làm sai toàn bộ lịch sử."""
    names = _asset_names()
    if not names:
        sys.exit("Release chưa có dữ liệu. Hãy chạy seed trước.")
    with tempfile.TemporaryDirectory() as folder:
        _gh("release", "download", RELEASE_TAG, "--repo", _repo(), "--pattern", names[-1], "--dir", folder)
        blob = (Path(folder) / names[-1]).read_bytes()
    Path(target).write_bytes(unseal(derive_key(password, DB_SALT), blob))
    conn = sqlite3.connect(target)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            sys.exit("Dữ liệu tải về bị hỏng")
        if not conn.execute("SELECT COUNT(*) FROM channels").fetchone()[0]:
            sys.exit("Dữ liệu tải về không có kênh nào")
    finally:
        conn.close()


def push_database(source, password):
    """Tải bản mới lên xong mới xoá bản cũ, để lỗi giữa chừng không làm mất dữ liệu."""
    with tempfile.TemporaryDirectory() as folder:
        snapshot = Path(folder) / "snapshot.db"
        copy = sqlite3.connect(snapshot)
        origin = sqlite3.connect(source)
        try:
            origin.backup(copy)
        finally:
            origin.close()
            copy.close()
        now = db.now_vn()
        name = f"db-{now[:10].replace('-', '')}-{now[11:19].replace(':', '')}.enc"
        path = Path(folder) / name
        path.write_bytes(seal(derive_key(password, DB_SALT), snapshot.read_bytes()))
        _gh("release", "upload", RELEASE_TAG, str(path), "--repo", _repo())
    today = datetime.strptime(now[:10], "%Y-%m-%d")
    for old in assets_to_delete(_asset_names(), today):
        _gh("release", "delete-asset", RELEASE_TAG, old, "--repo", _repo(), "--yes")
    return name


def print_probe(conn, limit=5, checker=check_video_detail):
    """Thử lại vài video đã biết là riêng tư: nhiều "chưa rõ" nghĩa là YouTube đang chặn IP máy chủ."""
    rows = conn.execute("SELECT video_id FROM videos WHERE detail=? ORDER BY video_id LIMIT ?",
                        (db.DETAIL_PRIVATE, limit)).fetchall()
    results = [checker(row["video_id"]) for row in rows]
    print(f"Kiểm tra phân loại: riêng tư {results.count(db.DETAIL_PRIVATE)}/{len(results)}, "
          f"chưa rõ {results.count(db.DETAIL_UNKNOWN)}/{len(results)}")


def cycle(out="_site"):
    password = os.environ.get("DATA_PASSWORD")
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        sys.exit("Thiếu YOUTUBE_API_KEY")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "monitor.db"
        pull_database(path, password)
        conn = db.connect(path)
        try:
            scanner.finish_interrupted_runs(conn)
            trigger = "manual" if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" else "schedule"
            run_id = scanner.run_scan(YouTubeClient(key), trigger, conn=conn)
            maintenance.thin_stats(conn)
            run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            # Log của repo public ai cũng đọc được: chỉ in số đếm.
            print(f"Đợt quét: {run['channels_ok']} kênh OK, {run['channels_error']} lỗi, {run['new_count']} video mới, "
                  f"{run['hidden_count']} vừa ẩn, {run['reappeared_count']} xuất hiện lại")
            try:
                notifier.notify_run(conn, run_id, os.environ.get("MONITOR_PUBLIC_URL", ""))
            except Exception as err:
                print("Lỗi gửi thông báo:", type(err).__name__)
            print_probe(conn)
            shards = build_site(conn, out, password)
        finally:
            conn.close()
        print("Đã lưu:", push_database(path, password), "| Số mảnh dữ liệu:", shards)


def seed(source):
    password = os.environ.get("DATA_PASSWORD")
    derive_key(password, DB_SALT)
    if subprocess.run(["gh", "release", "view", RELEASE_TAG, "--repo", _repo()], capture_output=True).returncode:
        _gh("release", "create", RELEASE_TAG, "--repo", _repo(), "--title", "Dữ liệu đã mã hoá",
            "--notes", "Tệp do GitHub Actions tạo. Dữ liệu đã mã hoá, cần DATA_PASSWORD để đọc.")
    elif _asset_names():
        sys.exit("Release đã có dữ liệu, không ghi đè.")
    print("Đã lưu:", push_database(source, password))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "cycle":
        cycle()
    elif command == "seed" and len(sys.argv) > 2:
        seed(sys.argv[2])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
