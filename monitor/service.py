"""Quản lý chạy nền trên Windows.

python -m monitor.service install    Tự chạy khi đăng nhập Windows và khởi động ngay
python -m monitor.service uninstall  Gỡ tự chạy và dừng server
python -m monitor.service start | stop | status
"""
import os
import socket
import subprocess
import sys
from pathlib import Path

from . import db

SHORTCUT_NAME = "YouTube Channel Monitor.lnk"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0)


def pid_file():
    return db.db_path().parent / "monitor.pid"


def pythonw():
    candidate = Path(sys.executable).with_name("pythonw.exe")
    return candidate if candidate.exists() else Path(sys.executable)


def shortcut_path():
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / SHORTCUT_NAME


def autostart_enabled():
    return sys.platform == "win32" and shortcut_path().exists()


def _powershell(script, **env):
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env=dict(os.environ, **env), check=True, capture_output=True, text=True,
        creationflags=CREATE_NO_WINDOW).stdout.strip()


def _address():
    host = os.environ.get("MONITOR_HOST", "127.0.0.1")
    return ("127.0.0.1" if host == "0.0.0.0" else host), int(os.environ.get("MONITOR_PORT", "8787"))


def is_running():
    try:
        with socket.create_connection(_address(), timeout=2):
            return True
    except OSError:
        return False


def install_shortcut():
    _powershell(
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK_PATH);"
        "$s.TargetPath = $env:LNK_TARGET; $s.Arguments = '-m monitor.server';"
        "$s.WorkingDirectory = $env:LNK_DIR; $s.WindowStyle = 7;"
        "$s.Description = 'YouTube Channel Monitor'; $s.Save()",
        LNK_PATH=str(shortcut_path()), LNK_TARGET=str(pythonw()), LNK_DIR=str(db.ROOT))


def start():
    if is_running():
        return False
    subprocess.Popen(
        [str(pythonw()), "-m", "monitor.server"], cwd=db.ROOT,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW, close_fds=True)
    return True


def stop():
    """Chỉ dừng khi PID trong file đúng là server này, phòng PID đã bị dùng lại."""
    path = pid_file()
    if not path.exists():
        return False
    pid = path.read_text().strip()
    if not pid.isdigit():
        return False
    command = _powershell(
        "(Get-CimInstance Win32_Process -Filter \"ProcessId=$env:TARGET_PID\").CommandLine", TARGET_PID=pid)
    if "monitor.server" not in command:
        path.unlink(missing_ok=True)
        return False
    subprocess.run(["taskkill", "/PID", pid, "/F"], check=True, capture_output=True, creationflags=CREATE_NO_WINDOW)
    path.unlink(missing_ok=True)
    return True


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    from .server import load_env
    load_env()
    command = sys.argv[1] if len(sys.argv) > 1 else "status"
    if command == "install":
        install_shortcut()
        print("Đã bật tự chạy khi đăng nhập Windows:", shortcut_path())
        print("Đã khởi động server." if start() else "Server đang chạy sẵn.")
    elif command == "uninstall":
        shortcut_path().unlink(missing_ok=True)
        print("Đã gỡ tự chạy.")
        print("Đã dừng server." if stop() else "Không có server nền nào để dừng.")
    elif command == "start":
        print("Đã khởi động server." if start() else "Server đang chạy sẵn.")
    elif command == "stop":
        print("Đã dừng server." if stop() else "Không có server nền nào để dừng.")
    elif command == "status":
        host, port = _address()
        print("Server:", f"đang chạy tại http://{host}:{port}" if is_running() else "đã dừng")
        print("Tự chạy khi đăng nhập:", "bật" if autostart_enabled() else "tắt")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
