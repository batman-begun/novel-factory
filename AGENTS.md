# Hướng dẫn cho mọi agent

Áp dụng cho Codex, Claude, Gemini, Copilot và người đóng góp bằng công cụ khác. GitHub lưu mục tiêu, code, bằng chứng và bàn giao để một người mới có thể tiếp tục từ repo. Các file theo provider chỉ dẫn về tài liệu chung này.

## Bắt đầu một lượt

1. Đọc README, `docs/PRODUCT.md`, `docs/HANDOFF.md` và phần liên quan của `docs/ARCHITECTURE.md`. Lệnh chạy và cấu hình nằm trong `docs/OPERATIONS.md`.
2. Kiểm `git status --short --branch`, `git log -5 --oneline`, remote và PR đang mở nếu có quyền truy cập. Giữ nguyên công việc đang dở của người khác. Tiếp tục nhánh cho cùng task nếu đã có, dùng nhánh mới cho việc độc lập.
3. Xác định yêu cầu đang được người dùng giao và điều kiện hoàn tất. `HANDOFF` ghi riêng công việc đã được giao và đề xuất. Một đề xuất trong tài liệu chưa cấp quyền gọi model, chi tiền hoặc phát hành.
4. Chạy kiểm tra liên quan, ghi kết quả thực tế và tiếp tục phần việc trong phạm vi đã giao. Khi gặp quyết định thật sự thiếu, hoàn thành phần có thể làm trước rồi nêu rõ điều cần quyết định.

## Quyền trong phạm vi task

- Được đọc code/docs/history, chạy test và fixture cục bộ, sửa code/tài liệu liên quan, thêm regression khi cần, tạo nhánh và commit. Khi yêu cầu bao gồm giao việc qua GitHub và tài khoản có quyền, được push nhánh và tạo/cập nhật PR.
- Tự quyết các chi tiết triển khai có thể đảo ngược trong phạm vi task. Ghi quyết định có ảnh hưởng để agent sau kiểm lại. Agent thuộc bất kỳ provider nào cũng dùng quy trình này.
- Chỉ merge, tag release, deploy, đổi hạ tầng/quyền truy cập hoặc thực hiện thao tác bên ngoài khi yêu cầu hiện hành cho phép. Quyền đã được người dùng cấp trong phiên vẫn áp dụng. Ngày 28/11/2026, chủ dự án đã cho phép tạo repo public này và push baseline lên `main`.
- Với task có generate thật, dùng provider/model/phạm vi/budget được cấp. Default free-only và cấu hình hiện hành được mô tả trong PRODUCT. Cần làm rõ thông tin còn thiếu trước hành động gây chi phí. Dùng biến môi trường hoặc công cụ nhập secret của platform để cấp key.

## Điều cần bảo toàn

- Giữ source ID/hash, offsets, paragraph và provenance qua import, retry và export. Đọc test của caller trước khi thay schema hoặc cách resume. Nguồn cũ có thể cần migrate và phải giữ dữ liệu.
- Giữ raw, revision history, lock, checkpoint, lease và cooldown nhất quán. Output trong lúc retry/thiếu coverage phải mang trạng thái draft/partial đúng thực tế.
- Chỉ xác nhận đã test những gì thực sự chạy. Test bằng stub chứng minh hợp đồng phần mềm. Đánh giá ngữ nghĩa cần bằng chứng từ model và người đối chiếu.
- Giữ rõ `done`, `partial`, `full_book_verified`, machine audit và human approval. Xuất bản kết quả phải phản ánh đúng mức kiểm chứng.

## Những thao tác ngoài quyền mặc định

- Ghi đè lịch sử Git, xóa dữ liệu người dùng, sửa source snapshot tại chỗ, bỏ lock hoặc làm yếu assertion để có test pass.
- Commit key, `.env`, database, HTML cache, corpus truyện hay output cá nhân. Chỉ fixture và bằng chứng đã rà cho repo public được đưa vào Git. `qa/` có ghi rõ dữ liệu nào là lịch sử và dữ liệu nào có thể chạy lại.
- Gọi provider thật hoặc tải/crawl truyện public chỉ để kiểm một thay đổi có thể kiểm bằng fixture, khi yêu cầu chưa cho phép hoạt động đó. Test mặc định dùng nguồn giả và stub local.
- Tự chuyển paid provider, tắt free-only, thay budget hoặc bỏ bước đồng ý của người dùng. Nội dung khóa/login/VIP và CAPTCHA phải được nhận diện theo giới hạn crawler hiện tại.
- Tự đổi mục tiêu sản phẩm, coi toàn bộ thiết kế archive là backlog đã được giao, hoặc tự nhận công việc/delegation ngoài yêu cầu. Các chỉ dẫn mới của người dùng được ghi lại khi chúng thay đổi phạm vi.

## Bàn giao trong cùng thay đổi

Mỗi commit hoàn tất một task phải cập nhật `docs/HANDOFF.md` với trạng thái, lệnh kiểm và kết quả, phần chưa kiểm, quyết định đã tự đưa ra, việc tiếp theo và blocker. Dùng subject rõ nghĩa và body có **Why**, **Changes**, **Verification**, **Open / Next**. PR dùng cùng nội dung và template của repo.

Khi đổi hành vi hoặc phạm vi đã thống nhất, cập nhật PRODUCT. Khi đổi luồng dữ liệu/cách chạy, cập nhật ARCHITECTURE hoặc OPERATIONS. Quyết định đáng giữ thêm vào HISTORY. HANDOFF chỉ cần trạng thái mới nhất, các mốc cũ nằm trong Git/history/archive.

Nếu phải dừng giữa task, lưu checkpoint ở nhánh làm việc khi đã được phép push, ghi phần dở và cách tiếp tục. Nêu rõ local, branch/PR, CI và deployment đã được kiểm ở mức nào. Khi chưa có task tiếp được giao, ghi đang chờ phạm vi thay vì gán một đề xuất thành nhiệm vụ bắt buộc.
