# Bàn giao hiện tại

Ngày 28/11/2026. Repo dự kiến `batman-begun/novel-factory`, default branch `main`. Lần bàn giao này chuẩn bị baseline public từ code đã hợp nhất. Dùng `git log -1` để xác định commit chứa bản handoff đang đọc, rồi kiểm CI của chính commit đó.

## Why và phạm vi đã giao

Chủ dự án đã giao tạo repo public tên Novel Factory, tham khảo GiftU và giữ đủ why/what/how, tiến độ, việc tiếp theo và quyền agent trong repo. Trước đó đã giao hợp nhất Crawl, Translate và Audit. Task hiện tại không bao gồm generate bằng model thật hoặc deploy app thành dịch vụ public.

## Trạng thái sản phẩm

| Phần | Đã có | Mức kiểm chứng |
| --- | --- | --- |
| Crawl | Config/generic/adapter, lossless extraction, provenance, completeness, cache/checkpoint/resume, JSONL/XLSX | 65 test fixture và regression, UAT/corpus replay lịch sử |
| Translate | Import bất biến, plan, provider, glossary/context, quota/lease, controls, raw/revision | Nằm trong 70 test Translate/Audit, gồm HTTP API/CLI stub |
| Audit | Run từ bản dịch hoàn tất, correction validation, retry chọn unit, review/lock/export | Cùng 70 test, chưa benchmark ngữ nghĩa bằng model thật |
| Tích hợp | Một server, `/` và `/translate`, hai DB dùng chung data root | Lượt 27/11 chạy 135/135 và smoke HTTP 200 |
| Repo | README, AGENTS, PRODUCT, ARCHITECTURE, OPERATIONS, HISTORY, provider entry files, PR template và CI | Đang hoàn tất kiểm baseline public trong task hiện tại |

Code chính vẫn ở `novelcrawl/` và `noveltranslate/`. Audit là stage độc lập trong package/UI Translate. Tên package và URL giữ từ code trước, tên repo là Novel Factory.

## Verification của lần bàn giao

- Python 3.14.5, macOS, `.venv/bin/python -m unittest discover -s tests -v` chạy **135/135 pass** trong 14,352 giây. [Log đầy đủ](../qa/verification/baseline-tests.txt).
- `.venv/bin/python -m compileall -q novelcrawl noveltranslate tests` pass. Script trong cả hai HTML UI qua `node --check`.
- Smoke bằng entry point `python -m novelcrawl.server`, data root tạm mới, kiểm `/`, `/translate`, `/api/jobs`, `/api/translation/books`, `/api/translation/runs` đều HTTP 200. API trả danh sách rỗng đúng data root mới. Process smoke đã dừng. [Report](../qa/verification/http-smoke.json).
- Kiểm liên kết Markdown và JSON của bản public, không có link thiếu. Rà các file đưa vào Git theo mẫu credential/path riêng không phát hiện giá trị cần loại thêm. Database/runtime/corpus/cache và snapshot trước sửa đã được Git ignore.
- GitHub CI kiểm Python 3.11/3.14 sau push. Các test dùng fixture/stub, không gọi generate thật. Publication và CI còn chờ xác minh trong task hiện tại.

Giới hạn còn mở gồm benchmark model, browser interaction cho Translate/Audit, nguồn đầy đủ toàn truyện, dependency invalidation của context, quota auto-resume và human approval. Đọc [PRODUCT](PRODUCT.md) trước khi coi các phần đó là tính năng đã có.

## Quyết định của lượt chuẩn bị repo

- Slug GitHub dùng `novel-factory`, tên sản phẩm Novel Factory theo yêu cầu.
- Áp dụng cấu trúc tài liệu GiftU. Quyền task được mô tả chung cho mọi agent. AGENTS là nơi lưu quy tắc dùng chung, provider files dẫn về đó.
- Giữ tài liệu cũ ở archive cùng QA lịch sử có nhãn. Runtime data, corpus/output riêng và code snapshot trước sửa nằm ngoài Git. Paths máy riêng trong evidence được đổi thành path tương đối/placeholder.
- Thêm CI Python 3.11/3.14 bằng suite đã có. Chưa chọn license cho mã nguồn hoặc release/deploy strategy.

## Việc tiếp theo

**Task đã giao hiện tại** là hoàn tất baseline public và xác minh repo/CI. Sau khi task này xong, chưa có task triển khai mới được giao.

**Đề xuất từ pilot trước** là benchmark 30–50 mẫu khó lẫn mẫu đúng bằng model thật trước khi chọn model/chunk/context và chạy toàn truyện. Nếu được giao bước này, bắt đầu ở `noveltranslate/providers.py`, `engine.py`, `configs/translation/` và [thiết kế cũ](archive/TRANSLATE-AUDIT-ARCHITECTURE.md). Cần chốt provider/model, phạm vi mẫu, nguồn có thể dùng và budget/quota. Cấp key qua environment/secret mechanism, không qua repo. Ghi lỗi raw, lỗi Audit bỏ sót/sửa hỏng, token và thời gian cùng phương pháp đối chiếu.

Browser UAT cho Translate/Audit là một đề xuất kiểm chứng khác. Các tính năng mở rộng trong archive chưa được giao cho lượt tiếp theo. Khi có chỉ dẫn mới, cập nhật mục này theo đúng phạm vi đã cấp.

## Điểm bắt đầu cho agent đến sau

Đọc [AGENTS](../AGENTS.md), [PRODUCT](PRODUCT.md), [ARCHITECTURE](ARCHITECTURE.md) và [OPERATIONS](OPERATIONS.md). Kiểm nhánh/HEAD/status và PR hiện có. Chạy suite từ clone để xác nhận môi trường, rồi thực hiện task người dùng đang giao. Dữ liệu cá nhân trước đây có thể nằm trên máy cũ, còn source và fixture cần để kiểm baseline nằm trong repo.
