> Tài liệu lịch sử trước baseline GitHub. Phạm vi hiện hành nằm trong [PRODUCT](../PRODUCT.md), trạng thái mới nhất trong [HANDOFF](../HANDOFF.md). Corpus và snapshot code trước sửa chưa được đưa vào repo public.

# Crawler review + QA/UAT — 2026-11-27

Đây là báo cáo review trước lượt sửa crawler. Các reproduction được xử lý
trong lượt hoàn thiện sau đó; suite tích hợp hiện tại chạy 135/135 test pass.
Xem log sau sửa tại [tests-results.txt](../../qa/crawler-improvement-2026-11-27/tests-results.txt)
và replay tại [golden-replay-results.json](../../qa/crawler-improvement-2026-11-27/golden-replay-results.json).
Phần dưới giữ lại phát hiện và bằng chứng tại thời điểm review.

**Kết luận:** crawler chạy được luồng chuẩn, nhưng chưa đủ tin cậy để dùng
`done` làm bằng chứng lấy đủ và đúng toàn văn trên site mới. Các vấn đề cần
ưu tiên là mất正文 âm thầm, nhận nhầm nội dung khóa, trộn chương và containment
đường dẫn output. Không có thay đổi code production hoặc dữ liệu Crawl gốc.
Không đụng code Translate/Audit. Tất cả artifact mới nằm dưới thư mục QA này
và tài liệu review ở root; không có PR/commit vì workspace không phải Git repo.

## Phạm vi và bằng chứng

- Đọc pipeline, sources/adapters, fetch/cache, text/validator, DB/CLI,
  server, UI, XLSX exporter và bộ test hiện có.
- Baseline: **22/22 test pass**.
- Suite review mới: **25 test định hướng**, **23 failure, 2 control pass,
  0 error**. Assertions mô tả hành vi mong muốn; suite cố tình đỏ trên code
  hiện tại để làm regression contract cho lượt sửa. Đây không phải mẫu ngẫu
  nhiên để tính tỷ lệ lỗi của sản phẩm, và 23 failure không đồng nghĩa 23
  root cause độc lập. Một số assertions là detection/recovery requirements.
- Browser UAT desktop thật qua T3 preview, HTTP origin fixture cục bộ;
  kiểm tra bổ sung viewport 390×844. Hai port riêng 18870/18871, DB/config/cache
  riêng; không tác động server 8770 hoặc sách/config đã có.
- Có kiểm thử kill -9 process app **do UAT tạo** khi đang crawl, restart và
  resume. Đã đóng tab và dừng harness/app UAT sau kiểm tra.
- Golden replay HTML 52shuku đã cache: **162/162 trang, 127 chương,
  494.917 ký tự, 2.133 block, 13.158 segment**, 0 validator error,
  2 cảnh báo độ dài chương; **163 cache hit, 0 network request**.
  Đây là replay dữ liệu đã có, không phải kiểm chứng web công khai hiện tại
  hay xác nhận độc lập tính đầy đủ của sách.
- Chưa live crawl thêm toàn truyện trên site công khai trong lượt review này.
  Chưa load/stress test hàng chục job, mô phỏng disk-full, power loss thật,
  kiểm quyền filesystem hoặc mọi biến thể site/encoding.
- Hash 13 file production đã đọc được lưu; kiểm lại cuối review không đổi.

## UAT — kết quả theo tình huống

| ID | Tình huống | Kết quả | Bằng chứng ngắn |
|---|---|---|---|
| UAT01 | Nhập URL → Kiểm tra | PASS | Nhận config, 6 chương, author và sample đúng fixture |
| UAT02 | Bấm Crawl → hoàn tất | PASS | 6/6 trang, 6 chương, done trên UI |
| UAT03 | Bấm tải XLSX và mở lại | PASS | Download browser hoàn tất; 12.643 byte, 6 sheet, 6 chương |
| UAT04 | Pause, chờ ổn định, duplicate URL, resume | PASS | Sau request đang dở: 4/12 giữ nguyên; POST trùng trả cùng ID |
| UAT05 | Cancel queued job | PASS | State cancelled qua API; chưa claim cancel đang assemble |
| UAT06 | Một chương là thông báo mua/đăng nhập HTTP 200 | FAIL | Vẫn done 6 chương; QA không error |
| UAT07 | URL chỉ là chương 1, có 下一章 | GAP | generic-single vẫn done 1 chương, completeness chưa xác định |
| UAT08 | Nguồn lỗi 503 rồi phục hồi → resume ngay | FAIL | Nguồn đã 200; job vẫn failed 1/6, circuit open 900s |
| UAT09 | Kill app ở 4/12 → restart → resume bằng UI | PASS | interrupted rồi done 12/12; trang 1–4 mỗi trang chỉ 1 request |
| UAT10 | Bấm selector gợi ý | FAIL | TypeError; ô không được điền |
| UAT11 | Nhập chuỗi không phải URL qua API | FAIL | Vẫn tạo queued job |
| UAT12 | Hơn 50 job rồi tìm/resume job paused cũ | FAIL | Job cũ không có trong list; URL trùng tạo ID mới |
| UAT13 | Load/save config không thay ý định | FAIL | author mất, follow_next=false bị đổi thành true |
| UAT14 | Viewport nhỏ 390px | LIMITATION | Trang rộng 661px; không chặn luồng desktop |

UAT09 có request trang 5 lặp vì bị kill khi request đó đang dở; đây là hành
vi chấp nhận được. Không có cam kết API exactly-once. UAT04 pause cho phép
request đang dở hoàn tất rồi mới đứng yên; snapshot ban đầu 3 trang thành 4
không được tính là lỗi pause.

## Phát hiện, xếp theo ưu tiên

P1 = chặn việc tin cậy toàn văn/đường dẫn output khi gặp điều kiện tương ứng.
P2 = phải sửa để mở rộng site, phục hồi và thao tác ổn định. P3 = validation/UX
mức thấp hơn. Các mức là đánh giá review, không phải khẳng định mọi sách đều
bị ảnh hưởng. C21/C23 ghi rõ là limitation, không giả làm hồi quy mới.

### C01 — P1 — Extractor làm mất văn bản gốc trong HTML hỗn hợp

**Trạng thái:** confirmed bug. **Repro:** CR01, CR03.

Khi có ≥3 phần tử p/heading, direct text và tail bị bỏ. Khi payload JS dài hơn DOM, extractor thay toàn bộ DOM bằng payload, bỏ phần mở/kết hiện hữu.

**Đã quan sát:** Fixture có direct prose + 3 p chỉ còn ba p; fixture DOM + base64 mất câu mở và câu kết.

**Vị trí:** [novelcrawl/sources.py:61](../../novelcrawl/sources.py#L61).

**Hướng sửa/acceptance:** Duyệt DOM theo thứ tự và giữ text/tail; mở rộng payload tại vị trí gốc thay vì chọn một trong hai toàn văn. Test lossless trên fixture hỗn hợp.

### C02 — P1 — Noise filter xóa nhầm lời thoại có nghĩa

**Trạng thái:** confirmed bug. **Repro:** CR04.

Regex search trên cả paragraph xóa toàn đoạn nếu chứa 请大家收藏, kể cả lời thoại thật trong truyện.

**Đã quan sát:** 他说：“请大家收藏这本书，那是她唯一留下的东西。” bị xóa hoàn toàn.

**Vị trí:** [novelcrawl/text.py:18](../../novelcrawl/text.py#L18).

**Hướng sửa/acceptance:** Giới hạn theo vị trí/DOM và dấu hiệu watermark đã xác nhận; giữ và flag trường hợp mơ hồ. Không xóa substring nội dung truyện.

### C03 — P1 — Trang mua chương/đăng nhập HTTP 200 được tính thành正文

**Trạng thái:** confirmed bug. **Repro:** CR13, UAT06.

Crawler chỉ kiểm challenge và paras không rỗng; validator không phân biệt paywall placeholder có chữ Hán với truyện.

**Đã quan sát:** UAT 6 chương, chương 3 là thông báo phải mua/đăng nhập: job vẫn done, QA không có lỗi.

**Vị trí:** [novelcrawl/pipeline.py:108](../../novelcrawl/pipeline.py#L108).

**Hướng sửa/acceptance:** Phân loại blocked/login/paywall trước khi nhận正文, giữ lý do/task chưa đủ; không vượt nội dung khóa. Thêm fixtures 200-OK giả thành công.

### C04 — P1 — Mất danh tính chương nhưng job vẫn done

**Trạng thái:** confirmed bug + missing detection. **Repro:** CR11, CR12.

Các trang được nối thành một list paragraph rồi split; không đối chiếu label/ID chương từ TOC với kết quả. Validator không có kiểm tra trùng nội dung.

**Đã quan sát:** Hai chapter tasks, task cuối thiếu heading: done 2/2 nhưng chỉ một chương. Hai body giống hệt với title khác không có cảnh báo.

**Vị trí:** [novelcrawl/pipeline.py:157](../../novelcrawl/pipeline.py#L157).

**Hướng sửa/acceptance:** Giữ metadata TOC/chapter task và source mapping, kiểm coverage theo contract adapter; thêm duplicate-body flag. Không ép số URL=chương cho linear-reader.

### C05 — P1 — Tên truyện có thể thoát khỏi thư mục output

**Trạng thái:** confirmed unsafe path construction. **Repro:** CR14.

slug chỉ thay ngoặc/khoảng trắng và dấu gạch, không chặn / hoặc ..; metadata không tin cậy được ghép thẳng vào output path.

**Đã quan sát:** Tên ../escape cho resolved book directory nằm ngoài out/books. Test chỉ tính đường dẫn, không khai thác ghi file tùy ý.

**Vị trí:** [novelcrawl/pipeline.py:24](../../novelcrawl/pipeline.py#L24).

**Hướng sửa/acceptance:** Filename an toàn, chặn absolute/path separators/traversal, kiểm resolved containment trước mọi write; dùng ID làm thành phần đường dẫn chính.

### C06 — P1 — Generic TOC trộn chương từ khu vực truyện khác

**Trạng thái:** confirmed bug. **Repro:** CR23.

Chọn container có tổng anchor chương cao nhất có thể chọn body; link ở sidebar/aside bị nhập vào cùng danh sách sách.

**Đã quan sát:** HTML đầy đủ có 6 link /current và 6 link /other trong sidebar: plan trả 12 link.

**Vị trí:** [novelcrawl/sources.py:283](../../novelcrawl/sources.py#L283).

**Hướng sửa/acceptance:** Ưu tiên container TOC tập trung, loại sidebar/recommendations và kiểm URL/source scope; không chọn body chỉ vì đếm nhiều nhất.

### C07 — P1 — Phân trang có thể bỏ trang mà không báo thiếu

**Trạng thái:** confirmed edge bugs. **Repro:** CR09, CR10.

LinearReader chỉ lấy link _N.html, bỏ trang hiện tại dù trang đó có正文; crawl coi gặp lại next URL là kết thúc bình thường.

**Đã quan sát:** Reader có正文 chương 1 tại book.html chỉ plan book_2.html. Next-page trỏ vòng về trang đã thấy vẫn được done.

**Vị trí:** [novelcrawl/sources.py:185](../../novelcrawl/sources.py#L185).

**Hướng sửa/acceptance:** Phân biệt trang giới thiệu/trang đọc đầu; bảo toàn trang đọc hiện tại, kiểm coverage page range khi có bằng chứng. Cycle cần warning/error về completeness. Logic cycle ở pipeline.py:116.

### C08 — P2 — Nhận dạng heading và số chương gây split sai

**Trạng thái:** confirmed bugs. **Repro:** CR05, CR06.

EXTRA_RE match prefix ngắn cả câu kể; cn2int không xử lý kiểu chữ số Hán đọc từng chữ số.

**Đã quan sát:** 尾声渐渐消散，她终于放下了手。 thành tên chương phụ; 一〇一 bị đổi thành 1 thay vì 101.

**Vị trí:** [novelcrawl/text.py:10](../../novelcrawl/text.py#L10).

**Hướng sửa/acceptance:** Nhận heading theo cấu trúc/context, không chỉ prefix; phân biệt dãy chữ số với số dùng 十百千; thêm test volume reset và câu kể gần heading.

### C09 — P2 — TOC đảo thứ tự chưa xử lý đúng toàn cục

**Trạng thái:** confirmed bugs. **Repro:** CR07, CR08.

Chỉ đảo khi ≥6 số; TOC phân trang đảo từng trang nhưng ghép nguyên thứ tự các trang.

**Đã quan sát:** TOC 5→1 giữ nguyên. Hai trang 12→7 và 6→1 thành 7..12,1..6.

**Vị trí:** [novelcrawl/sources.py:598](../../novelcrawl/sources.py#L598).

**Hướng sửa/acceptance:** Xác định hướng toàn TOC sau thu thập, bảo toàn volume/extra. Không sort toàn bộ theo số nếu có reset theo quyển. Paginated assembly ở sources.py:501.

### C10 — P2 — Resume không tự phục hồi artifact/cache hỏng

**Trạng thái:** confirmed recovery gaps. **Repro:** CR15, CR16.

Task done nhưng page JSON thiếu không được đưa lại pending. Cache gzip hỏng lỗi trước khi thử mạng, resume/new job tiếp tục đụng cache hỏng.

**Đã quan sát:** Resume task done thiếu file: fetcher không được gọi và NO_CHAPTERS. Cache không hợp lệ: BadGzipFile, network chưa được thử.

**Vị trí:** [novelcrawl/pipeline.py:100](../../novelcrawl/pipeline.py#L100).

**Hướng sửa/acceptance:** Reconcile DB với artifact trước resume; kiểm integrity/invalidate cache hỏng và refetch. Ghi cache và metadata atomic. Đọc cache ở fetch.py:159.

### C11 — P2 — Circuit breaker làm hỏng reconnect và bỏ qua mirror

**Trạng thái:** confirmed operational bug. **Repro:** CR17, UAT08.

Primary breaker open gây raise trước mirror fallback. Resume reset task nhưng không xử lý cooldown/waiting của fetcher.

**Đã quan sát:** Nguồn UAT đã trả 200 trở lại; resume vẫn failed 1/6, task error circuit open ... retry in 900s. Mirror test không đi tới network.

**Vị trí:** [novelcrawl/fetch.py:172](../../novelcrawl/fetch.py#L172).

**Hướng sửa/acceptance:** Cho phép mirror khi primary đang mở, hiển thị cooldown/waiting và có chính sách probe lại khi user resume; không đốt attempts toàn bộ queue trong cooldown.

### C12 — P2 — Bấm gợi ý selector không điền được form

**Trạng thái:** confirmed browser bug. **Repro:** UAT10.

setSel nhận cfgToc/cfgContent nhưng truyền trực tiếp cho querySelector, thiếu #.

**Đã quan sát:** Click gợi ý thật trong browser: Uncaught TypeError: Cannot set properties of null (setting value), input vẫn rỗng.

**Vị trí:** [novelcrawl/static/index.html:153](../../novelcrawl/static/index.html#L153).

**Hướng sửa/acceptance:** Dùng getElementById hoặc selector đúng; kiểm browser cho cả content và toc, không chỉ kiểm JavaScript syntax.

### C13 — P2 — Lưu config trên UI làm mất cấu hình đã có

**Trạng thái:** confirmed browser bug. **Repro:** UAT13.

Form không có author/follow_next nhưng save POST thay file, bỏ author và gán follow_next=true.

**Đã quan sát:** Config trước author=#author, follow_next=false; bấm Lưu config không đổi trường nào: author mất và follow_next=true.

**Vị trí:** [novelcrawl/static/index.html:178](../../novelcrawl/static/index.html#L178).

**Hướng sửa/acceptance:** Round-trip đủ field hoặc PATCH có merge; field không hiển thị phải được bảo toàn. Cho user điều khiển follow_next.

### C14 — P2 — Config selector hỏng bị bỏ qua âm thầm

**Trạng thái:** confirmed behavior with unsafe fallback. **Repro:** CR21.

Khi explicit content selector không khớp, Config.extract tự chuyển sang best_text_container mà không đưa ra dấu hiệu config hỏng.

**Đã quan sát:** content=#does-not-exist vẫn trả nội dung #other thay vì báo selector mismatch.

**Vị trí:** [novelcrawl/sources.py:529](../../novelcrawl/sources.py#L529).

**Hướng sửa/acceptance:** Explicit config nên fail closed hoặc fallback có thông báo/confidence rõ và kiểm lại trước nhận; không xuất dưới vẻ ngoài đã dùng selector đúng.

### C15 — P2 — Job cũ biến khỏi UI và bị tạo trùng sau 50 job

**Trạng thái:** confirmed API bug. **Repro:** UAT12.

List và dedupe đều dựa trên db.jobs() limit=50. Không có pagination hay ưu tiên active job.

**Đã quan sát:** Một job paused cũ + 51 job mới: list không còn job paused, POST cùng URL tạo ID mới.

**Vị trí:** [novelcrawl/server.py:129](../../novelcrawl/server.py#L129).

**Hướng sửa/acceptance:** Dedupe truy vấn trực tiếp trạng thái/URL trong DB với bảo vệ race; list có phân trang và luôn truy cập được active/interrupted jobs. DB limit ở db.py:92.

### C16 — P2 — Thiếu charset Big5 bị giải mã sai

**Trạng thái:** confirmed decoding bug. **Repro:** CR18.

Chọn encoding đầu tiên decode được và có ít nhất một ký tự CJK, không so chất lượng ứng viên.

**Đã quan sát:** Big5 這是一段繁體中文小說內容，測試編碼。 bị nhận GB18030 thành chữ sai/PUA.

**Vị trí:** [novelcrawl/fetch.py:80](../../novelcrawl/fetch.py#L80).

**Hướng sửa/acceptance:** Ưu tiên bằng chứng encoding đáng tin, chấm chất lượng/roundtrip và đánh dấu mơ hồ. Test Big5 thiếu/sai header, không chỉ cache GBK có metadata.

### C17 — P2 — Nguồn XLSX bắt đầu = bị ghi thành formula

**Trạng thái:** confirmed export bug. **Repro:** CR19.

Chuỗi nguồn được ghi trực tiếp làm cell value và openpyxl nhận =... là công thức.

**Đã quan sát:** Paragraph =1+1 có cell.data_type=f, không phải văn bản gốc. Test không chạy công thức hoặc gọi mạng.

**Vị trí:** [novelcrawl/export_xlsx.py:102](../../novelcrawl/export_xlsx.py#L102).

**Hướng sửa/acceptance:** Ép các ô nguồn/metadata thành literal text, giữ riêng các cột formula do app chủ động tạo; thêm round-trip test.

### C18 — P2 — Provenance xuất XLSX sai nguồn

**Trạng thái:** confirmed export bug. **Repro:** CR20.

Sheet segments và chapters gán cứng 52shuku bất kể site.

**Đã quan sát:** Export metadata origin.invalid vẫn có src=52shuku.

**Vị trí:** [novelcrawl/export_xlsx.py:102](../../novelcrawl/export_xlsx.py#L102).

**Hướng sửa/acceptance:** Lưu URL/chapter/source provenance thật và đưa qua pipeline/export; không chỉ thay nhãn domain nếu vẫn thiếu ánh xạ paragraph→trang.

### C19 — P2 — Fallback HTML để nguyên entity trong正文

**Trạng thái:** confirmed extraction bug. **Repro:** CR02.

tostring rồi strip tag không HTML-unescape.

**Đã quan sát:** 甲&amp;乙。 và &lt;结束&gt; còn nguyên entity thay vì & và <结束>.

**Vị trí:** [novelcrawl/sources.py:70](../../novelcrawl/sources.py#L70).

**Hướng sửa/acceptance:** Trích text bằng DOM có bảo toàn br/block hoặc decode entity đúng một lần, không regex-strip toàn HTML.

### C20 — P2 — Legado CSS chapterUrl không hoạt động với wrapper

**Trạng thái:** confirmed subset implementation bug. **Repro:** CR22.

Nếu biểu thức có href, code đọc href của node chapterList, không evaluate CSS accessor.

**Đã quan sát:** chapterList=li, chapterUrl=a@href trả không có URL dù li có anchor hợp lệ.

**Vị trí:** [novelcrawl/sources.py:759](../../novelcrawl/sources.py#L759).

**Hướng sửa/acceptance:** Chạy expression selector/accessor trên wrapper; detect unsupported syntax rõ. Không quảng bá tương thích toàn Legado.

### C21 — P2 — Chưa có trạng thái completeness độc lập với done

**Trạng thái:** known limitation, reproduced. **Repro:** UAT07.

generic-single đã ghi note chưa xác nhận cả bộ nhưng run_job vẫn DONE nếu validator không có error. Plan không chứng minh số chương cuối kỳ vọng.

**Đã quan sát:** URL chương 1 có link 下一章: done 1/1, chỉ một chương. Note thừa nhận chưa đủ không được đưa thành chất lượng đầu ra riêng.

**Vị trí:** [novelcrawl/sources.py:377](../../novelcrawl/sources.py#L377).

**Hướng sửa/acceptance:** Tách execution complete khỏi completeness verified/unknown/partial; hiển thị cảnh báo trên UI/export và gate handoff Translate. Không hứa phát hiện mọi đoạn thiếu nếu nguồn đã thiếu.

### C22 — P3 — API nhận URL không hợp lệ

**Trạng thái:** confirmed validation gap. **Repro:** UAT11.

NewJob.url chỉ là str, không validate HTTP(S)/host.

**Đã quan sát:** POST url=this is not a URL autostart=false được nhận thành queued job.

**Vị trí:** [novelcrawl/server.py:27](../../novelcrawl/server.py#L27).

**Hướng sửa/acceptance:** Validate URL/scheme và trả lỗi có thể sửa ở form; UI create phải hiển thị lỗi HTTP/network thay vì im lặng.

### C23 — P3 — UI bị tràn ngang trên màn hình nhỏ

**Trạng thái:** observed limitation. **Repro:** UAT14.

Bảng và config grid chưa có bố cục nhỏ phù hợp.

**Đã quan sát:** Viewport 390px có document width 661px. Luồng desktop vẫn sử dụng được.

**Vị trí:** [novelcrawl/static/index.html:1](../../novelcrawl/static/index.html#L1).

**Hướng sửa/acceptance:** Nếu mobile/tablet thuộc phạm vi: table wrapper scroll rõ, responsive form, nút và trạng thái luôn đọc được; không phải blocker nếu chỉ target Mac desktop.

## Rủi ro bổ sung từ code, chưa xác nhận bằng stress/fault test

- Cache HTML/meta ghi trực tiếp, chưa atomic và chưa lock theo URL. Hai job
  dùng cùng URL hoặc process chết giữa write có thể tạo cache hỏng; corruption
  recovery đã fail test, nhưng race hai writer chưa được tái hiện.
- `plan.json` và export JSONL/XLSX không được commit như một bộ artifact atomic.
  Kiểm tra crash ở lúc crawling đã qua, chưa đủ chứng minh an toàn crash trong
  discovery/assembling hoặc disk-full.
- Retry dùng nhiều lớp: fetch retries × task attempts. Circuit mở vẫn có thể
  làm queue nhanh chóng chuyển failed hàng loạt; không có scheduler chờ mạng.
- Fetch không có TTL/refresh UI. Re-crawl/resume có thể dùng mãi HTML cũ; có
  `force` nội bộ nhưng không có thao tác invalidate/refresh rõ cho người dùng.
- State/worker ownership chỉ nằm trong process. DB không có lease/claim task
  hoặc guard chống nhiều process. README đã giới hạn một server/data directory;
  chưa nên coi đó là hỗ trợ CLI + UI đồng thời hay multi-worker.
- Dedup create không atomic; đã chứng minh lỗi cửa sổ 50 job, chưa chạy race
  nhiều POST đồng thời. Cũng chưa có giới hạn thread/job/resource rõ.
- Các ngưỡng CJK/độ dài/giới hạn pagination cố định có thể false positive hoặc
  bỏ lọt. Duplicate body chỉ nên flag để kiểm, không tự xóa/chỉnh nội dung.
- Các ID xuất hiện tại dùng book_no=1 cho mọi sách. Downstream cần namespace
  book/source revision, không dùng riêng block_id/segment_id để merge các sách.

## Giới hạn chức năng hiện tại cần nói đúng

- Chưa có browser tier/headless, OCR, font-obfuscation decoder, CAPTCHA/login
  flow, proxy rotation hoặc self-healing agent. Có WAF detection heuristic,
  không phải khả năng vượt WAF; marker dài hơn ngưỡng còn có thể bỏ lọt.
- Fingerprint `ssr-json` có tên nhận dạng nhưng không có adapter SSR JSON riêng
  trong ADAPTERS; nó rơi về Generic, không thể coi là đã hỗ trợ payload Nuxt/Next.
- Legado chỉ một subset nhỏ và còn bug C20; `@js`/JSONPath/môi trường 阅读 đầy
  đủ không được hỗ trợ. Không có cơ sở tuyên bố hỗ trợ hàng nghìn rule/site.
- Generic không tự hiểu mọi TOC phân trang, Chapter 1/tiêu đề chương tùy biến,
  cấu trúc quyển/番外 hoặc trang đọc đơn. Config cần kiểm tra mẫu và đang có
  vấn đề UI C12–C14.
- Lấy được phần free không chứng minh đầy đủ; không xử lý paywall bằng bypass.
- Không xác minh độc lập nội dung thiếu ngay trên nguồn, không có reconciler
  đa nguồn. Crawler QA cũng không phải Audit dịch thuật.

## Thứ tự sửa đề xuất

1. C01–C07: chặn mất/trộn正文 và false success, bảo vệ đường dẫn.
2. C08–C11, C16, C19: nhận dạng/encoding và phục hồi đáng tin cậy.
3. C12–C15, C17–C18, C20–C22: cấu hình, queue, export và contract chất lượng.
4. Chạy lại toàn baseline + regressions; kiểm UAT tương ứng từng fix, rồi thử
   live có giới hạn trên nhiều template. Chỉ sau đó mới mở stress/soak test.
5. C23 theo phạm vi thiết bị; browser/OCR/reconciler là scope mở rộng riêng,
   không cần dựng thêm để sửa lỗi lossless và false success hiện có.

Không tự sửa production trong lượt review này. Bộ test và evidence đã sẵn
để nhánh implementation dùng, không cần tái dựng tình huống từ mô tả miệng.

## Chạy lại và artifact

```bash
# Baseline — mong đợi pass hiện tại
.venv/bin/python -m unittest discover -s tests -v

# Regression contract mới — hiện cố ý trả exit code 1 cho đến khi fix
.venv/bin/python qa/crawler-review-2026-11-27/test_review_regressions.py

# UAT fixture origin + app nguyên bản trên DB/config riêng
.venv/bin/python qa/crawler-review-2026-11-27/uat_harness.py
# Dùng UI port 18870; origin fixture port 18871.
# uat_api_checks.py dùng isolated harness; nên dùng runtime trống khi chạy lại.
```

- [qa/crawler-review-2026-11-27/issues.json](../../qa/crawler-review-2026-11-27/issues.json)
- [qa/crawler-review-2026-11-27/baseline-results.txt](../../qa/crawler-review-2026-11-27/baseline-results.txt)
- [qa/crawler-review-2026-11-27/regression-results.txt](../../qa/crawler-review-2026-11-27/regression-results.txt)
- [qa/crawler-review-2026-11-27/regression-results.json](../../qa/crawler-review-2026-11-27/regression-results.json)
- [qa/crawler-review-2026-11-27/test_review_regressions.py](../../qa/crawler-review-2026-11-27/test_review_regressions.py)
- [qa/crawler-review-2026-11-27/uat-browser-evidence.json](../../qa/crawler-review-2026-11-27/uat-browser-evidence.json)
- [qa/crawler-review-2026-11-27/uat-api-results.json](../../qa/crawler-review-2026-11-27/uat-api-results.json)
- [qa/crawler-review-2026-11-27/uat-reconnect-tasks.json](../../qa/crawler-review-2026-11-27/uat-reconnect-tasks.json)
- [qa/crawler-review-2026-11-27/uat-crash-before.json](../../qa/crawler-review-2026-11-27/uat-crash-before.json)
- [qa/crawler-review-2026-11-27/uat-crash-after.json](../../qa/crawler-review-2026-11-27/uat-crash-after.json)
- [qa/crawler-review-2026-11-27/golden-replay-results.json](../../qa/crawler-review-2026-11-27/golden-replay-results.json)
- [qa/crawler-review-2026-11-27/reviewed-source-manifest.json](../../qa/crawler-review-2026-11-27/reviewed-source-manifest.json)
