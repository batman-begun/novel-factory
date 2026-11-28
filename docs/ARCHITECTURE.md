# Kiến trúc và bản đồ code

## Luồng chạy

`python -m novelcrawl.server` mở app FastAPI chung. `novelcrawl/server.py` tạo crawler DB/fetcher, mount router từ `noveltranslate/api.py`, phục vụ `/` và `/translate`. Hai UI là HTML/CSS/JavaScript tĩnh, chưa có frontend build step. App dùng Python worker thread và SQLite trên máy local.

```text
URL → Crawl pipeline → source JSONL + QA + XLSX
                         ↓ import immutable snapshot
                 Translate run → raw + revisions
                                      ↓ completed run
                               Audit run → corrections
                                      ↓ review / lock
                           JSONL / XLSX / TXT / DOCX
```

## Crawl

`sources.py` chọn config domain, Legado subset, adapter được nhận diện hoặc generic. `fetch.py` lo charset, cache HTML gzip, retry/backoff, circuit breaker, user-agent profile và mirror. Challenge/blocked content được phát hiện để báo lỗi theo giới hạn nguồn.

`pipeline.py` resolve plan và đóng băng adapter/config, tạo task, ghi từng page atomic, đối chiếu nhãn chương/provenance, assemble thành chapters/segments/blocks rồi QA/export. `text.py` lo làm sạch và chia chương/paragraph, `validate.py` kiểm nội dung, `export_xlsx.py` xuất bảng. `db.py` lưu jobs/tasks. `__main__.py` là CLI.

`done` task thiếu/hỏng artifact được khôi phục khi resume. Restart server chuyển crawler job dở sang interrupted. Job giữ trạng thái lỗi nếu page/QA nghiêm trọng, dù có thể xuất artifact để đối chiếu.

## Translate và Audit

| File | Trách nhiệm |
| --- | --- |
| `core.py` | Validate snapshot/mapping, source digest, chia work unit theo offset, glossary/context |
| `store.py` | SQLite snapshot/run/task/revision, lease, atomic commit, controls, quota, review phân trang |
| `engine.py` | Đóng băng request, worker, response validation, split/retry, xử lý kết quả từng stage |
| `providers.py` | Profile, free-only, HTTP Gemini/OpenRouter/local, usage và lỗi được chuẩn hóa |
| `prompts.py` | Prompt và structured output cho Translate/Audit |
| `api.py` | Router, manager, import theo data root, control/review/export |
| `export.py` | Coverage/draft manifest, giữ raw/current, xuất bốn định dạng |
| `__main__.py` | CLI dùng cùng Store/Engine với API |

Audit target đóng băng revision nền từ parent translation. Code kiểm correction trước commit, lưu revision mới và lịch sử. Retry chọn unit lỗi/stale/unresolved, giữ sibling tốt đã khóa. Context provisional từ unit retry được supersede. Request phía sau đã đóng băng chưa tự đổi theo context mới.

Lease worker 150 giây tránh hai worker cùng ghi. Quota reservation/cooldown được lưu theo provider/scope và giữ qua pause/restart. Mạng mất sau khi provider đã xử lý vẫn có khả năng tạo request lặp khi thử lại. Plan/import/create chạy được khi chưa có API key.

## Dữ liệu runtime

```text
data/
  crawl.db
  raw/                           HTML cache và encoding metadata
  jobs/<id>/plan.json             adapter/config snapshot
  jobs/<id>/pages/                extracted page artifacts
  books/<title>-<id>/
    chapters.jsonl
    segments.jsonl
    blocks.jsonl
    qa.json
    <title>.xlsx
  translation/state.db            snapshot, run, task, revisions, quota, cache
  translation/exports/            file sinh bởi UI
```

Data root do `NOVELCRAWL_DATA` hoặc CLI `--data` chọn. UI chỉ import từ `<data>/books/`. CLI có thể import thư mục nguồn khác. Crawler và translation có DB riêng, nối nhau bằng artifact bất biến. Source hash và offset cần được bảo toàn khi đổi schema. [Schema cũ](archive/SEGMENT-SCHEMA.md) mô tả representation Crawl, code và test hiện hành là nơi kiểm tra chi tiết mới nhất.

## Kiểm chứng và thay đổi

`tests/test_crawl_core.py`, `test_pipeline.py`, `test_crawler_improvements.py` và `test_review_regressions.py` bao phủ crawler. Các `test_translate*`/`test_translation*` bao phủ import, worker, quota, correction, HTTP API và CLI. Fixture tự tạo thư mục tạm và HTTP server local. CI chạy suite trên Linux với Python 3.11/3.14. Dữ liệu replay corpus lịch sử cần cache riêng ngoài repo.

Khi đổi behavior hoặc schema, đọc caller API/CLI/export và regression trước. [HANDOFF](HANDOFF.md) ghi mức kiểm chứng gần nhất cùng phần chưa kiểm.
