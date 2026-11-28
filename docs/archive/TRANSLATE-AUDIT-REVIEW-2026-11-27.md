> Tài liệu lịch sử trước baseline GitHub. Phạm vi hiện hành nằm trong [PRODUCT](../PRODUCT.md), trạng thái mới nhất trong [HANDOFF](../HANDOFF.md). Corpus và snapshot code trước sửa chưa được đưa vào repo public.

# Review Translate/Audit — 2026-11-27

Đã hoàn tất vòng review code và QA không dùng LLM thật. **135/135 test pass**,
trong đó **70 test Translate/Audit** và 65 test crawler. So với bộ test trước
review, bổ sung 33 test: 30 regression, 2 hành trình HTTP API và 1 hành trình
CLI qua HTTP adapter thật với server giả lập. Không gọi model cloud hoặc
local, không dùng API key thật, không sửa file nguồn crawl.

Các lỗi tái hiện trong phạm vi lượt này đã được sửa. Kết quả cho phép chuyển
sang pilot model thật có phạm vi nhỏ; chưa chứng minh chất lượng dịch,
khả năng hiểu ngữ nghĩa của audit hay quota/billing tài khoản.

## Các phát hiện và bản sửa

P1: có thể làm sai trạng thái, sử dụng kết quả cũ như đã hoàn tất hoặc ảnh
hưởng khả năng phục hồi. P2: lỗi validation, hiển thị, định dạng hoặc hiệu năng.

| Mức | Tình huống người dùng / lỗi trước sửa | Kết quả sau sửa |
| --- | --- | --- |
| P1 | Provider trả 429; Pause rồi Resume có thể xóa cooldown. Một job khác cùng project cũng có thể gọi tiếp. | Giữ deadline khi điều khiển job, lưu cooldown chung theo provider/quota scope trong SQLite, áp dụng cả sau restart và ở job khác. 429 không tiêu ngân sách retry nội dung. |
| P1 | Bấm Resume đúng lúc thread cũ đang thoát: job chuyển queued nhưng không có thread mới chạy. | Manager kiểm tra thread trước khi đổi state và khởi động worker trong cùng vùng khóa. API báo 422, giữ trạng thái cũ khi worker còn dừng. |
| P1 | Một unit audit có vấn đề nhưng bị buộc retry cả task, đụng revision tốt đã khóa. | Retry chỉ unit thiếu kết quả/unresolved/stale; tách khỏi sibling tốt, giữ revision và lịch sử. Task thực thi failed/running vẫn được retry dù có kết quả cũ. |
| P1 | Đã yêu cầu retry, các revision cũ vẫn đủ coverage nên có thể export như đã xong. | Export kiểm tra state và task chưa hoàn tất, thêm `draft`/`unfinished_work`, yêu cầu `allow_partial` cho draft. TXT/DOCX hiển thị nhãn; JSONL/XLSX có manifest. |
| P1 | Model trả lại nguyên tiếng Trung hoặc output bất thường: chỉ có flags nhưng job/export vẫn coi là hoàn tất sạch. | Tín hiệu CJK/độ dài/lặp đoạn được đưa vào unresolved và `completed_with_issues`; export phải là draft. Đây vẫn là heuristic, cần người đối chiếu. |
| P1 | Retry unit có context provisional sai; chính dữ kiện cũ được gửi lại để hướng dẫn retry, rồi xung đột với đề xuất mới. | Context provisional/conflicted từ unit retry chuyển `superseded`, giữ lịch sử và ngừng được chọn. Quyết định đã confirmed được giữ. Dữ kiện đã rejected không gây conflict với giá trị mới; cùng giá trị đã reject vẫn bị chặn. |
| P1 | Import bỏ mất `completeness`/`full_book_verified`; một bộ ba JSONL cùng bị đảo chương vẫn có thể được nhận. | Snapshot mới giữ receipt, nguồn unknown/incomplete cần chấp nhận partial; kiểm tra thứ tự chapter/block và mapping paragraph. `checked` chỉ là QA cấu trúc, không chứng nhận đủ toàn truyện. |
| P2 | Context delta sai kiểu, gồm evidence ID là list, có thể làm crash worker hoặc bỏ cả bản dịch hợp lệ. | Từ chối metadata lỗi, giữ bản dịch hợp lệ và gắn `CONTEXT_DELTA_REJECTED`. Không gọi lại model chỉ để sửa metadata tùy chọn. |
| P2 | Correction có ID/index/evidence sai kiểu có thể tạo exception ngoài validation. | Trả lỗi `Invalid` ổn định; kiểm tra hash, before, vị trí, bằng chứng, lock và glossary trước commit. Parent translation không bị sửa. |
| P2 | Glossary priority/backreference không hợp lệ hoặc rule cascade lỗi được phát hiện muộn, có thể phí nhiều lần generate. | Kiểm tra config sớm; lỗi glossary xác định ở runtime dừng job sau lần đầu. Với bản dịch raw hợp lệ, cache giữ response để job mới có glossary phù hợp có thể tái sử dụng. |
| P2 | Plan recompute context khác request đã checkpoint; input budget quá nhỏ trả lỗi thay vì giải thích. | Plan ưu tiên request đã đóng băng, có `request_is_frozen`. Plan mới mô phỏng chia target và trả `problems`, không gọi provider. Preview chỉ là task tiếp theo, không phải dự toán toàn truyện. |
| P2 | Poll trạng thái và xem một trang review nạp cả truyện/các revisions vào Python. | Summary aggregate bằng SQL; review lấy page ở SQLite và trả task/error cho cả unit chưa có revision. Kiểm tra lease và polling worker chỉ đọc cột cần thiết. SQLite vẫn phải xử lý JSON nội bộ. |
| P2 | OpenRouter mặc định đọc nhầm tên biến key; `Retry-After: inf` tạo deadline không dùng được; metadata/envelope sai cấu trúc gây crash. | Chọn `OPENROUTER_API_KEY` theo provider, loại số không hữu hạn, chuẩn hóa lỗi provider và usage. Không lưu raw exception có khả năng chứa credential. |
| P2 | DOCX có newline nằm trong `w:t`, Word không thể hiện đúng ngắt dòng trong đoạn. | Dùng `w:br` và `w:tab`. Export giữ atomic write; XLSX tiếp tục chặn công thức trong text nguồn. |

UI cũng hiển thị state/error của task trong Review, nhắc khi đang xem kết
quả cũ trong lúc retry, và chỉ hiện Resume/Retry khi worker đã nhả lease và
deadline của job đã qua. API vẫn kiểm tra điều kiện khi thao tác tới server.

## Hành trình đã kiểm tra

- Import snapshot → chọn phạm vi → create → plan: không gọi model; chặn
  nguồn sai mapping/đảo chương, nguồn chưa kiểm chứng cần partial tường minh.
- Translate → glossary → checkpoint → audit → correction → lock → export:
  ID/hash/paragraph phải khớp; raw và revision cũ được giữ; có đủ bốn định dạng.
- 429 lặp lại → pause → restart/store mới → resume; auth/model error;
  request vượt token cap; input/output không vừa phải split hoặc needs_review.
- Pause/cancel trong request, lease hết hạn, worker cũ ghi checkpoint,
  duplicate worker, resume khi thread đang thoát, retry unit lỗi cạnh sibling khóa.
- Response sai schema/thiếu hoặc đảo ID, correction sai type/hash/evidence,
  delta sai cấu trúc, glossary không idempotent, output còn chữ Trung.
- HTTP API: hành trình dịch/audit/review/download, validation 422, xem lỗi
  của unit chưa có output, review phân trang và phục hồi sau resume bị từ chối.
- CLI: các process riêng dùng cùng DB; import → create → plan → HTTP local
  stub → translate → audit → xuất JSONL/XLSX/TXT/DOCX. Stub chỉ trả fixture
  cố định, không phải model và không đánh giá nghĩa bản dịch.

## Dry-run trên dữ liệu crawl hiện có

Kiểm tra 5 đường dẫn snapshot; một số là bản sao/revision của cùng truyện,
không tính như 5 tác phẩm độc lập. Không tạo bản dịch giả cho corpus này.

| Nguồn | Kết quả | Paragraph thân truyện | Work units |
| --- | --- | ---: | ---: |
| `data/books/夺走龙傲天渣男的一切-快穿` | Nhận với partial do thiếu QA receipt | 13.001 | 2.253 |
| `data2/books/夺走龙傲天渣男的一切-快穿` | Nhận với partial do thiếu QA receipt | 13.158 | 2.260 |
| `data2/books/夺走龙傲天渣男的一切-快穿-bbcdfd5d0c76` | Nhận; QA checked/catalogued, full_book_verified=false | 13.158 | 2.260 |
| `data5/books/小青梅` | Nhận với partial do thiếu QA receipt | 6.530 | 965 |
| `data5/books/小青梅-e3189cd938c0` | Từ chối: có chapter không có body block | — | — |

Với bốn nguồn được nhận: ghép lại từ offset/sub-unit khớp chính xác từng
paragraph/title, source hash khớp, file crawl trước/sau giữ nguyên. Summary
và trang review cuối không gọi các hàm nạp toàn bộ run/book/revisions; thời
gian đo một lượt khoảng 0,04–0,10 giây trên máy hiện tại, không phải benchmark
tải đồng thời. Nguồn bị từ chối không bị sửa để ép import.

## Bằng chứng và cách chạy lại

- [Toàn bộ test cuối](../../qa/translate-audit-review-2026-11-27/final-tests.txt):
  135 test pass, 13,861 giây.
- [37 test Translate/Audit trước review](../../qa/translate-audit-review-2026-11-27/baseline-tests.txt)
  đều pass nhưng chưa bao phủ các lỗi vừa tìm được.
- [17 regression ban đầu, trước sửa](../../qa/translate-audit-review-2026-11-27/regressions-before.txt),
  [các case bổ sung trước sửa](../../qa/translate-audit-review-2026-11-27/additional-before.txt),
  [context retry trước sửa](../../qa/translate-audit-review-2026-11-27/context-before.txt).
- [Kết quả corpus](../../qa/translate-audit-review-2026-11-27/corpus-dry-run.json) và
  [script dry-run](../../qa/translate-audit-review-2026-11-27/corpus_dry_run.py).
- Snapshot code trước sửa nằm trong `qa/translate-audit-review-2026-11-27/before/`;
  workspace không có Git repository nên không có commit/PR cho lượt này.

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python qa/translate-audit-review-2026-11-27/corpus_dry_run.py
```

Python compile và `node --check` với script trích từ UI đều pass. Chưa chạy
kiểm thử tương tác trình duyệt trong lượt review này; HTTP/CLI test không
chứng minh layout, nút bấm và các race của DOM trên trình duyệt thật.

## Giới hạn cần giữ khi chuyển sang model thật

1. Chưa có bằng chứng dịch đúng nghĩa, audit bắt đúng sai, khả năng tuân thủ
   structured output của model thực, tốc độ hay quota/billing thực tế.
   Cache/lease không bảo đảm exactly-once với provider khi mất kết nối.
2. Context thay đổi chưa tự invalidate các task phía sau đã dùng dữ kiện cũ;
   request đã checkpoint giữ nguyên. Khi đổi quyết định tên/quan hệ quan trọng,
   cần kiểm tra phạm vi ảnh hưởng hoặc chạy job mới. Quote có trong nguồn không
   chứng minh phát biểu của model là đúng. Conflict chưa có UI phân xử đầy đủ.
3. Quota hết hạn vẫn cần Resume; chưa có supervisor tự thức dậy. Profile,
   settings, glossary cố định theo job: sửa cấu hình cần tạo job mới.
4. Revision lock không phải human approval. Chưa có sửa text/duyệt ngữ nghĩa
   trong UI hoặc round-trip Excel. `human_approved` vẫn false khi export.
5. Target hiện là title và body; author note nằm riêng trong artifact crawler,
   chưa là target dịch. Chưa có kiểm chứng độc lập nguồn đủ toàn truyện.
6. Receipt completeness mới áp dụng khi import lại; snapshot cũ giữ nguyên
   provenance đã lưu, không được tự suy diễn lại thành đã xác minh.
