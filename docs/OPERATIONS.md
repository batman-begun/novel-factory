# Chạy và vận hành local

## Cài từ clone

Chạy ở repo root, dùng Python 3.11+ và virtual environment. Baseline local dùng 3.14, CI kiểm thêm 3.11.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m novelcrawl.server
```

Windows dùng `.venv\Scripts\python.exe` ở các lệnh tương ứng. App mặc định ở `http://127.0.0.1:8770/` và `/translate`. Dữ liệu mới được tạo trong `data/`. Cài dependencies có dùng mạng. Suite dùng fixture/stub local và không cần credentials.

## Cấu hình app

| Biến | Mặc định | Công dụng |
| --- | --- | --- |
| `NOVELCRAWL_DATA` | `data` | Data root cho cả ba module |
| `NOVELCRAWL_DELAY` | `1.0` | Giây giữa request crawl |
| `PORT` | `8770` | Cổng app loopback |
| `GEMINI_API_KEY` | rỗng | Credential khi profile Gemini được chạy |
| `OPENROUTER_API_KEY` | rỗng | Credential khi profile OpenRouter được chạy |

```sh
NOVELCRAWL_DATA=/path/to/local-data PORT=8771 .venv/bin/python -m novelcrawl.server
```

Mỗi data root dùng một server process. Các đường dẫn config domain/mirror/rules hiện được tìm theo working directory, vì vậy mở app từ repo root. Dừng app trước khi sao lưu toàn bộ data root để giữ DB và artifacts nhất quán. Giữ bản sao trước khi chạy thử migration.

## Provider và profile

`configs/translation/*.example.json` là ví dụ cần chỉnh model/quota. Có thể copy thành `*.local.json` đã được Git ignore. Giá trị rpm trong ví dụ là pacing của app. Cap bằng 0 nghĩa app chưa đặt cap đó, provider vẫn có giới hạn riêng.

Key được đọc từ environment của process. `key_env` chỉ chứa tên biến. UI không nhận và SQLite không lưu API key. App chưa tự nạp `.env`, vì vậy đặt env trước khi khởi động lại server/CLI, hoặc dùng secret mechanism của coding platform. Local profile cần một OpenAI-compatible model server có sẵn trên loopback. Đọc [PRODUCT](PRODUCT.md) về free-only trước generate thật.

## Hành trình ba module

1. Crawl ở `/`, nhập URL và Probe để kiểm chương/mẫu, sửa site config nếu cần, rồi Crawl. File JSONL/QA/XLSX nằm trong `<data>/books/`, UI cho tải XLSX.
2. Mở `/translate`, chọn artifact trong data root rồi Import snapshot. Chọn phạm vi/profile/settings và Create, xem Plan rồi Start. Nguồn/range partial cần được chấp nhận rõ và đầu ra giữ cờ partial.
3. Khi raw run hoàn tất và đủ result, tạo Audit từ run đó với profile được chọn. Start Audit, review Chinese/raw/current/corrections, khóa revision và tải JSONL/XLSX/TXT/DOCX.

CLI Crawl đặt `--data` sau subcommand.

```sh
.venv/bin/python -m novelcrawl probe '<url>' --data data
.venv/bin/python -m novelcrawl crawl '<url>' --data data
.venv/bin/python -m novelcrawl jobs --data data
.venv/bin/python -m novelcrawl resume <job_id> --data data
```

CLI Translate/Audit đặt `--data` trước subcommand.

```sh
.venv/bin/python -m noveltranslate --data data import '<book-directory>'
.venv/bin/python -m noveltranslate --data data books
.venv/bin/python -m noveltranslate --data data create <snapshot_id> \
  --profile configs/translation/local.local.json --start 1 --end 1
.venv/bin/python -m noveltranslate --data data plan <translation_run_id>
.venv/bin/python -m noveltranslate --data data run <translation_run_id>
.venv/bin/python -m noveltranslate --data data audit <translation_run_id> \
  --profile configs/translation/local.local.json
.venv/bin/python -m noveltranslate --data data run <audit_run_id>
.venv/bin/python -m noveltranslate --data data export <audit_run_id> output.xlsx --allow-partial
```

`import`, `create`, `plan` không gọi model. `preflight --profile ...` gọi metadata provider và chưa tạo bản dịch. Các lệnh `run`, `resume`, `retry_failed` có thể generate thật. `audit` tạo job, lệnh `run` thực thi nó.

## Phục hồi và lỗi

- Crawl Ctrl-C lưu paused. Server restart nhận job dở là interrupted. Resume giữ page đã xong, sửa artifact checkpoint hỏng và retry phần lỗi. Đọc qa.json để hiểu failed/partial.
- Translate/Audit có pause, cancel, resume và retry_failed. Pause có thể chờ request đang chạy checkpoint xong. Cancel ngăn commit response đến sau. Worker crash cần lease hết hạn trước khi nhận lại, mặc định 150 giây.
- `waiting_quota` giữ deadline và cần Resume sau deadline. Pause/restart không xóa cooldown. Thử lại đúng profile đã đóng băng. Đổi profile/settings/glossary cần job mới.
- Export draft trong khi retry/thiếu coverage cần `--allow-partial`. Kiểm manifest trước khi sử dụng file. Lock giữ revision, human approval chưa có.

## Publication và release

Repo public giữ code, fixture và tài liệu. Runtime DB, HTML cache, truyện và file xuất nằm ngoài Git. Chưa có hosted deployment hoặc release/tag được chốt. Trước một lần phát hành đã được giao, chạy suite, cập nhật HANDOFF với SHA/CI, nếu deploy thì ghi môi trường, URL và đường rollback thực tế.
