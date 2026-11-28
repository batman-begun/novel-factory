# Bằng chứng kiểm thử

## Chạy được từ fresh clone

Chạy `python -m unittest discover -s tests -v` sau khi cài dependencies. Suite 135 test tự tạo fixture và HTTP stub local, không cần corpus/key/model. Hành trình API và CLI kiểm cả Translate → Audit → export. [Kết quả baseline public](verification/baseline-tests.txt) ghi lần chạy trên source chuẩn bị cho repo.

CI chạy cùng lệnh trên Python 3.11/3.14. Kết quả GitHub Actions gắn với commit được kiểm. HANDOFF ghi trạng thái local/CI tại lần bàn giao gần nhất.

## Bằng chứng lịch sử 27/11/2026

| Thư mục | Ý nghĩa |
| --- | --- |
| `crawler-review-2026-11-27/` | Baseline và regression trước sửa, có failure được giữ nguyên để giải thích lỗi |
| `crawler-improvement-2026-11-27/` | Regression/UAT sau sửa và cached corpus replay |
| `translate-audit-review-2026-11-27/` | QA trước/sau sửa, 135-test run và corpus dry-run |

Đường dẫn máy riêng đã được đổi thành repo path/`<temp>`. Kết quả pass/fail và số liệu vẫn theo lượt gốc. Raw HTML, corpus, DB, XLSX, snapshot code trước sửa và runtime process state nằm ngoài bản public. Các field trỏ tới artifact như golden/books mô tả file lịch sử chưa được đưa lên Git.

`corpus_dry_run.py` chỉ quét các thư mục `data`, `data2`…`data6` có sẵn trên máy. Fresh clone không có các snapshot đó, nên chạy script không tái hiện được kết quả corpus cũ và sẽ ghi lại report rỗng. Dùng suite trong `tests/` để kiểm baseline, giữ report corpus gốc khi chưa có bộ dữ liệu riêng.

Browser UAT cũ chỉ là DOM/thao tác của crawler trên fixture. Lượt Translate/Audit review đã kiểm HTTP/CLI nhưng chưa kiểm tương tác browser. Cached replay kiểm reconstruction và provenance trên cache cũ. Những bằng chứng này chưa đo chất lượng của model hoặc độ đầy đủ của nguồn web hiện tại.
