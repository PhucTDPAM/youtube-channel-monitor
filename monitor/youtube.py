"""Truy cập YouTube Data API v3 và kiểm tra trạng thái trên trang xem video."""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import db

API = "https://www.googleapis.com/youtube/v3/"
CHANNEL_ID_RE = re.compile(r"UC[\w-]{22}")


class YouTubeError(Exception):
    pass


class QuotaExceeded(YouTubeError):
    """Hết quota trong ngày: dừng cả đợt quét, không thử tiếp từng kênh."""


def parse_channel_input(text):
    """Trả về (channel_id, handle). Một trong hai là None."""
    text = (text or "").strip()
    match = CHANNEL_ID_RE.search(text)
    if match:
        return match.group(0), None
    match = re.search(r"@([\w.-]+)", text)
    if match:
        return None, match.group(1)
    return None, None


class YouTubeClient:
    def __init__(self, api_key, timeout=30):
        self.api_key = api_key
        self.timeout = timeout

    def _get(self, endpoint, **params):
        url = API + endpoint + "?" + urllib.parse.urlencode(params)
        # Khoá đi qua header để không bao giờ lọt vào URL trong log hay thông báo lỗi.
        request = urllib.request.Request(url, headers={"X-Goog-Api-Key": self.api_key})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except urllib.error.HTTPError as err:
                reason = _error_reason(err)
                if reason in ("quotaExceeded", "dailyLimitExceeded"):
                    raise QuotaExceeded("YouTube API đã hết quota trong ngày") from None
                if err.code < 500 or attempt == 2:
                    raise YouTubeError(f"YouTube API lỗi {err.code}: {reason}") from None
            except (urllib.error.URLError, TimeoutError) as err:
                if attempt == 2:
                    raise YouTubeError(f"Không kết nối được YouTube API: {type(err).__name__}") from None
            time.sleep(2 ** attempt)
        raise YouTubeError("YouTube API không phản hồi")

    def channel_by_handle(self, handle):
        items = self._get("channels", part="id,snippet,contentDetails", forHandle=handle).get("items", [])
        return _channel_info(items[0]) if items else None

    def channels(self, channel_ids):
        found = {}
        for i in range(0, len(channel_ids), 50):
            batch = ",".join(channel_ids[i:i + 50])
            for item in self._get("channels", part="id,snippet,contentDetails", id=batch, maxResults=50).get("items", []):
                found[item["id"]] = _channel_info(item)
        return found

    def uploads(self, playlist_id):
        """Toàn bộ uploads. Lỗi giữa chừng sẽ ném ngoại lệ, không trả danh sách thiếu."""
        result, token = [], None
        while True:
            params = {"part": "snippet,contentDetails", "playlistId": playlist_id, "maxResults": 50}
            if token:
                params["pageToken"] = token
            try:
                data = self._get("playlistItems", **params)
            except YouTubeError as err:
                # Kênh chưa có video nào: YouTube báo playlist không tồn tại.
                if "playlistNotFound" in str(err) and not result:
                    return []
                raise
            for item in data.get("items", []):
                detail = item["contentDetails"]
                result.append({
                    "video_id": detail["videoId"],
                    "title": item["snippet"].get("title", ""),
                    "published_at": detail.get("videoPublishedAt") or item["snippet"].get("publishedAt"),
                })
            token = data.get("nextPageToken")
            if not token:
                return result

    def public_ids(self, video_ids):
        """Trong các ID đã cho, trả về tập ID API vẫn báo là công khai."""
        public = set()
        for i in range(0, len(video_ids), 50):
            batch = ",".join(video_ids[i:i + 50])
            for item in self._get("videos", part="status", id=batch, maxResults=50).get("items", []):
                if item.get("status", {}).get("privacyStatus") == "public":
                    public.add(item["id"])
        return public


    def video_stats(self, video_ids):
        """{video_id: {views, likes, comments}}. Video không công khai sẽ không có mặt."""
        found = {}
        for i in range(0, len(video_ids), 50):
            batch = ",".join(video_ids[i:i + 50])
            for item in self._get("videos", part="statistics", id=batch, maxResults=50).get("items", []):
                stats = item.get("statistics", {})
                found[item["id"]] = {
                    "views": _to_int(stats.get("viewCount")),
                    "likes": _to_int(stats.get("likeCount")),
                    "comments": _to_int(stats.get("commentCount")),
                }
        return found

    def channel_stats(self, channel_ids):
        """{channel_id: {subscribers, total_views, video_count}}."""
        found = {}
        for i in range(0, len(channel_ids), 50):
            batch = ",".join(channel_ids[i:i + 50])
            for item in self._get("channels", part="statistics", id=batch, maxResults=50).get("items", []):
                stats = item.get("statistics", {})
                found[item["id"]] = {
                    "subscribers": None if stats.get("hiddenSubscriberCount") else _to_int(stats.get("subscriberCount")),
                    "total_views": _to_int(stats.get("viewCount")),
                    "video_count": _to_int(stats.get("videoCount")),
                }
        return found


def _to_int(value):
    return int(value) if value not in (None, "") else None


def _channel_info(item):
    return {
        "channel_id": item["id"],
        "name": item.get("snippet", {}).get("title"),
        "uploads_playlist": item.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads"),
    }


def _error_reason(err):
    try:
        body = json.load(err)
        return body["error"]["errors"][0]["reason"]
    except Exception:
        return f"HTTP {err.code}"


def classify_playability(status, reason):
    """Chỉ kết luận khi tín hiệu rõ.

    UNPLAYABLE cũng xuất hiện ở video đang công khai khi truy cập ẩn danh,
    nên luôn được xếp là chưa rõ.
    """
    if status == "LOGIN_REQUIRED" and reason and "private" in reason.lower():
        return db.DETAIL_PRIVATE
    if status == "ERROR":
        return db.DETAIL_REMOVED
    return db.DETAIL_UNKNOWN


def check_video_detail(video_id, timeout=25):
    """Phân loại video không công khai qua trang xem video. Lỗi mạng trả về UNKNOWN."""
    request = urllib.request.Request(
        "https://www.youtube.com/watch?v=" + urllib.parse.quote(video_id) + "&hl=en",
        headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            page = response.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError):
        return db.DETAIL_UNKNOWN
    match = re.search(r'"playabilityStatus":\{"status":"([A-Z_]+)"(?:,"reason":"([^"]*)")?', page)
    return classify_playability(match.group(1), match.group(2)) if match else db.DETAIL_UNKNOWN
