> Tài liệu lịch sử trước baseline GitHub. Phạm vi hiện hành nằm trong [PRODUCT](../PRODUCT.md), trạng thái mới nhất trong [HANDOFF](../HANDOFF.md). Corpus và snapshot code trước sửa chưa được đưa vào repo public.

# Translate–Audit: bản code đầu tiên

Ngày: 2026-11-27. Trạng thái: PILOT / CHƯA BENCHMARK MODEL THẬT.
Kiến trúc tham chiếu: TRANSLATE-AUDIT-ARCHITECTURE.md.

Review không dùng LLM đã hoàn tất: **135/135 test pass**, gồm 70 test
Translate/Audit. Các bản sửa, kết quả dry-run corpus và giới hạn còn lại:
[TRANSLATE-AUDIT-REVIEW-2026-11-27.md](TRANSLATE-AUDIT-REVIEW-2026-11-27.md).

## Kết luận review trước build

Đủ cơ sở viết một lát cắt chạy được. Ba quyết định được cụ thể hóa:

1. Input/context/request đóng băng theo từng task; kết quả gắn source hash,
   revision và ID, không dựa vào vị trí dòng Excel làm định danh.
2. Dữ kiện LLM đề xuất chỉ provisional, quote phải tìm thấy trong target
   nguồn. Kiểm tra quote không đồng nghĩa xác nhận ý nghĩa của dữ kiện.
3. Tách hoàn tất thực thi, hợp lệ cấu trúc, đã audit và người duyệt. Không
   dùng schema/độ dài hoặc câu tự đánh giá của model để chứng nhận đúng nghĩa.

Model/provider, token budget và hiệu quả semantic context cần benchmark;
không chặn việc xây hợp đồng dữ liệu và luồng phục hồi trước.

## Đã implement

Package noveltranslate độc lập; chỉ thêm router và link vào app Crawl cũ.
Không sửa logic crawl/fetch/extract.

- Import chapters/segments/blocks JSONL, verify mapping, source revision và
  ID sách riêng. Snapshot nằm trong SQLite, không sửa artifact Crawl.
- Title được dịch riêng. Paragraph quá dài có sub-ID và source offsets;
  ghép kiểm chứng không mất ký tự. Không ép số câu Trung và Việt bằng nhau.
- Chunk theo chương/paragraph; source-only neighbors; chọn micro-dictionary
  bằng alias và mốc nguồn, ngân sách context. Không đọc trước truyện bằng LLM.
- Context delta có evidence, provisional/conflicted; API cho người dùng
  confirm/reject. Request đã checkpoint giữ nguyên context khi resume.
- Lõi glossary literal/regex có stage, longest match, chống cascade và kiểm
  tra idempotence trên text thực tế. Không nhập glossary legacy; mặc định [].
- Translate worker và Auditor song ngữ; audit trả corrections, không bắt
  xuất lại toàn bộ nội dung đã đúng. Before/base hash/source quote được kiểm
  tra trước khi ghi revision mới. Revision cũ giữ trong lịch sử.
- Code bắt ID/paragraph/schema/finish reason lỗi; CJK, lặp paragraph và độ
  dài là tín hiệu. Output/input quá lớn tự chia task khi còn nhiều target;
  một target vẫn không vừa thì needs_review, không cắt mất nội dung.
- Lease SQLite, kết quả+delta commit atomic, pause/resume/cancel, retry riêng
  unit lỗi và cache response hợp lệ. Retry tường minh bỏ cache cũ của task.
  Revision đã khóa không bị retry ghi đè.
- Context provisional/conflicted từ unit retry được đánh dấu superseded và
  giữ lịch sử; quyết định confirmed giữ nguyên. Chưa tự invalidate task phía sau.
- Quota do người dùng cấu hình được lưu theo scope chung project/org và múi
  giờ reset. Reservation input dùng heuristic UTF-8 bytes + max output;
  reconcile khi provider trả usage. Lỗi không có usage giữ reservation bảo
  thủ. Không coi 0 trong config là provider không có giới hạn.
- Provider 429/Retry-After dài dừng ở waiting_quota, resume sau cooldown.
  Cooldown lưu theo provider/quota scope, dùng chung giữa các job và giữ qua pause.
  Auth/model lỗi dừng; lỗi tạm có backoff hữu hạn. Đợi quota hiện cần bấm
  resume/CLI, chưa có supervisor tự thức dậy và chạy tiếp.
- Adapter HTTP Gemini, OpenRouter :free và local OpenAI-compatible. Model ID
  là cấu hình, không chốt model thắng. Không có Groq adapter trong pilot này.
- UI /translate: import, chọn nguồn/phạm vi/profile, xem Plan trước khi gọi
  AI, chạy/pause/resume/cancel/retry, tạo Audit từ bản dịch hoàn tất, xem
  Trung/raw/current và corrections, khóa revision; hiển thị usage provider
  đã báo, cache hits và task cần xem.
- Export JSONL/XLSX/TXT/DOCX có coverage, partial/draft và human_approved=false.
  Job đang dở/retry vẫn là draft dù revision cũ đã đủ coverage.
  Bản phát âm export-stage là biến thể, không ghi đè bản dịch đối chiếu.

## Chạy UI

```bash
NOVELCRAWL_DATA=data2 .venv/bin/python -m novelcrawl.server
# mở http://127.0.0.1:8770/translate
```

Chọn artifact → Import snapshot → chọn snapshot → nhập profile/model →
Tạo job (chưa gọi model) → Plan → Start. Sau khi raw đủ coverage mới tạo Audit.
Có thể chọn một chương để pilot; export sẽ mang cờ partial vì chưa phải cả
truyện. UI cho tải bản draft và manifest, không đổi nhãn thành đã duyệt.

API keys chỉ đọc từ biến môi trường của server/CLI; không nhận key trong
request JSON, không lưu key trong SQLite. Muốn đặt key qua trợ lý phải dùng
cơ chế nhập secret, không dán key vào chat. Server cần được khởi động trong
môi trường đã có key. Model local cần được cài/chạy riêng; app không tự tải.

Các file configs/translation/*.example.json là ví dụ cần chỉnh model/quota;
không phải cấu hình model hoạt động sẵn. rpm=5 là mức pacing khởi đầu của
app, không phải khẳng định quota tài khoản. tpm/rpd/tpd=0 nghĩa không đặt cap
đó tại app; provider vẫn có thể từ chối.

### Lưu ý free_only

OpenRouter chỉ chấp nhận model suffix :free và gửi max_price input/output
bằng 0. Local giới hạn loopback HTTP. Gemini không có kiểm tra billing đáng
tin được triển khai trong app: phải dùng project free không bật billing,
kiểm tra model free tier rồi tường minh xác nhận. Nếu chưa xác nhận, config
Gemini free_only bị từ chối. Checkbox là xác nhận của người dùng, KHÔNG phải
xác minh billing từ Google. App không bảo đảm phí 0 nếu xác nhận sai hoặc
provider/project thay đổi chính sách. Không có fallback paid tự động.

## CLI

Tất cả câu lệnh dùng cùng --data đứng trước subcommand:

```bash
.venv/bin/python -m noveltranslate --data data2 import '<book-directory>'
.venv/bin/python -m noveltranslate --data data2 books
.venv/bin/python -m noveltranslate --data data2 create <snapshot_id> \
  --profile configs/translation/local.example.json --start 1 --end 1
.venv/bin/python -m noveltranslate --data data2 plan <run_id>
.venv/bin/python -m noveltranslate --data data2 preflight \
  --profile configs/translation/local.example.json
.venv/bin/python -m noveltranslate --data data2 run <run_id>
.venv/bin/python -m noveltranslate --data data2 resume <run_id>
.venv/bin/python -m noveltranslate --data data2 retry_failed <run_id>
.venv/bin/python -m noveltranslate --data data2 audit <translation_run_id> \
  --profile configs/translation/local.example.json
.venv/bin/python -m noveltranslate --data data2 export <audit_run_id> output.xlsx --allow-partial
```

Import/create/plan không gọi model. Preflight gọi metadata endpoint, chưa
sinh bản dịch và chưa chứng minh model dịch tốt hay hỗ trợ schema ở mọi
provider. Adapter không tự hạ định dạng khi model không hỗ trợ; lỗi báo rõ.

DB: <data>/translation/state.db. Lease worker 150 giây; nếu process crash,
job được nhận diện interrupted khi lease hết và app kiểm tra trạng thái.
Trong lúc lease còn hiệu lực, chưa chiếm lại để tránh chạy trùng. Pause có
thể chờ request đang chạy checkpoint xong; cancel không commit response về
sau. API/CLI generation không có exactly-once guarantee nếu mạng mất sau
khi provider đã xử lý nhưng trước khi app nhận response.

## Mức kiểm chứng

Test không dùng mạng/provider thật: fixtures song ngữ, provider giả lập và
HTTP server local để test chính router được ship. Có test mất/đổi thứ tự ID,
long paragraph reconstruction, cache/retry, pause/crash/lease, quota, lỗi
key/model, correction stale/locked và export.

Corpus Crawl thật đã được import/dry-plan và reconstruction: 13.158 paragraph,
2.260 work units gồm tiêu đề và phần thân. Không tạo bản dịch giả cho corpus
này. Chưa gọi generate lên provider thật vì chưa có key cấu hình. Chưa đo
độ đúng nghĩa, tốc độ hoặc quota tài khoản thật; không gọi đây là production.
UI đã test HTTP và parse JavaScript, chưa chạy kiểm thử tương tác browser.

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Chưa implement trong pilot

- Chạy benchmark 30–50 mẫu và toàn truyện với model thật; chọn model/profile.
- Tokenizer/countTokens chính xác theo model, tối ưu thinking/caching của
  provider; ước lượng hiện bảo thủ, không thay usage thật.
- Agent tìm thêm context, tự xác nhận ngữ nghĩa context delta, consistency
  pass xuyên truyện và dependency invalidation tự động. Context hiện dùng
  lookup alias + vùng nguồn gần; chưa giải quyết mọi trường hợp chỉ có đại từ.
- Re-audit có mục tiêu cho correction lớn: hiện được đưa needs_review, chưa
  thêm lượt model tự kiểm chứng. Không có semantic quality certificate.
- Sửa văn bản trực tiếp trong UI, import lại Excel, human approval và chỉnh
  context qua UI. API confirm/reject và khóa revision đã có; UI review hiện
  xem/khóa/xuất. Không tự ghi human_approved chỉ vì người dùng đã mở review.
- Tự chuyển provider hoặc tự resume quota. Chọn profile khác bằng job mới;
  retry hiện dùng profile đã đóng băng để giữ provenance.
- Chưa hỗ trợ model không trả structured JSON, chuyển sang scan chọn lọc,
  vector retrieval hoặc chia chương trong một truyện chạy song song.

Các mục này là giới hạn công khai của lát cắt đầu tiên, không phải đã hoàn
thành toàn bộ kiến trúc đề xuất. Replacement glossary cụ thể vẫn để sau.

## Nguồn kỹ thuật dùng để viết adapter

- https://generativelanguage.googleapis.com/$discovery/rest?version=v1beta
  (schema REST GenerationConfig đã kiểm tra responseJsonSchema)
- https://ai.google.dev/gemini-api/docs/structured-output
- https://openrouter.ai/docs/guides/routing/provider-selection

Chưa dùng live generation để xác nhận payload với model/account cụ thể.
