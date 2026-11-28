# Novel Factory

Novel Factory giúp chuyển truyện chữ Trung thành bản dịch Việt có thể đối chiếu và sửa theo từng đoạn. Ba module **Crawl → Translate → Audit** dùng chung app local, giữ liên kết về nguồn, checkpoint và lịch sử revision để truyện dài có thể chạy tiếp khi gián đoạn.

Bản hiện tại đã có code cho cả ba module và bộ kiểm thử bằng fixture/provider giả. Chất lượng dịch và khả năng bắt lỗi ngữ nghĩa của Audit cần benchmark bằng model thật. Trạng thái gần nhất, bằng chứng và việc tiếp theo nằm trong [bàn giao](docs/HANDOFF.md).

## Tiếp quản dự án

Đọc theo thứ tự README → [AGENTS.md](AGENTS.md) → [PRODUCT](docs/PRODUCT.md) → [HANDOFF](docs/HANDOFF.md). [ARCHITECTURE](docs/ARCHITECTURE.md) giải thích code và dữ liệu, [OPERATIONS](docs/OPERATIONS.md) hướng dẫn chạy, [HISTORY](docs/HISTORY.md) giữ lý do của các quyết định cũ. Repo là nơi lưu thông tin để chuyển agent hoặc coding platform mà vẫn tiếp tục được công việc.

## Chạy từ repo root

Baseline đã kiểm trên Python 3.14. CI kiểm Python 3.11 và 3.14.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m novelcrawl.server
```

Mở [Crawl](http://127.0.0.1:8770/) hoặc [Translate và Audit](http://127.0.0.1:8770/translate). Dữ liệu mặc định nằm trong `data/`. UI tự tìm các sách đã crawl ở `data/books/` để import snapshot, dịch, tạo Audit rồi review và xuất file. CLI cũng có cho cả ba bước. Hướng dẫn profile, API key và phục hồi nằm trong [OPERATIONS](docs/OPERATIONS.md).

## Kiểm thử

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Suite hiện có 135 test, dùng fixture và HTTP stub cục bộ. Fresh clone có thể chạy suite mà không cần truyện đã crawl hay API key. Ghi chú corpus/replay cũ được giữ trong [QA](qa/README.md).

## Tìm đúng source

| Đường dẫn | Nội dung |
| --- | --- |
| `novelcrawl/server.py`, `novelcrawl/static/` | App FastAPI chung và UI Crawl |
| `novelcrawl/pipeline.py`, `sources.py`, `fetch.py` | Discover, extract, cache, resume và kiểm tra nguồn |
| `noveltranslate/core.py`, `store.py`, `engine.py` | Snapshot, work unit, SQLite, worker Translate/Audit |
| `noveltranslate/api.py`, `static/` | API và UI Translate/Audit |
| `noveltranslate/providers.py`, `prompts.py`, `export.py` | Provider, prompt và JSONL/XLSX/TXT/DOCX |
| `configs/` | Cấu hình site và ví dụ profile/glossary |
| `tests/`, `.github/workflows/test.yml` | Test chạy từ clone và CI |
| `docs/archive/`, `qa/` | Thiết kế, review và bằng chứng lịch sử |

## Ranh giới bản hiện tại

App dành cho máy local, bind loopback và chưa có authentication cho một dịch vụ public. `done` của Crawl xác nhận các task đã phát hiện qua kiểm tra, còn tính đầy đủ toàn truyện chưa được xác minh độc lập. Revision lock và Audit bằng máy chưa tạo human approval. Chi tiết về phạm vi, free-only và các tính năng còn thiếu nằm trong [PRODUCT](docs/PRODUCT.md).
