# YouTube Channel Monitor

Web theo dõi video mới đăng, video không còn công khai và video xuất hiện lại trên nhiều kênh YouTube.
Chỉ cần Python 3.11 trở lên, không phải cài thêm thư viện.

## Chạy

```powershell
copy .env.example .env      # rồi điền YOUTUBE_API_KEY
python -m monitor.server    # mở http://127.0.0.1:8787
```

Chưa có khoá API thì web vẫn mở để xem dữ liệu đã lưu, nhưng chưa quét được.

## Chạy nền

```powershell
python -m monitor.service install    # tự chạy khi đăng nhập Windows và khởi động ngay
python -m monitor.service status
python -m monitor.service stop       # dừng; start để chạy lại
python -m monitor.service uninstall  # gỡ tự chạy và dừng server
```

Server chạy không có cửa sổ và ghi lỗi vào `data/monitor.log`. Sau khi đổi `.env` hoặc mã nguồn, hãy chạy
`stop` rồi `start`. Khi máy ngủ hoặc tắt, các đợt quét bị lỡ không chạy lại từng đợt: server quét bù một lần
ngay khi hoạt động trở lại. Dữ liệu tự sao lưu mỗi ngày vào `data/backups/`, giữ 14 bản gần nhất.

## Cấu hình (`.env`)

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `YOUTUBE_API_KEY` | trống | Khoá YouTube Data API v3 |
| `SCAN_INTERVAL_MINUTES` | `60` | Chu kỳ quét tự động, `0` để chỉ quét thủ công |
| `MONITOR_HOST`, `MONITOR_PORT` | `127.0.0.1`, `8787` | Địa chỉ web |
| `MONITOR_PASSWORD` | trống | Bắt buộc khi mở ra ngoài máy; hãy đặt sau HTTPS nếu mở ra internet |

Lịch quét chỉ chạy khi server đang chạy. Mỗi đợt tốn khoảng 1 đơn vị quota cho mỗi 50 video,
còn trang xem video của YouTube chỉ được đọc để phân loại video đã ẩn.

## Lượt xem và thông báo

Mỗi đợt quét lưu lượt xem của kênh, lượt xem của video đăng trong 7 ngày gần nhất, và của video cũ hơn mỗi 6 giờ.
Lịch sử chỉ thêm dòng khi số liệu thay đổi; sau 90 ngày chỉ giữ số cuối của mỗi ngày. YouTube không cung cấp
lịch sử nên dữ liệu chỉ có từ đợt quét đầu tiên có khoá API. "Lượt xem trước khi ẩn" là số gần nhất đã lưu, có thể cũ tối đa 6 giờ.

Thông báo là thông báo Windows do server gửi, nên không cần mở web. Bật tắt từng loại ở trang "Quản lý kênh".
Bấm vào thông báo sẽ mở trang tương ứng. Nguồn gửi hiện là "Windows PowerShell".

## Nhập lại dữ liệu từ Google Sheet

Tải Sheet dạng `.xlsx`, rồi chạy:

```powershell
python -m monitor.importer --xlsx duong_dan.xlsx --classify --force
```

`--force` sao lưu CSDL hiện có trong `data/` rồi ghi đè toàn bộ. `--classify` phân loại video ẩn.

## Cách tính số liệu

- **Video công khai, đang ẩn:** chỉ tính các kênh đang theo dõi.
- **Tỉ lệ ẩn:** đang ẩn ÷ (công khai + đang ẩn).
- **Tổng video:** số nhập tay + video mới kể từ lúc nhập.
- **Video chưa thấy:** tổng video − số đã theo dõi, trên các kênh có số nhập tay. Không đồng nghĩa với video bị ẩn.
- **Video mới:** không tính lần quét đầu của kênh và video ghi nhận muộn hơn 48 giờ sau khi đăng.
- **Phát hiện:** thời điểm công cụ phát hiện video bị ẩn. Rê chuột vào đó để xem khoảng thời gian video thực sự bị ẩn.
- **Nhóm kênh:** suy ra từ tên kênh theo luật `CHANNEL_GROUPS` trong `web/app.js`, chỉ để dễ xem, không ảnh hưởng số liệu.

## Phân loại video ẩn

| Tín hiệu | Hiển thị |
|---|---|
| API vẫn báo công khai nhưng video không có trong uploads | Công khai, rời uploads |
| Trang xem video báo `Private video` | Riêng tư |
| Trang xem video trả `ERROR` | Đã xoá hoặc bị gỡ |
| Còn lại, kể cả `UNPLAYABLE` (cũng gặp ở video đang công khai) | Chưa rõ |

Phân loại này dựa vào nội dung trang YouTube nên có thể sai nếu YouTube đổi cách hiển thị.

Lỗi API trong lúc quét không bao giờ làm video bị đánh dấu ẩn: dữ liệu của kênh được giữ nguyên và kênh
hiện trạng thái lỗi. Khi hết quota, đợt quét dừng lại.

## Bản online (chỉ dùng GitHub)

| Phần | Chạy ở đâu |
|---|---|
| Quét mỗi giờ | GitHub Actions: `.github/workflows/monitor.yml` |
| Dữ liệu | Tệp mã hoá trong Release `db`, giữ 24 bản mới nhất và bản cuối mỗi ngày trong 14 ngày |
| Web | GitHub Pages, tạo bởi `monitor/site.py`, giải mã trên trình duyệt bằng `web/static.js` |
| Thông báo | Bình luận trong một issue, chỉ có số đếm vì repo public |

**Secrets cần có:** `YOUTUBE_API_KEY`, `DATA_PASSWORD`. Mất `DATA_PASSWORD` thì không đọc được dữ liệu.

**Giới hạn:** web chỉ để xem. Repo public nên code, log Actions và nội dung issue ai cũng đọc được;
không in tên kênh hay tiêu đề video ra những nơi đó.

**Khôi phục dữ liệu về máy:** tải tệp `.enc` mới nhất trong Release `db` rồi giải mã bằng `site.unseal`
với khoá `site.derive_key(mật khẩu, site.DB_SALT)`.

`monitor/turso.py`, `monitor/job.py`, `api/index.py` và `vercel.json` là phương án Vercel + Turso,
hiện không dùng; cần web sửa được dữ liệu thì chuyển sang phương án đó.

## Kiểm thử

```powershell
python -m unittest tests.test_monitor tests.test_http tests.test_cloud tests.test_site
```

## Cấu trúc

- `monitor/youtube.py`: gọi YouTube API, phân loại trạng thái
- `monitor/scanner.py`: đối chiếu và ghi thay đổi
- `monitor/reports.py`: tính số liệu cho web
- `monitor/importer.py`: nhập từ Google Sheet
- `monitor/server.py`: web server, API, lịch quét
- `monitor/service.py`: cài đặt chạy nền
- `monitor/notifier.py`: thông báo qua GitHub, Telegram hoặc Windows
- `monitor/site.py`: chu trình của bản online và tạo trang tĩnh mã hoá
- `monitor/turso.py`: kết nối Turso
- `monitor/job.py`: quét, sao lưu và chép dữ liệu cho bản online
- `monitor/maintenance.py`: sao lưu, rút gọn lịch sử
- `web/`: giao diện
- `data/monitor.db`: dữ liệu (không đưa lên git)
