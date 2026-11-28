> Tài liệu lịch sử trước baseline GitHub. Phạm vi hiện hành nằm trong [PRODUCT](../PRODUCT.md), trạng thái mới nhất trong [HANDOFF](../HANDOFF.md). Corpus và snapshot code trước sửa chưa được đưa vào repo public.

# SEGMENT SCHEMA v2 — đã implement (`novelcrawl/export_xlsx.py`)

XLSX là **bề mặt đối soát**, không phải source of truth. Source of truth = `segments.jsonl` / `blocks.jsonl` / `chapters.jsonl`.

---

## 0. Thay đổi so với v1 (đo từ dữ liệu thật)

Đo trên 127 chương thật: **median paragraph = 33 chữ, 74% dưới 50 chữ**. Nguồn dùng `<p>` ở mức *câu*.

Hệ quả: "dịch theo đoạn" thực chất là "dịch theo câu" → mất đại từ hồi chỉ, văn rời rạc. Phải thêm một tầng nữa.

| Tầng | Số lượng | Vai trò |
|---|---|---|
| `chapter` | 127 | split bằng `第N章` |
| `block` | 2.126 | **đơn vị dịch** — gộp 4–8 paragraph, ~240 chữ |
| `segment` | 13.001 | **đơn vị đối soát** — paragraph gốc |

Đo block: p10/p50/p90 = 201 / 241 / 278 chữ, max 418, 6 paragraph/block.

---

## 1. Sheet `blocks` — NƠI DỊCH

| Cột | Field | Ghi chú |
|---|---|---|
| A | `block_id` | `b0001-c0001-k001` — bất biến |
| B | `chapter_idx` | |
| C | `chapter_title` | |
| D | `n_paras` | số paragraph gộp |
| E | `zh_len` | |
| F | **`zh`** | các paragraph nối bằng `\n` |
| G | **`vi`** | ← **sửa ở đây** |
| H | `vi_len` | công thức `LEN(vi)` |
| I | `ratio` | công thức `LEN(vi)/zh_len`, kỳ vọng 1.3–2.0 |
| J | `status` | dropdown `todo/mt/edited/reviewed/locked` |
| K | `mt_model` | model đã dịch |
| L | `glossary_hits` | thuật ngữ xuất hiện trong block |
| M | `qa_flags` | `STALE` `CJK_LEFT` `RATIO_HIGH` `NAME_MISMATCH` |
| N | `notes` | |
| O | `seg_range` | `seg đầu … seg cuối` để drill down |

## 2. Sheet `segments` — NƠI ĐỐI SOÁT (read-only)

`seg_id` · `block_id` · `chapter_idx` · `chapter_title` · `para_idx` · `zh` · `zh_len` · `zh_hash` · `src` · `confidence` · `qa_flags` · `notes`

Không có cột `vi` — để không ai nhầm chỗ gõ.

## 3. Sheet phụ

- `chapters` — `chapter_idx, chapter_num, title, zh_len, seg_count, block_count, src, flags, author_note`
- `glossary` — `zh, vi, loại, variants, count, first_chapter, locked, note`
- `qa` — report từ validator
- `readme` — quy ước

---

## 4. Cleaner đang chạy (không phải trang trí)

1. **Bỏ `【作者有话说】` + mọi thứ sau nó** → lưu riêng vào `chapters.author_note`.
   - 21/127 chương có note. Chính nó gây ra 10 cảnh báo "cụt đuôi" giả và 2 chương "dài gấp 3" giả.
   - Guard: note > 800 chữ → `ERROR NOTE_TOO_LONG` (nghi cắt nhầm giữa chương).
2. **Bỏ breadcrumb / `传送门：…` / ad** ở mỗi trang đọc.
3. **Bỏ toàn bộ text trước `第1章`** (đó là 简介 + tips của site).
4. Gom paragraph **xuyên trang** rồi mới split chương (chương vắt qua 2 trang).

## 5. Validator đang chạy

- `第N章` numbering liên tục 1..N, báo GAP
- chương rỗng
- title trùng
- length band `[0.35×, 2.5×]` median → `LEN_OUTLIER` (cảnh báo, **không tự sửa**)
- CJK ratio ≥ 0.80 (0.857 là bình thường: dấu câu không phải CJK)
- PUA phải = 0
- kết chương phải là `。！？…—～」”` (— là kết hợp lệ, `直到他看见——`)
- note quá dài

## 6. Round-trip (chưa viết — D1)

```
blocks.jsonl ──export──► XLSX ──import──► blocks.jsonl
                              chỉ đọc: block_id, vi, status, mt_model, notes
```

`merge_after_recrawl`: so `zh_hash` của segment → `STALE`.

---

## 7. XLSX hay cái khác — giữ nguyên kết luận

XLSX đúng cho bề mặt review. CSV mất multi-sheet/format/dropdown. XLIFF đúng model nhưng không ai soi 13k dòng bằng mắt — để dành cho lúc thuê dịch giả.
