"""Thông báo sau mỗi đợt quét: Telegram nếu đã cấu hình, nếu không thì Windows.

Lỗi thông báo không bao giờ làm hỏng đợt quét.
"""
import json
import logging
import os
import subprocess
import sys
import urllib.error
import urllib.request

from . import db

log = logging.getLogger("monitor")

DEFAULTS = {"notify_hidden": "1", "notify_new": "0", "notify_errors": "1"}
ISSUE_TITLE = "Thông báo giám sát kênh"

# Nội dung đi qua biến môi trường và được escape trong PowerShell, nên tên kênh
# hay tiêu đề video không thể chèn lệnh hoặc XML.
TOAST_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$title = [Security.SecurityElement]::Escape($env:MONITOR_TOAST_TITLE)
$body = [Security.SecurityElement]::Escape($env:MONITOR_TOAST_BODY)
$url = [Security.SecurityElement]::Escape($env:MONITOR_TOAST_URL)
$xml = "<toast activationType='protocol' launch='$url'><visual><binding template='ToastGeneric'><text>$title</text><text>$body</text></binding></visual></toast>"
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadXml($xml)
$toast = [Windows.UI.Notifications.ToastNotification]::new($doc)
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($toast)
"""


def send_toast(title, body, url):
    """Trả về True nếu đã gửi. Máy không phải Windows thì bỏ qua."""
    if sys.platform != "win32":
        return False
    env = dict(os.environ, MONITOR_TOAST_TITLE=title, MONITOR_TOAST_BODY=body, MONITOR_TOAST_URL=url)
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", TOAST_SCRIPT],
            env=env, check=True, capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW)
        return True
    except (OSError, subprocess.SubprocessError) as err:
        stderr = getattr(err, "stderr", b"") or b""
        log.error("Không gửi được thông báo: %s %s", type(err).__name__, stderr[:300].decode("utf-8", "replace"))
        return False


def _telegram_config():
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    return (token, chat) if token and chat else None


def send_telegram(title, body, url, timeout=15):
    """Gửi dạng chữ thường, nên tên kênh hay tiêu đề video không thể chèn định dạng."""
    token, chat = _telegram_config()
    text = "\n".join(part for part in (title, body, url) if part)[:4000]
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat, "text": text}).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout):
            return True
    except urllib.error.HTTPError as err:
        log.error("Telegram từ chối thông báo: HTTP %s", err.code)
    except (urllib.error.URLError, TimeoutError) as err:
        # Chỉ ghi loại lỗi: URL có chứa token của bot.
        log.error("Không gửi được Telegram: %s", type(err).__name__)
    return False


def _github_api(method, path, payload=None):
    request = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}{path}",
        data=json.dumps(payload).encode("utf-8") if payload is not None else None, method=method,
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json",
                 "User-Agent": "channel-monitor"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def send_github(title, body, url):
    """Ghi vào một issue duy nhất để GitHub gửi thông báo cho chủ repo.

    Repo là public nên cố ý bỏ qua body: tên kênh chỉ xem được sau khi mở khoá web.
    """
    text = "\n\n".join(part for part in (title, url) if part)
    try:
        issues = _github_api("GET", "/issues?state=open&creator=github-actions%5Bbot%5D&per_page=20")
        current = next((i for i in issues if i["title"] == ISSUE_TITLE), None)
        if current:
            _github_api("POST", f"/issues/{current['number']}/comments", {"body": text})
        else:
            _github_api("POST", "/issues", {"title": ISSUE_TITLE, "body": text})
        return True
    except urllib.error.HTTPError as err:
        log.error("GitHub từ chối thông báo: HTTP %s", err.code)
    except (urllib.error.URLError, TimeoutError) as err:
        log.error("Không gửi được thông báo GitHub: %s", type(err).__name__)
    return False


def can_send():
    return bool(_telegram_config()) or sys.platform == "win32"


def send(title, body, url):
    if _telegram_config():
        return send_telegram(title, body, url)
    if os.environ.get("MONITOR_NOTIFY_ISSUE"):
        return send_github(title, body, url)
    return send_toast(title, body, url)


def get_settings(conn):
    stored = {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM settings")}
    return {key: stored.get(key, default) == "1" for key, default in DEFAULTS.items()}


def set_setting(conn, key, enabled):
    if key not in DEFAULTS:
        raise KeyError(key)
    with conn:
        conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, "1" if enabled else "0"))


def _top_channels(conn, run_id, types, limit=3):
    marks = ",".join("?" * len(types))
    rows = conn.execute(
        f"SELECT channel_name, COUNT(*) AS n FROM changes WHERE run_id=? AND is_baseline=0 AND type IN ({marks})"
        " GROUP BY channel_name ORDER BY n DESC, channel_name", (run_id, *types)).fetchall()
    total = sum(r["n"] for r in rows)
    parts = [f"{r['channel_name']}: {r['n']}" for r in rows[:limit]]
    if len(rows) > limit:
        parts.append(f"+{len(rows) - limit} kênh")
    return total, len(rows), ", ".join(parts)


def build_message(conn, run_id):
    """Trả về (tiêu đề, nội dung, trang cần mở) hoặc None nếu không có gì đáng báo."""
    settings = get_settings(conn)
    lines, title, page = [], None, "overview"
    if settings["notify_hidden"]:
        total, channels, detail = _top_channels(conn, run_id, db.HIDE_EVENTS)
        if total:
            title, page = f"{total} video vừa bị ẩn ở {channels} kênh", "hidden/new"
            lines.append(detail)
        back, _, detail = _top_channels(conn, run_id, (db.REAPPEARED,))
        if back:
            title = title or f"{back} video xuất hiện lại"
            lines.append(f"Xuất hiện lại: {detail}")
    if settings["notify_new"]:
        total, channels, detail = _top_channels(conn, run_id, (db.NEW,))
        if total:
            title = title or f"{total} video mới ở {channels} kênh"
            lines.append(f"Video mới: {detail}")
    if settings["notify_errors"]:
        run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        previous = conn.execute(
            "SELECT channels_error FROM runs WHERE started_at<? AND finished_at IS NOT NULL ORDER BY started_at DESC LIMIT 1",
            (run["started_at"],)).fetchone()
        # Chỉ báo khi lỗi vừa xuất hiện, để lỗi kéo dài không gửi tin mỗi đợt.
        if run["channels_error"] and not (previous and previous["channels_error"]):
            title = title or f"{run['channels_error']} kênh quét lỗi"
            lines.append(run["note"] or f"{run['channels_error']} kênh quét lỗi")
            if page == "overview":
                page = "runs"
    return (title, "\n".join(lines), page) if title else None


def notify_run(conn, run_id, base_url, sender=send):
    message = build_message(conn, run_id)
    if not message:
        return False
    title, body, page = message
    return sender(title, body, f"{base_url}/#{page}")
