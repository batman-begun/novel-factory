# Lịch sử và lý do quyết định

## 25–27/11/2026 — Crawl

Luồng đầu tạo corpus Trung theo chapters/segments/blocks và XLSX. Review phát hiện các lỗi mất text xen giữa HTML, trộn mục lục, nhận paywall HTTP 200 thành nội dung, thiếu provenance và resume với cache/artifact hỏng. Lượt sửa thêm lossless extraction, kiểm chapter identity, atomic artifact và completeness. Quyết định giữ `full_book_verified=false` vì structural QA chưa xác minh độc lập toàn bộ nguồn. [Review trước sửa](archive/CRAWLER-REVIEW-2026-11-27.md) và [kết quả sau sửa](../qa/crawler-improvement-2026-11-27/) giữ bằng chứng.

## 27/11/2026 — Translate/Audit pilot và QA

Hai stage được build trong `noveltranslate`, dùng source snapshot riêng và mount router vào app crawler. Giữ ID/hash/offset để đoạn dài có thể chia rồi ghép đúng paragraph. Dùng audit corrections gắn revision nền để bảo toàn raw và truy ra thay đổi. Context model đề xuất giữ provisional cùng source evidence.

Review trước khi gọi model sửa cooldown, lease/resume race, retry unit cạnh sibling đã khóa, draft export, provider validation và newline DOCX. Suite tăng đến 135 test. Dry-run 5 snapshot cũ nhận 4, từ chối 1 thiếu body, reconstruction của nguồn nhận khớp từng paragraph. Không gọi generate thật. [Báo cáo](archive/TRANSLATE-AUDIT-REVIEW-2026-11-27.md).

## 27/11/2026 — Hợp nhất ba module

Hai session trước cùng thao tác một workspace nguồn. Bản tích hợp mang các package hiện hành, configs, tests và QA docs vào workspace sản phẩm mới. Không có hai Git branch để merge. Suite chạy 135/135, smoke `/` và `/translate` trả HTTP 200. Workspace chưa có Git ở thời điểm đó. Nhãn Novel Studio trong bản README đầu là tên tạm của lượt tích hợp.

## 28/11/2026 — Novel Factory và bàn giao qua GitHub

Chủ dự án yêu cầu repo public tên Novel Factory và khả năng tiếp quản từ repo khi đổi agent/platform. Tên slug dùng `novel-factory`. Nghiên cứu GiftU tại main `a9456a0f31916a1070dce15c3339db4a985b3a01` để áp dụng README, PRODUCT, HANDOFF, HISTORY, AGENTS, file dẫn provider, commit/PR handoff và CI. [GiftU](https://github.com/batman-begun/GiftU/tree/a9456a0f31916a1070dce15c3339db4a985b3a01).

Quyền làm việc của mọi agent được ghi trong AGENTS và gắn với task người dùng cấp. Handoff phân biệt task đã giao với benchmark đề xuất. Tài liệu thiết kế/review cũ chuyển vào archive, evidence giữ dưới qa, runtime data và code snapshot trước sửa được loại khỏi bản public. Path riêng của máy được chuyển thành đường dẫn repo/placeholder trong log. CI dùng fixture/stub, không có model credentials. Chưa chọn license hoặc phát hành dịch vụ public.

Baseline `c6a9ca968cdd8ccbf82a5c490114466c8ad7a4c1` đã được push lên repo public và CI pass trên Ubuntu với Python 3.11/3.14. Lượt kiểm local chạy 135/135 test và smoke server bằng data root tạm. [Bằng chứng publication/CI](../qa/verification/github-baseline.json).
