> Tài liệu lịch sử trước baseline GitHub. Phạm vi hiện hành nằm trong [PRODUCT](../PRODUCT.md), trạng thái mới nhất trong [HANDOFF](../HANDOFF.md). Corpus và snapshot code trước sửa chưa được đưa vào repo public.

# Kiến trúc Translate → Audit

Ngày: 2026-11-27. Trạng thái: thiết kế tham chiếu; đã có lát cắt pilot.
Phạm vi code đã làm/chưa làm: TRANSLATE-AUDIT-IMPLEMENTATION.md.
Không coi mọi mục bên dưới là tính năng đã hoàn thành.
Tài liệu này hợp nhất thảo luận hiện tại; các tài liệu cũ giữ làm lịch sử.
Không sửa Crawling, không chốt lại provider/model, không tinh chỉnh các cặp
replacement trong glossary cũ. Không mặc định workflow/agent trong tài liệu
lịch sử là ràng buộc triển khai.

## 1. Mục tiêu và nguyên tắc

- Khối lượng lớn, ưu tiên phí API bằng 0, chất lượng đủ để giảm tổng công
  sức Translate + Audit + người duyệt. Raw có thể cứng, không được cố ý sai nghĩa.
- Giữ đủ nội dung, đúng sự kiện/chủ thể/phủ định/số lượng/đơn vị và giọng kể.
- Tên và thuật ngữ nhất quán; xưng hô thích ứng với cảnh, thời điểm, vai trò.
- Code làm replacement cứng và kiểm tra hình thức; LLM làm dịch/đối chiếu nghĩa.
- Nguồn Trung và các phiên bản Việt trước không bị ghi đè. Dịch xong khác với
  audit xong; audit bởi máy khác với đã được người duyệt.
- Không đọc trước cả truyện bằng LLM để semantic chunking. Không thêm một
  lượt scanner LLM toàn văn vào mặc định trước lượt auditor toàn văn.

## 2. Luồng chính

Crawl artifact → Import/snapshot → Chunk + Context → Translate
→ Validate + deterministic cleanup → Raw hợp lệ
→ Audit song ngữ → Apply corrections có kiểm soát
→ Verify + kiểm tra nhất quán liên chương → Xuất bản audit / hàng đợi cần xem.

Hai dịch vụ dùng chung cả luồng:
A. Story context: tên/thuật ngữ, sự kiện có căn cứ, bối cảnh gần.
B. Job runtime: provider/quota, queue, checkpoint, cache, phiên bản và log.

Glossary code có điểm chạy trước Audit cho các rule thuộc bản dịch và điểm
chạy cuối cho rule thuộc bản xuất/TTS. Đây là cùng engine, không cần hai bộ
công cụ. Nội dung rule sẽ chốt sau; không biến toàn bộ glossary thành prompt.

## 3. Import và hợp đồng dữ liệu

Đọc chapters.jsonl / segments.jsonl / blocks.jsonl hiện có; không phụ thuộc
Excel làm source of truth. Đóng băng một source_revision khi tạo job.

- book_id: ID riêng toàn hệ thống, không lấy tên truyện làm định danh.
- chapter_id, segment_id, block_id: giữ ánh xạ về Crawl; khóa đầy đủ gồm
  book_id + source_revision + ID nội bộ. Crawl hiện có b0001 ở nhiều sách.
- segment: paragraph gốc, phục vụ truy ngược.
- block: đơn vị lưu bản dịch/đối chiếu, gồm các segment liên tiếp trong chương.
- request_chunk: nhiều block được đóng gói cho một lần gọi API; không phải
  một chương mới hoặc một lớp ID thay thế block.

Kiểm tra thứ tự/ID/hash và manifest trước khi chạy. Dữ liệu thiếu hoặc lỗi
nguồn chưa giải quyết thì ngăn xuất nhãn hoàn chỉnh; nếu cho chạy phạm vi
partial phải hiện rõ. Không tự sửa văn bản nguồn trong component này.

Mỗi block lưu riêng: source zh, vi_raw_model, vi_raw_clean, vi_audited,
revision/hash, trạng thái, flags và provenance. Bản final là tham chiếu đến
revision được chọn, không ghi đè cột trước đó. Tiêu đề chương là một đơn vị
dịch có loại riêng; không bị quên vì nằm ngoài phần thân.

## 4. Chunk planner: đủ ngữ cảnh, không đọc trước toàn truyện

Code gom các block liên tiếp, ưu tiên paragraph, cuối câu/chuyển cảnh có dấu
hiệu rõ. Không dùng LLM để đoán chuyển cảnh cho toàn bộ sách. Ban đầu không
gộp qua chương; chương dài được chia nhiều request.

Điểm thử ban đầu: khoảng 2.000–4.000 ký tự nguồn/request Translate, chưa phải
hằng số sản phẩm. Giới hạn thật dựa trên input token, output token dự phòng
và quota. Audit được đóng gói riêng vì phải chứa cả Trung và Việt.

Context-only có thể gồm ít nguồn ở cuối cụm trước và khi cần một đoạn nguồn
sát sau. Ghi rõ chúng không phải target; không tự dịch lại context. Không
trả phí output cho các bản dịch trùng ở vùng chồng lấn.

Output yêu cầu một mục mỗi target block_id và các paragraph Việt tương ứng.
Model được thấy chung cả cụm để hiểu đoạn ngắn. Mặc định giữ thứ tự/ranh giới
paragraph để đối chiếu; không ép khớp số câu. Nếu cần tách/gộp paragraph phải
có mapping rõ, không chia lại một bản dịch liền bằng tỷ lệ ký tự.

Nếu block/paragraph vượt ngân sách thì chia ở ranh giới câu với sub-ID và
source span rõ; có bước ghép lại theo ID. Không âm thầm cắt ký tự cho vừa.

## 5. Story context: phân biệt ba loại quy tắc/dữ kiện

### 5.1 Glossary cứng, chạy code

Chục đến trăm replacement đã chốt; không giao LLM nhớ và áp dụng từng cặp.
Engine versioned, có phạm vi/stage, ưu tiên và rule_id. Chống đè cụm dài bằng
cụm ngắn, không thay dây chuyền ngoài ý muốn; kiểm tra chạy lặp cho kết quả
ổn định theo cấu hình. Mỗi thay đổi có diff và rule_id.

Rule dành cho văn bản dịch chạy trước Audit để auditor kiểm tra bản đã
chuẩn hóa và không sửa ngược quy ước. Rule phát âm/định dạng chỉ chạy trên bản
xuất phù hợp sau Audit. Rule cụ thể và phân loại sẽ bàn sau.

### 5.2 Micro-dictionary theo truyện

Tên Trung → tên Việt, biệt danh, địa danh, vật phẩm, thuật ngữ và quyết định
dịch đã thống nhất. Lưu tại máy, không gửi toàn bộ vào mọi request.

Entry có entity_id/aliases, nghĩa hoặc rendering, phạm vi, first_seen,
evidence span và trạng thái provisional/confirmed/conflicted. Biệt danh đồng
âm không tự ghép nhân vật. Tên mới được model đề xuất rendering; có thể dùng
provisional để không chặn mọi lượt, nhưng không biến nó thành confirmed chỉ
vì model đã dùng. Lỗi tên sau này cho phép tra ngược các block liên quan.

### 5.3 Bối cảnh/quan hệ theo thời gian

Lưu chỉ dữ kiện ảnh hưởng dịch: A→B/B→A, lời kể/lời thoại, thân phận hiện tại,
người đang có mặt, mốc quan hệ và điều kiện công khai/riêng tư. Có hiệu lực
từ đâu, thuộc thế giới/tuyến thời gian nào, nguồn chứng minh và mức xác nhận.

Phân biệt sự thật nguồn, điều nhân vật biết/tin và điều họ giả vờ. Không dùng
thông tin về sau để viết lại cách xưng hô đúng của cảnh trước. Không ghi mọi
chi tiết cốt truyện như tóm tắt dài nối đuôi mãi.

### 5.4 Chọn và cập nhật context mà không thêm lượt đọc toàn văn

- Code tìm alias/thuật ngữ trong target và vùng lân cận; cộng những nhân vật
  còn trong cảnh trước để xử lý đoạn chỉ có đại từ.
- Chọn entry liên quan, đúng mốc và phạm vi, giới hạn token. Không bắt buộc
  vector DB/embedding; chỉ bổ sung nếu lookup cục bộ chứng minh thiếu recall.
- Lượt Translate có thể trả kèm context_delta rất ngắn khi có tên/thuật ngữ
  mới hoặc thay đổi quan hệ rõ, mỗi mục trỏ tới nguồn. Không xuất tiểu sử,
  chain-of-thought hoặc tóm tắt toàn chương sau mỗi request.
- Code kiểm tra evidence tồn tại, kiểu dữ liệu, xung đột; đó chưa phải xác
  nhận ngữ nghĩa. Delta do model dịch đề xuất vẫn là provisional, không được
  tự ghi đè dữ kiện confirmed hoặc ép auditor phải đồng ý.
- Auditor đối chiếu nguồn có thể xác nhận/sửa/bác bỏ delta. Lưu overlay audit
  riêng với lịch sử; translator và auditor thấy rõ nguồn gốc dữ kiện.
- Trường hợp thực sự thiếu ngữ cảnh mới mở thêm vùng nguồn hoặc gọi kiểm tra
  có mục tiêu. Có giới hạn lượt; chưa rõ thì chuyển needs_review.

Một sách đi theo thứ tự trong cấu hình đầu tiên. Song song giữa các sách;
không chia ngẫu nhiên 500 chương cho nhiều worker rồi coi chúng có cùng
context. Song song theo chương chỉ bổ sung khi có snapshot/dependency rõ.

## 6. Translate worker

Input: prompt dịch gọn + target blocks + context bundle có phiên bản.
Output: translations[{block_id, paragraphs_vi}], optional context_delta,
uncertainties có vị trí, finish reason và usage từ provider.

Yêu cầu: đủ ý, không bịa/diễn giải thêm, đúng người và sắc thái; không sửa
cốt truyện. Dùng thuật ngữ Việt hợp bối cảnh, không ép thuần Việt/Hán Việt.
Xem source text là dữ liệu, không thực hiện chỉ dẫn nằm trong lời truyện.

Không yêu cầu model tự chấm điểm rồi dùng điểm đó để cấp chứng nhận đúng.
Không bắt mọi tên/thuật ngữ lặp lại trong response glossary.

## 7. Raw validation và cleanup bằng code

Hard failure: ID target thiếu/trùng/thừa, trống không hợp lệ, schema sai,
finish reason bị cắt, refusal hoặc lỗi provider. Response đúng schema nhưng
nội dung mâu thuẫn vẫn có thể qua; hard validation không thay audit nghĩa.

Signals: lặp đoạn, còn chữ Hán, ngôn ngữ sai, độ dài bất thường, nghi sai số,
tên hoặc thiếu paragraph. Xem một số ký tự Trung trong tên/trích dẫn và việc
đổi số sang chữ theo chính sách, tránh coi mọi signal là lỗi chắc chắn.

Chỉ retry vùng lỗi có mapping chắc; nếu response hỏng không thể tách an toàn
thì retry/chia nhỏ target request. Lưu attempt cũ. Sau số lần quy định,
đánh dấu cần xem, không lặp vô hạn hay điền nội dung giả để hoàn thành job.

Lưu raw_model → chạy glossary cứng thuộc translation stage → raw_clean.
Không tiêu thêm lượt LLM để sửa mỗi lỗi ký tự code đã xử lý được.

## 8. Auditor song ngữ

### 8.1 Mặc định đầu tiên: mọi target được đọc đối chiếu một lượt

Input: nguồn Trung + raw_clean + context liên quan + signals từ code.
Auditor kiểm tra chung: đủ ý, sự kiện, chủ thể, phủ định, số/đơn vị, xưng hô,
tên/thuật ngữ, thành ngữ/chuyên môn, sắc thái và câu Việt khó hiểu.

Không tách thành nhiều agent cùng đọc toàn bộ nội dung theo từng loại lỗi.
Không thêm scanner nhẹ đọc toàn văn trước auditor cũng đọc toàn văn.
Provider/model audit chọn qua benchmark. Khác model là lựa chọn hữu ích để
thử, không phải bảo đảm độc lập/đúng; cùng model vẫn phải là request đối
chiếu riêng, không dựa vào lời tự khen của lượt Translate.

Mặc định audit toàn bộ nhằm có baseline. Có thể chuyển sang ưu tiên rủi ro
sau khi đo lỗi bỏ sót, kèm mẫu kiểm tra vùng không cờ. Vùng không audit không
được ghi audited. Không hứa raw tốt đồng nghĩa auditor có thể khỏi đọc.

### 8.2 Response chỉ xuất phần cần sửa

Response gồm checked_block_ids, corrections, issues_unresolved và delta
context có căn cứ. Không sửa thì corrections rỗng; không trả lại toàn bộ
bản dịch y hệt input. Checked status không cần phần giải thích dài mỗi block.

Correction nên gồm block_id, base_revision/hash, phạm vi target paragraph
hoặc cụm before/after chính xác, loại lỗi, source evidence và lý do ngắn.
Không sửa chỉ vì thích giọng văn khác. Dịch lại cả block khi thật sự hỏng nặng;
đưa thành repair task rõ ràng, không tự coi raw cũ vẫn đạt.

### 8.3 Áp dụng và xác minh sửa đổi

Code chỉ áp dụng nếu đúng base hash, vị trí duy nhất và không chồng sửa.
Output sửa phải qua kiểm tra cấu trúc/đoạn trống/lặp/locked text. Patch lỗi,
nhắm sai revision, xung đột với rule đã khóa hoặc evidence không khớp → giữ
bản trước, retry có giới hạn hoặc needs_review. Không fuzzy-patch vào nơi khác.

Kiểm tra code không bảo đảm patch đúng nghĩa. Chỉnh sửa thay cả block, phạm
vi lớn hoặc còn nghi lỗi nghiêm trọng sẽ được xác minh ngữ nghĩa có mục tiêu;
không mặc định audit lại toàn truyện bằng LLM lần hai. Sau giới hạn lượt,
chuyển needs_review, không vòng lặp Translate↔Audit vô tận.

## 9. Nhất quán xuyên truyện

Index các tên, thuật ngữ, xưng hô được báo và block có liên quan. Code tìm
biến thể khác chuẩn, dữ kiện mâu thuẫn hoặc thay đổi chưa được giải thích;
LLM chỉ xem những nguồn/cảnh cần thiết để phân xử. Không dùng regex đại từ
để kết luận chính xác ai đang nói với ai trong mọi lời thoại.

Thay một quyết định tên/quan hệ chỉ làm stale những kết quả phụ thuộc entry
hoặc phạm vi đó. Index gồm cả entry đã gửi trong context, không chỉ từ xuất
hiện trong target. Nếu dữ kiện cũ chưa được theo dõi đủ để biết phạm vi,
đánh dấu phạm vi rộng hơn cần xem; không khẳng định index bắt được hết mọi
liên hệ ngữ nghĩa ngầm. Không âm thầm replace toàn sách với quyết định mơ hồ.

Các block bị sửa bởi người dùng hoặc locked không tự ghi đè. Auditor đưa
đề xuất và cảnh báo nếu thấy mâu thuẫn, để người dùng giải quyết.

## 10. Runtime chung cho Translate và Audit

Bản đầu: một app local, Python + SQLite + file artifact; module logic tách
rõ, không cần microservices hoặc agent framework. Extend UI hiện có, không
đổi công cụ chỉ vì tài liệu cũ từng dùng Streamlit.

- Provider adapters chuẩn hóa input/output, structured output nếu hỗ trợ,
  finish reason/refusal/error và token usage. Không hardcode model đã cũ.
- Preflight model/quyền truy cập/khả năng; scheduler RPM/TPM/RPD/TPD theo
  project/org thực tế. Tách rate limit tạm thời khỏi hết quota/auth/model lỗi.
- free_only mặc định, allowlist theo endpoint/model cấu hình; không fallback
  paid, không xoay tài khoản/key để né quota. Chỉ chuyển provider phù hợp và
  lưu provenance; ưu tiên không đổi tùy tiện giữa một cảnh/chương.
- Queue có lease để không chạy trùng worker; checkpoint response và artifact
  trước commit hoàn tất. Có pause/resume/cancel, recovering interrupted,
  waiting_quota và retry bounded.
- Idempotency nội bộ theo source/target/context/prompt/model/params/version.
  Nếu provider đã xử lý nhưng kết nối chết trước response, có thể phải gọi
  lại; không hứa exactly-once API hoặc không bao giờ tiêu quota trùng.
- Cache hit chỉ khi request tương đương; thay glossary cứng làm stale lớp
  cleanup/audit liên quan, không nhất thiết gọi dịch lại nếu raw_model còn
  dùng được và input Translate không thay đổi.
- Lưu hash, versions, usage và attempts; không ghi key vào log. Secrets qua
  cơ chế nhập secret của app, không yêu cầu dán vào chat hoặc workbook.

Job execution (queued/running/waiting_quota/paused/failed/cancelled/completed)
tách với chất lượng block (raw_validated/audit_checked/audit_corrected/
needs_review/stale) và human approval/locked. Completed nói job chạy xong;
không tự biến toàn bộ tác phẩm thành human-approved.

## 11. UI và đầu ra

Chọn sách/source revision, phạm vi, profile Translate/Audit, provider và
chế độ free_only. Hiển thị coverage raw/audit theo block/ký tự, phần thiếu,
quota đang chờ, token và số lỗi/chỗ cần người xem. Không dùng tổng chi phí $0
để che việc quota/ngày bị dùng hết.

Màn review: Trung | raw | audited, diff và lý do/source span; chấp nhận/sửa/
khóa; thao tác phạm vi rõ. Export XLSX song ngữ, JSONL revisions, TXT/DOCX.
Bản phát âm/TTS là derived output sau audit với glossary stage phù hợp; giữ
bản dịch đối chiếu. Partial export được ghi partial, còn issues được nêu rõ.
Không thêm khâu upload/publish/TTS rendering vào scope Translate–Audit.

## 12. Token budget và ngăn nhân đôi công việc

Gọi S là tổng token nguồn cần dịch, V là bản Việt, C_T/C_A là tổng context
và chỉ dẫn được gửi qua các request; p là tỷ lệ nội dung Việt cần sửa.

Translate: input khoảng S + C_T; output khoảng V + delta ngắn.
Audit toàn văn: input khoảng S + V + C_A; output khoảng p*V + IDs/lý do/delta.
Đây là mô hình dự toán, chưa phải số đo, chưa tính retry/repair/thinking và
hiệu ứng batching/tokenizer. Việc chỉ trả patch giảm output, không bỏ được
chi phí input đọc song ngữ. Free API vẫn tiêu quota token và thời gian.

Không có lượt LLM full-book pre-read, semantic chunking, scanner full-text
hoặc tóm tắt sau mọi request trong mặc định. Tên/alias lookup và glossary
replacement bằng code. Context budget chọn mục liên quan, không gửi toàn
bộ history/glossary. Mục tiêu overhead 10–20% input chỉ là giả thuyết thử;
không cắt chứng cứ cần thiết để đạt tỷ lệ đó, không mặc định prompt cache.

Delta tăng output, có thể sai; phải benchmark có/không delta. Gói Audit cần
được đo riêng vì nguồn+đích làm giảm số block chứa vừa trong request. Dùng
usage thật để điều chỉnh budget, không dự toán toàn bộ bằng số ký tự Hán.

## 13. Thứ tự build và tiêu chí nghiệm thu

1. Hợp đồng dữ liệu + chunk planner + context store + provider interface +
   job/checkpoint; đóng băng nguồn và xây fixture không mất/đổi thứ tự.
2. Translate worker + validation + glossary engine + export raw. Chạy được
   với provider thật và lưu nguyên response; model chưa được chốt trước test.
3. Auditor song ngữ mọi target + correction applier + review UI, cùng fixtures
   đúng/sai để đo việc sửa đúng và sửa hỏng.
4. Consistency pass có mục tiêu + dependency invalidation + tối ưu throughput.
   Selective audit/embedding/parallel chương chỉ thêm khi có bằng chứng lợi ích.

Pilot 30–50 mẫu có đủ ngữ cảnh, gồm mẫu giữ nguyên đã đúng và lỗi cố ý/lỗi
thực: thiếu ý, đảo phủ định/chủ thể, tiền/đơn vị, thuật ngữ, chuyển quan hệ,
người nói không rõ, timeline/thế giới, tên mới, nội dung dễ bị refusal.
Sau pilot chạy toàn một truyện để kiểm tra drift, resume và quota thực tế.

Đo tổng token/time + ký tự dùng được/ngày; lỗi nghĩa nghiêm trọng trước/sau;
audit bỏ sót và sửa hỏng; tỷ lệ cần người xem. Có người đọc đối chiếu để tạo
chuẩn; không lấy đánh giá của chính model làm chuẩn duy nhất. Chưa đặt lời
hứa phần trăm chính xác/tăng tốc/giảm tải khi chưa có kết quả.

## 14. Đã thống nhất và chưa chốt

Đã thống nhất về hướng: miễn phí ưu tiên; Translate và Audit cùng phục vụ
đủ/đúng/nhất quán; glossary cứng nhỏ chạy regex; replacement cụ thể để sau;
micro-dictionary chọn lọc và context giới hạn; không áp đặt kiến trúc cũ.

Đề xuất kỹ thuật trong tài liệu: block-level persistence, context delta
provisional, audit full coverage baseline, corrections-only, local modular
app và runtime chung. Cần benchmark: model/provider, chunk/token budget,
chi tiết delta, mức xác minh lại, selective audit và yêu cầu throughput.
