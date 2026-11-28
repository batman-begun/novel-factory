# Novel Factory — sản phẩm hiện hành

## Why

Chủ dự án muốn một quy trình chuyển truyện chữ Trung sang tiếng Việt có thể kiểm chứng từng đoạn và tiếp tục sau gián đoạn. Truyện dài dễ mất nội dung ở khâu crawl, lệch tên/xưng hô khi dịch và bị sửa sai khi audit. Sản phẩm giữ nguồn và lịch sử để người dùng kiểm tra các bước đó. Khi đổi AI agent hoặc coding platform, repo phải giải thích được mục tiêu, cách làm, trạng thái và quyền thao tác.

## What

App local có ba module nối nhau, phục vụ người vận hành và đối chiếu bản dịch. Bản hiện hành là pilot chạy được, đang chờ đánh giá model thật.

| Module | Hành trình đã có | Đầu ra |
| --- | --- | --- |
| Crawl | URL → probe → chọn/config adapter → crawl → QA → resume/export | chapters, segments, blocks JSONL, qa.json và XLSX |
| Translate | Import snapshot → chọn phạm vi/profile → plan → start/pause/resume/retry | Raw, revision, context evidence, usage và checkpoint |
| Audit | Tạo từ translation đủ coverage đã hoàn tất → chạy audit → review/lock/export | Correction có base hash/quote, lịch sử sửa, bản current |

Translate và Audit dùng chung package `noveltranslate` và màn `/translate`. Cả hai có stage và run riêng. Các target hiện là tiêu đề và phần thân. Author note được Crawl giữ riêng và chưa được dịch.

## Hợp đồng dữ liệu và chất lượng

- Snapshot nguồn là bất biến. ID, source hash, offset và paragraph cho phép ghép lại chính xác, kể cả đoạn dài bị chia sub-unit.
- Request đã checkpoint giữ profile/settings/glossary/context của lần chạy đó. Retry tường minh giữ raw và revision history, bảo toàn revision tốt đã khóa.
- Correction phải khớp unit, bản nền, before/hash và bằng chứng nguồn trước khi áp dụng. Parent translation được giữ để đối chiếu.
- Crawl `done` nghĩa là đã chạy hết task được phát hiện và qua kiểm tra của crawler. `partial`/completeness phản ánh nguồn chưa biết đủ. `full_book_verified` hiện là false. Nguồn đánh số liền mạch nhưng bị lược nội dung vẫn có thể lọt kiểm tra.
- Completed execution, machine audit, revision lock và human approval có ý nghĩa riêng. Export hiện luôn ghi `human_approved=false`. Export thiếu coverage, còn issue hoặc đang retry mang nhãn draft/partial và cần `allow_partial`.
- Context model đề xuất có evidence và trạng thái provisional/conflicted/confirmed/rejected. Quote có trong nguồn chưa chứng minh diễn giải đúng nghĩa.

## Chi phí và provider

Mục tiêu giai đoạn đầu ưu tiên chi phí API bằng 0. Có adapter Gemini, OpenRouter và local OpenAI-compatible. Profile chọn model, quota và budget. Chưa chốt model thắng benchmark.

`free_only` mặc định bật. OpenRouter yêu cầu model `:free` và giới hạn max_price bằng 0. Gemini cần xác nhận project free/unbilled từ người dùng, app chưa kiểm được billing. Local giới hạn loopback HTTP và cần model server riêng. Quota app là cấu hình của người dùng, chưa phải quota tài khoản được xác minh. Chưa có paid fallback tự động.

## Phạm vi còn thiếu

- Benchmark 30–50 mẫu khó lẫn mẫu đúng với model thật, sau đó mới chọn profile và mở rộng toàn truyện. Chưa đo độ đúng nghĩa, lỗi Audit bỏ sót/sửa hỏng, token, tốc độ và quota thực tế.
- UI sửa text/human approval, import lại Excel, UI phân xử context và consistency pass xuyên truyện chưa có. Context đổi chưa tự invalidate task phía sau. Correction lớn hiện cần review và chưa tự re-audit bằng model.
- Hết quota cần Resume. Chưa có supervisor thức dậy, provider failover hoặc nhiều chunk chạy song song cho một truyện.
- Crawler chưa có browser/OCR/font deobfuscation hoặc đối chiếu nguồn độc lập. Login/VIP/CAPTCHA và SPA không SSR nằm ngoài khả năng hiện hành.
- App bind loopback, chưa có auth/multi-user deployment. Chưa định nghĩa release public service, hosted product hoặc license phát hành mã.

Những mục này mô tả khoảng trống hiện tại. Task được giao và đề xuất tiếp theo nằm trong [HANDOFF](HANDOFF.md). Thiết kế chi tiết trước đây được giữ tại [archive](archive/README.md).
