"""L4 — validators. Deterministic, chạy trước khi accept."""
from __future__ import annotations
import statistics
import hashlib
from collections import defaultdict, Counter

from .text import cjk_stats


def validate(meta, chapters, segs) -> dict:
    g = (lambda k, d="": meta.get(k, d)) if isinstance(meta, dict) else (lambda k, d="": getattr(meta, k, d))
    report = {"book": g("title"), "author": g("author"), "status": g("status"),
              "chapters": len(chapters), "segments": len(segs), "errors": [], "warnings": []}

    if not chapters:
        report["errors"].append("NO_CHAPTERS")
        return report

    # 1. thiếu chương: num phải liên tục
    nums = [(c["idx"], c["num"], c["title"]) for c in chapters if c["num"] is not None]
    if nums:
        prev, gaps, resets, missing = 0, [], [], 0
        for idx, num, title in nums:
            if num > prev + 1:
                missing += num - prev - 1
                gaps.append((idx, prev, num, title[:24]))
            elif num <= prev:
                resets.append((idx, prev, num))
            prev = num
        report["last_chapter_num"] = nums[-1][1]
        if gaps:
            report["missing_chapters"] = missing
            report["errors"].append(
                f"GAP: thiếu {missing} chương — {gaps[:10]} (vị trí, có, chờ, tiêu đề)")
        if resets:
            report["warnings"].append(
                f"NUM_RESET: {len(resets)} lần số chương lùi — có thể đánh số theo quyển: {resets[:5]}")

    # 2. chương rỗng
    empty = [c["idx"] for c in chapters if not c["paras"]]
    if empty:
        report["errors"].append(f"EMPTY_CHAPTERS: {empty[:20]} (n={len(empty)})")

    # 3. title trùng
    titles = [c["title"] for c in chapters]
    dup = {t for t, n in Counter(titles).items() if n > 1}
    if dup:
        report["warnings"].append(f"DUPLICATE_TITLES: {list(dup)[:5]}")
    bodies = defaultdict(list)
    for ch in chapters:
        text = "".join(ch["paras"])
        if len(text) >= 80:
            bodies[hashlib.sha256(text.encode()).hexdigest()].append(ch["idx"])
    duplicates = [idxs for idxs in bodies.values() if len(idxs) > 1]
    if duplicates:
        report["warnings"].append(f"DUPLICATE_CONTENT: {duplicates[:20]}")

    # 4. length band
    lens = [sum(len(p) for p in c["paras"]) for c in chapters if c["paras"]]
    if lens:
        med = statistics.median(lens)
        report["median_chapter_len"] = int(med)
        report["chapter_len_min"] = min(lens)
        report["chapter_len_max"] = max(lens)
        outliers = [(ch["idx"], sum(map(len, ch["paras"]))) for ch in chapters if ch["paras"]
                    for L in [sum(map(len, ch["paras"]))]
                    if L < 0.35 * med or L > 2.5 * med]
        report["len_outliers"] = outliers
        if outliers:
            report["warnings"].append(
                f"LEN_OUTLIERS: {outliers[:10]} — chương dài/ngắn bất thường, "
                f"có thể do nguồn gộp chương. KHÔNG tự sửa; đối chiếu nguồn khác.")

    # 5. toàn văn
    total = "".join(p for c in chapters for p in c["paras"])
    st = cjk_stats(total)
    report["total_chars"] = st["chars"]
    report["cjk_ratio"] = st["cjk_ratio"]
    report["pua_total"] = st["pua"]
    if st["cjk_ratio"] < 0.80:
        report["errors"].append(f"LOW_CJK_RATIO: {st['cjk_ratio']}")
    if st["pua"] > 0:
        report["errors"].append(f"PUA_FOUND: {st['pua']}")

    # 6. kết thúc chương phải là dấu câu (— và ～ là kết kiểu hợp lệ của tác giả TQ)
    END_OK = ("。", "！", "？", "…", "—", "～", "」", "』", "”", "）", ")", ".")
    bad_end = [c["idx"] for c in chapters if c["paras"]
               and not c["paras"][-1].rstrip().endswith(END_OK)]
    if bad_end:
        report["warnings"].append(f"SUSPECT_TRUNCATION: {bad_end[:10]}")

    # 7. note quá dài = nghi 作者有话说 nằm GIỮA chương → cắt nhầm mất truyện
    long_notes = [(c["idx"], len(c["note"])) for c in chapters if len(c.get("note", "")) > 800]
    if long_notes:
        report["errors"].append(f"NOTE_TOO_LONG (nghi cắt giữa chương): {long_notes[:5]}")

    return report
