"""D0 — crawl 1 bộ đã hoàn thành → JSONL + XLSX."""
from __future__ import annotations
import argparse
import json
import os
import sys
import time

from .adapter_52shuku import crawl_book
from .export_xlsx import export
from .fetch import Fetcher
from .pipeline import slug
from .text import build_blocks, build_segments, split_chapters
from .validate import validate

BOOK_URL = "https://www.52shuku.net/yanqing/25_b/bkgfk.html"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=BOOK_URL)
    ap.add_argument("--out", default="data")
    ap.add_argument("--book-no", type=int, default=1)
    ap.add_argument("--delay", type=float, default=1.0)
    args = ap.parse_args()

    t0 = time.time()
    fetcher = Fetcher(os.path.join(args.out, "raw"), delay=args.delay)
    meta, paras = crawl_book(fetcher, args.url, log=print)

    chapters = split_chapters(paras, meta.para_sources)
    report = validate(meta, chapters, [])
    segs = build_segments(chapters, args.book_no)
    blocks = build_blocks(segs)
    report["segments"] = len(segs)
    report["blocks"] = len(blocks)
    report["completeness"] = "incomplete" if report["errors"] else "catalogued"
    report["full_book_verified"] = False

    outdir = os.path.join(args.out, "books", slug(meta.title))
    os.makedirs(outdir, exist_ok=True)

    with open(os.path.join(outdir, "chapters.jsonl"), "w", encoding="utf-8") as f:
        for ch in chapters:
            f.write(json.dumps(ch, ensure_ascii=False) + "\n")

    with open(os.path.join(outdir, "segments.jsonl"), "w", encoding="utf-8") as f:
        for s in segs:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")

    with open(os.path.join(outdir, "blocks.jsonl"), "w", encoding="utf-8") as f:
        for b in blocks:
            f.write(json.dumps(b, ensure_ascii=False) + "\n")

    with open(os.path.join(outdir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump({"title": meta.title, "author": meta.author, "status": meta.status,
                   "url": meta.url, "intro": meta.intro, "pages": len(meta.page_urls),
                   "report": report}, f, ensure_ascii=False, indent=2)

    xlsx = os.path.join(outdir, f"{slug(meta.title)}.xlsx")
    export(xlsx, meta, chapters, segs, blocks, report)

    el = time.time() - t0
    print("\n" + "=" * 62)
    print(f"  {meta.title}  —  {meta.author}  [{meta.status}]")
    print("=" * 62)
    print(f"  trang đọc      : {len(meta.page_urls)}")
    print(f"  request/cache  : {fetcher.n_requests} / {fetcher.n_cache}")
    print(f"  chương         : {len(chapters)}   (num cuối: {report.get('last_chapter_num')})")
    print(f"  segment        : {len(segs)}")
    print(f"  block dịch     : {len(blocks)}")
    print(f"  tổng chữ Hán   : {report.get('total_chars'):,}")
    print(f"  CJK ratio      : {report.get('cjk_ratio')}   PUA: {report.get('pua_total')}")
    print(f"  median/chương  : {report.get('median_chapter_len')}")
    print(f"  thời gian      : {el:.0f}s")
    print(f"  lỗi            : {len(report['errors'])}  cảnh báo: {len(report['warnings'])}")
    for e in report["errors"][:10]:
        print(f"    ✗ {e}")
    for w in report["warnings"][:10]:
        print(f"    ! {w}")
    print(f"\n  → {xlsx}")
    print(f"  → {outdir}/segments.jsonl")
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
