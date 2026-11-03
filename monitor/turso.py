"""Kết nối Turso qua HTTP, không cần thư viện ngoài. API giống phần sqlite3 mà app đang dùng.

Khác sqlite3 ở một điểm có chủ đích: lệnh ghi được gom lại đến commit rồi gửi một lần
trong một transaction, nên lệnh đọc chỉ thấy dữ liệu đã commit. Nhờ vậy một đợt quét
không tốn một lượt mạng cho mỗi video, và transaction không mở trong lúc chờ YouTube.
"""
import json
import time
import urllib.error
import urllib.request

WRITE_WORDS = ("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP")
CHUNK_SIZE = 400
RETRY_STATUS = (429, 503)


class TursoError(Exception):
    pass


class Row:
    """Đọc được bằng row["cột"], row[0] và dict(row), như sqlite3.Row."""
    __slots__ = ("_names", "_values")

    def __init__(self, names, values):
        self._names = names
        self._values = values

    def keys(self):
        return list(self._names)

    def __getitem__(self, key):
        if isinstance(key, str):
            return self._values[self._names.index(key)]
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


class Cursor:
    def __init__(self, rows=(), rowcount=-1):
        self._rows = list(rows)
        self.rowcount = rowcount

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def __iter__(self):
        return iter(self.fetchall())


def _encode(value):
    if value is None:
        return {"type": "null"}
    if isinstance(value, int):  # Gồm cả bool, như sqlite3.
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, str):
        return {"type": "text", "value": value}
    raise TypeError(f"Kiểu dữ liệu không hỗ trợ: {type(value).__name__}")


def _decode(cell):
    kind = cell["type"]
    if kind == "null":
        return None
    if kind == "integer":
        return int(cell["value"])
    if kind == "float":
        return float(cell["value"])
    return cell["value"]


def _statement(sql, params=()):
    stmt = {"sql": sql, "want_rows": True}
    if isinstance(params, dict):
        stmt["named_args"] = [{"name": k, "value": _encode(v)} for k, v in params.items()]
    else:
        stmt["args"] = [_encode(v) for v in params]
    return stmt


def _batch(statements):
    """Mỗi lệnh chỉ chạy khi lệnh trước thành công."""
    steps = []
    for index, stmt in enumerate(statements):
        step = {"stmt": stmt}
        if index:
            step["condition"] = {"type": "ok", "step": index - 1}
        steps.append(step)
    return {"type": "batch", "batch": {"steps": steps}}


def _is_write(sql):
    return sql.lstrip().split(None, 1)[0].upper() in WRITE_WORDS


class TursoConnection:
    def __init__(self, url, token, timeout=30, chunk_size=CHUNK_SIZE):
        self.base_url = url.replace("libsql://", "https://", 1).rstrip("/")
        self.token = token
        self.timeout = timeout
        self.chunk_size = chunk_size
        self._pending = []

    def _post(self, base_url, body, retries=2):
        request = urllib.request.Request(
            base_url + "/v2/pipeline", data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        for attempt in range(retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except urllib.error.HTTPError as err:
                if err.code not in RETRY_STATUS or attempt == retries:
                    detail = err.read(300).decode("utf-8", "replace")
                    raise TursoError(f"Turso lỗi {err.code}: {detail}") from None
            except (urllib.error.URLError, TimeoutError) as err:
                # Lệnh ghi có thể đã chạy dù mất phản hồi, nên chỉ lệnh đọc mới được thử lại.
                if "baton" in body or attempt == retries:
                    raise TursoError(f"Không kết nối được Turso: {type(err).__name__}") from None
            time.sleep(2 ** attempt)
        raise TursoError("Turso không phản hồi")

    def execute(self, sql, params=()):
        if _is_write(sql):
            self._pending.append(_statement(sql, params))
            return Cursor()
        body = {"requests": [{"type": "execute", "stmt": _statement(sql, params)}, {"type": "close"}]}
        result = self._post(self.base_url, body)["results"][0]
        if result["type"] != "ok":
            raise TursoError(result["error"]["message"])
        data = result["response"]["result"]
        names = [col["name"] for col in data["cols"]]
        return Cursor([Row(names, [_decode(cell) for cell in row]) for row in data["rows"]])

    def commit(self):
        if not self._pending:
            return
        pending, self._pending = self._pending, []
        begin, commit = _statement("BEGIN"), _statement("COMMIT")
        chunks = [pending[i:i + self.chunk_size] for i in range(0, len(pending), self.chunk_size)]
        chunks[0] = [begin] + chunks[0]
        chunks[-1] = chunks[-1] + [commit]
        base_url, baton = self.base_url, None
        for index, chunk in enumerate(chunks):
            requests = [_batch(chunk)]
            if index == len(chunks) - 1:
                requests.append({"type": "close"})
            reply = self._post(base_url, {"baton": baton, "requests": requests})
            baton = reply.get("baton")
            base_url = reply.get("base_url") or base_url
            error = self._batch_error(reply["results"][0])
            if error:
                # Đóng luồng mà chưa COMMIT thì Turso tự huỷ cả transaction.
                if baton:
                    self._post(base_url, {"baton": baton, "requests": [{"type": "close"}]})
                raise TursoError(error)

    @staticmethod
    def _batch_error(result):
        if result["type"] != "ok":
            return result["error"]["message"]
        for error in result["response"]["result"]["step_errors"]:
            if error:
                return error["message"]
        return None

    def rollback(self):
        self._pending = []

    def close(self):
        self._pending = []

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        if kind is None:
            self.commit()
        else:
            self.rollback()
        return False
