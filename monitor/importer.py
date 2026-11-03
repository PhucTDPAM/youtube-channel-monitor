"""Nhập dữ liệu từ workbook Google Sheets cũ (.xlsx), đồng thời sửa dữ liệu lỗi.

Các sửa đổi khi nhập:
- Bỏ dòng trùng trong sheet Videos (khoá chính là video_id).
- Kênh không còn trong sheet Channels được giữ làm lịch sử nhưng active=0.
- Sự kiện NEW ghi nhận muộn hơn 48 giờ sau giờ đăng được đánh dấu là dữ liệu nền.
- last_seen của video còn trong uploads lấy theo lần quét thành công gần nhất của kênh.
- hidden_since lấy từ lần ẩn thật, không bị đổi bởi các dao động trạng thái sau đó.
- Thêm các đợt quét có trong Scan Logs nhưng thiếu trong Run History.

Dùng: python -m monitor.importer --xlsx duong_dan.xlsx [--classify] [--force]
"""
import argparse
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor

from . import db
from .youtube import check_video_detail

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
TAG = "{%s}" % MAIN
NS = {"m": MAIN}
CHANNEL_DONE = "Ngừng theo dõi"


def read_workbook(path):
    """Trả về {tên sheet: [dict theo chữ cái cột]}, không tính giá trị rỗng."""
    with zipfile.ZipFile(path) as archive:
        shared = ["".join(t.text or "" for t in si.iter(TAG + "t"))
                  for si in ET.fromstring(archive.read("xl/sharedStrings.xml")).findall("m:si", NS)]
        book = ET.fromstring(archive.read("xl/workbook.xml"))
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))}
        sheets = {}
        for sheet in book.find("m:sheets", NS):
            root = ET.fromstring(archive.read("xl/" + rels[sheet.get(RID)]))
            rows = []
            for r in root.find("m:sheetData", NS):
                row = {}
                for cell in r:
                    value = cell.find("m:v", NS)
                    if value is None or value.text in (None, ""):
                        continue
                    column = re.match(r"[A-Z]+", cell.get("r")).group()
                    row[column] = shared[int(value.text)] if cell.get("t") == "s" else value.text
                if row:
                    rows.append(row)
            sheets[sheet.get("name")] = rows
    return sheets


def vn_time(text):
    """Chuẩn hoá 'dd-mm-yyyy HH:MM' và 'yyyy-mm-dd HH:MM:SS' về cùng một định dạng."""
    if not text:
        return None
    match = re.fullmatch(r"(\d{2})-(\d{2})-(\d{4}) (\d{2}):(\d{2})", text.strip())
    if match:
        d, m, y, hh, mm = match.groups()
        return f"{y}-{m}-{d} {hh}:{mm}:00"
    return text.strip()


def number(text):
    return float(text) if text not in (None, "", "–") else None


def integer(text):
    return int(float(text)) if text not in (None, "", "–") else 0


def import_workbook(conn, sheets):
    channel_rows = sheets["Channels"][1:]
    dashboard = sheets["Dashboard"][3:]
    with conn:
        for table in ("channels", "videos", "changes", "runs", "scan_logs", "video_stats", "channel_stats"):
            conn.execute(f"DELETE FROM {table}")

        for row in channel_rows:
            conn.execute(
                "INSERT INTO channels(channel_id,name,active,uploads_playlist,last_scan_at,last_scan_status,"
                "manual_total,manual_total_since) VALUES(?,?,?,?,?,?,?,?)",
                (row["A"], row.get("B"), 1 if row.get("C") == "YES" else 0, row.get("D"), vn_time(row.get("E")),
                 row.get("F"), number(row.get("G")), vn_time(row.get("H"))))
        active_ids = {row["A"] for row in channel_rows}
        for row in dashboard:
            if row.get("B") and row["B"] not in active_ids:
                conn.execute(
                    "INSERT INTO channels(channel_id,name,active,last_scan_at,last_scan_status) VALUES(?,?,0,?,?)",
                    (row["B"], row.get("A"), vn_time(row.get("J")), CHANNEL_DONE))

        change_rows = sheets["Video Changes"][1:]
        for row in change_rows:
            late = row.get("G") == db.NEW and _late_for(row, sheets)
            conn.execute(
                "INSERT INTO changes(at,run_id,channel_id,channel_name,video_id,title,type,note,is_baseline)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (vn_time(row["A"]), row.get("B"), row.get("C"), row.get("D"), row.get("E"), row.get("F"),
                 row["G"], row.get("H"), 1 if late else 0))

        hidden_since = {}
        for row in conn.execute(
                "SELECT video_id, MAX(at) AS at FROM changes WHERE type IN (?,?) GROUP BY video_id", db.HIDE_EVENTS):
            hidden_since[row["video_id"]] = row["at"]
        hidden_sheet = {row["H"]: row for row in sheets["Hidden Videos"][1:]}
        channel_scan = {row["A"]: vn_time(row.get("E")) for row in channel_rows if row.get("F") == "OK"}

        for row in sheets["Videos"][1:]:
            video_id, channel_id, status = row["B"], row["A"], row["G"]
            last_seen = vn_time(row.get("F"))
            since = None
            if status == db.IN_UPLOADS:
                last_seen = channel_scan.get(channel_id, last_seen)
            else:
                hidden = hidden_sheet.get(video_id)
                since = hidden_since.get(video_id) or (vn_time(hidden["F"]) if hidden else vn_time(row.get("H")))
                if hidden:
                    last_seen = vn_time(hidden.get("G")) or last_seen
            conn.execute(
                "INSERT INTO videos(video_id,channel_id,title,published_at,first_seen,last_seen,status,status_changed,hidden_since)"
                " VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(video_id) DO NOTHING",
                (video_id, channel_id, row.get("C"), row.get("D"), vn_time(row.get("E")), last_seen, status,
                 vn_time(row.get("H")), since))

        for row in sheets["Run History"][1:]:
            conn.execute(
                "INSERT OR REPLACE INTO runs(run_id,started_at,finished_at,channels_ok,channels_error,new_count,"
                "hidden_count,reappeared_count,channels_hidden,trigger,note) VALUES(?,?,?,?,?,?,?,?,?,'sheet',?)",
                (row["C"], vn_time(row.get("A")), vn_time(row.get("B")), integer(row.get("D")), integer(row.get("E")),
                 integer(row.get("F")), integer(row.get("G")), integer(row.get("H")), integer(row.get("I")), row.get("J")))
        for row in sheets["Scan Logs"][1:]:
            conn.execute(
                "INSERT INTO scan_logs(at,run_id,channel_id,channel_name,result,detail) VALUES(?,?,?,?,?,?)",
                (vn_time(row.get("A")), row.get("B"), row.get("C"), row.get("D"), row.get("E"), row.get("F")))
        conn.execute("""
            INSERT INTO runs(run_id,started_at,finished_at,channels_ok,channels_error,trigger,note)
            SELECT run_id, MIN(at), MAX(at), SUM(result='OK'), SUM(result='ERROR'), 'sheet',
                   'Khôi phục từ Scan Logs'
            FROM scan_logs WHERE run_id IS NOT NULL AND run_id NOT IN (SELECT run_id FROM runs) GROUP BY run_id""")
        conn.execute("""
            UPDATE runs SET
              new_count=(SELECT COUNT(*) FROM changes c WHERE c.run_id=runs.run_id AND c.type=? AND c.is_baseline=0),
              hidden_count=(SELECT COUNT(*) FROM changes c WHERE c.run_id=runs.run_id AND c.type IN (?,?))
            WHERE note='Khôi phục từ Scan Logs'""", (db.NEW,) + db.HIDE_EVENTS)


def _late_for(change_row, sheets):
    lookup = sheets.setdefault("_published", {r["B"]: r.get("D") for r in sheets["Videos"][1:]})
    return db.is_late_detection(lookup.get(change_row.get("E")), vn_time(change_row["A"]))


def classify_hidden(conn, checker=check_video_detail, workers=4):
    """Phân loại Private/đã gỡ cho các video đang không công khai."""
    ids = [r["video_id"] for r in conn.execute(
        "SELECT video_id FROM videos WHERE status=?", (db.UNAVAILABLE,))]
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(checker, ids))
    now = db.now_vn()
    with conn:
        for video_id, detail in zip(ids, results):
            conn.execute("UPDATE videos SET detail=?, detail_checked_at=? WHERE video_id=?", (detail, now, video_id))
    return len(ids)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Nhập dữ liệu từ workbook YouTube Channel Monitor")
    parser.add_argument("--xlsx", required=True)
    parser.add_argument("--classify", action="store_true", help="Phân loại video ẩn qua trang xem video")
    parser.add_argument("--force", action="store_true", help="Sao lưu CSDL hiện có rồi ghi đè")
    args = parser.parse_args()

    path = db.db_path()
    if path.exists() and path.stat().st_size:
        probe = db.connect(path)
        has_data = probe.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
        probe.close()
        if has_data and not args.force:
            sys.exit(f"{path} đã có dữ liệu. Thêm --force để sao lưu rồi ghi đè.")
        if has_data:
            backup = path.with_name(f"{path.stem}.backup-{time.strftime('%Y%m%d-%H%M%S')}.db")
            shutil.copy2(path, backup)
            print("Đã sao lưu:", backup)

    conn = db.connect(path)
    import_workbook(conn, read_workbook(args.xlsx))
    if args.classify:
        print("Đã phân loại", classify_hidden(conn), "video")
    for table in ("channels", "videos", "changes", "runs", "scan_logs"):
        print(table, conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    conn.close()


if __name__ == "__main__":
    main()
