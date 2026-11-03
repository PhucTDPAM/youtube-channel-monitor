"""Các việc chạy một lần cho bản online, dùng trong GitHub Actions hoặc trên máy.

python -m monitor.job scan            Quét một đợt rồi gửi thông báo
python -m monitor.job daily <file>    Rút gọn lịch sử, sao lưu về file, kiểm tra phân loại
python -m monitor.job probe           Kiểm tra trang YouTube có còn phân loại được không
python -m monitor.job migrate         Đưa data/monitor.db lên Turso (đọc .env.cloud)
"""
import os
import sys

from . import db, maintenance, notifier, scanner
from .youtube import YouTubeClient, check_video_detail

PROBE_LIMIT = 10


def scan():
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        sys.exit("Thiếu YOUTUBE_API_KEY")
    conn = db.connect()
    try:
        scanner.finish_interrupted_runs(conn)
        trigger = "manual" if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" else "schedule"
        run_id = scanner.run_scan(YouTubeClient(key), trigger, conn=conn)
        run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        print(f"Đợt {run_id}: {run['channels_ok']} kênh OK, {run['channels_error']} lỗi, "
              f"{run['new_count']} video mới, {run['hidden_count']} vừa ẩn, {run['reappeared_count']} xuất hiện lại. "
              f"{run['note'] or ''}")
        try:
            notifier.notify_run(conn, run_id, os.environ.get("MONITOR_PUBLIC_URL", ""))
        except Exception as err:
            print("Lỗi gửi thông báo:", type(err).__name__)
    finally:
        conn.close()


def probe():
    """So kết quả hiện tại với phân loại đã biết. Nhiều 'chưa rõ' nghĩa là YouTube đang chặn IP này."""
    conn = db.connect()
    try:
        known = conn.execute(
            f"SELECT video_id,detail FROM videos WHERE detail IN ('{db.DETAIL_PRIVATE}','{db.DETAIL_REMOVED}')"
            f" ORDER BY video_id LIMIT {PROBE_LIMIT}").fetchall()
    finally:
        conn.close()
    results = [(row["detail"], check_video_detail(row["video_id"])) for row in known]
    same = sum(1 for expected, got in results if expected == got)
    unknown = sum(1 for _, got in results if got == db.DETAIL_UNKNOWN)
    print(f"Kiểm tra phân loại: khớp {same}/{len(results)}, chưa rõ {unknown}/{len(results)}")
    return same, unknown, len(results)


def daily(target):
    conn = db.connect()
    copy = db.connect(target)
    try:
        maintenance.thin_stats(conn)
        print("Sao lưu:", maintenance.copy_tables(conn, copy))
    finally:
        copy.close()
        conn.close()
    probe()


def migrate():
    from .server import load_env
    load_env(db.ROOT / ".env.cloud")
    if not db.is_hosted():
        sys.exit("Thiếu TURSO_DATABASE_URL trong .env.cloud")
    local = db.connect(db.db_path())
    remote = db.connect()
    try:
        db.ensure_remote_schema(remote)
        existing = remote.execute("SELECT COUNT(*) AS n FROM channels").fetchone()["n"]
        if existing and "--force" not in sys.argv:
            sys.exit(f"Turso đã có {existing} kênh. Thêm --force nếu thật sự muốn ghi đè.")
        counts = maintenance.copy_tables(local, remote)
        for table, expected in counts.items():
            actual = remote.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            print(f"{table}: {actual}/{expected}")
            if actual != expected:
                sys.exit(f"Bảng {table} không khớp sau khi chép")
    finally:
        remote.close()
        local.close()
    print("Đã chép xong và đối chiếu số dòng khớp.")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "scan":
        scan()
    elif command == "daily" and len(sys.argv) > 2:
        daily(sys.argv[2])
    elif command == "probe":
        probe()
    elif command == "migrate":
        migrate()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
