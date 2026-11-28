"""L3 — clean + split chương + segment."""
from __future__ import annotations
import hashlib
import re

CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}

CHAPTER_RE = re.compile(r"^第([0-9０-９零〇一二三四五六七八九十百千万两]{1,8})([章节回])\s*(.*)$")
STAR_CHAPTER_RE = re.compile(r"^[☆★]\s*[、.．]\s*([0-9０-９]{1,4})\s*(.*)$")
EXTRA_RE = re.compile(r"^(番外|楔子|序章|后记|尾声|大结局)(?=$|[\s:：、（(0-9０-９一二三四五六七八九十])")
VOLUME_RE = re.compile(r"^第[0-9０-９零〇一二三四五六七八九十百千万两]{1,8}卷")

AUTHOR_NOTE_RE = re.compile(
    r"^【?\s*(作者有话说|作者有话要说|作者的话|作者感言|作者碎碎念|小剧场|作者留言)\s*】?")

NOISE = [
    re.compile(p) for p in [
        r"^传送门",
        r"^请记住本站|^记住本站|^一秒记住|^天才一秒",
        r"^手机用户请|^手机阅读|^加入书签|^无弹窗",
        r"^本章未完|^（本章完）$|^\(本章完\)$",
        r"^最新网址|^百度搜索|^搜索.*最新章节",
        r"^52书库",
        r"^本站所有小说为转载作品",
        r"^(https?://|www\.)\S+$",
        # spam chèn trong nội dung (gặp thật ở shuhaige.tw / biquge365)
        r"^(?:如果此书|若本书|本书若).{0,60}(?:侵犯|版权)|^DMCA\b|^请点击访问作者",
        r"^(?:《[^》]{1,120}》)?无错的章节将(?:继续|持续)|^将第一时间更新",
        r"^(?:请大家收藏|请收藏本站|收藏本站)",
        r"^(?:更新速度全网最快|站内无任何广告|无弹窗更新)",
        r"^本章未完.{0,6}点击下一页|^点击.{0,4}下一页继续阅读",
        r"^喜欢.{0,20}请大家收藏",
        r"^一秒记住|^记住本书|^笔趣阁",
        r"^(上一章|下一章|章节目录|返回目录|保存书签|加入书签|添加书签|投推荐票|报错)$",
        r"^(上一页|下一页|返回列表|目录)$",
        # metadata lặp ở đầu mỗi chương (biquge365: "小保姆【h】作者:haha")
        r"^.{0,30}?作\s*者[:：].{0,20}$",
    ]
]

ZW = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff\u00ad"), None)


def cn2int(s: str) -> int | None:
    """'一千二百' -> 1200, '12' -> 12, '两' -> 2."""
    s = s.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if s.isdigit():
        return int(s)
    if s and all(ch in CN_DIGITS for ch in s):
        return int("".join(str(CN_DIGITS[ch]) for ch in s))
    total, section, number = 0, 0, 0
    for ch in s:
        if ch in CN_DIGITS:
            number = CN_DIGITS[ch]
        elif ch in CN_UNITS:
            unit = CN_UNITS[ch]
            if unit == 10000:
                section = (section + number) * unit
                total += section
                section = 0
            else:
                section += (number or 1) * unit
            number = 0
        else:
            return None
    return total + section + number


def clean_para(p: str) -> str:
    p = p.translate(ZW)
    p = p.replace("\u00a0", " ").replace("\r", "")
    p = re.sub(r"[ \t]+", " ", p)
    p = re.sub(r"\n+", " ", p)
    return p.strip()


def is_noise(p: str) -> bool:
    return any(rx.search(p) for rx in NOISE)


def split_author_note(paras: list[str]) -> tuple[list[str], str]:
    """Cắt '【作者有话说】' + mọi thứ sau nó ra khỏi thân chương.

    Lý do: đây là nhiễu lớn nhất cho dịch máy — tác giả hay viết câu cụt,
    meme, cảm thán ('燃尽了', '打脸打脸都给我打脸'). Vừa làm sai lệch
    thống kê độ dài, vừa khiến MT dịch rác.
    """
    for i, p in enumerate(paras):
        if AUTHOR_NOTE_RE.match(p):
            return paras[:i], "\n".join(paras[i:])
    return paras, ""


def split_chapters(paras: list[str], sources: list[str] | None = None) -> list[dict]:
    """Gộp toàn bộ paragraph rồi mới split (chương có thể vắt qua nhiều trang)."""
    # Some mirrors paginate a book into 第N节 while retaining real ☆、NN titles.
    # Prefer the embedded chapter boundaries; page labels are not chapters.
    embedded = any(STAR_CHAPTER_RE.match(clean_para(p)) for p in paras)
    chapters: list[dict] = []
    cur = None
    skipped_preface = 0
    for position, raw in enumerate(paras):
        source = sources[position] if sources and position < len(sources) else ""
        p = clean_para(raw)
        if not p:
            continue
        if embedded and re.match(r"^第[0-9０-９]+节(?:[（(].*页[)）])?$", p):
            continue
        star = STAR_CHAPTER_RE.match(p)
        m = CHAPTER_RE.match(p) or star
        if m:
            num = cn2int(m.group(1))
            # tiêu đề lặp lại vì chương bị chia trang (第1节（第2页）) → coi là
            # phần tiếp của chương hiện tại, KHÔNG tạo chương mới.
            if cur is not None and num is not None and num == cur.get("num"):
                continue
            title = re.sub(r"[（(]第\s*\d+\s*页[)）]", "", p).strip() or p
            cur = {"idx": len(chapters) + 1, "num": num, "unit": "章" if star else m.group(2),
                   "title": title, "paras": [], "para_sources": []}
            chapters.append(cur)
            continue
        if VOLUME_RE.match(p) and len(p) < 40:
            continue          # "第一卷 风起" là heading cấu trúc, không phải truyện
        if EXTRA_RE.match(p) and len(p) < 40:
            cur = {"idx": len(chapters) + 1, "num": None, "unit": "番外",
                   "title": p, "paras": [], "para_sources": []}
            chapters.append(cur)
            continue
        if cur is None:
            skipped_preface += 1
            continue          # 简介 / 专题 / tips trước chương 1
        if is_noise(p):
            continue
        cur["paras"].append(p)
        cur["para_sources"].append(source)

    for ch in chapters:
        ch["paras"], ch["note"] = split_author_note(ch["paras"])
        ch["para_sources"] = ch["para_sources"][:len(ch["paras"])]
        ch["source_urls"] = list(dict.fromkeys(u for u in ch["para_sources"] if u))
        ch["src"] = "\n".join(ch["source_urls"])
    return chapters


def seg_id(book_no: int, ch: int, para: int) -> str:
    return f"b{book_no:04d}-c{ch:04d}-p{para:03d}"


def short_hash(s: str) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:8]


def cjk_stats(s: str) -> dict:
    n = len(s)
    cjk = sum(1 for c in s if "\u4e00" <= c <= "\u9fff")
    pua = sum(1 for c in s if 0xE000 <= ord(c) <= 0xF8FF)
    return {"chars": n, "cjk": cjk,
            "cjk_ratio": round(cjk / n, 4) if n else 0.0, "pua": pua}


def count_sentences(s: str) -> int:
    # không split bên trong 「」lồng nhau quá phức tạp — đủ cho QA
    return len([x for x in re.split(r"(?<=[。！？…])", s) if x.strip()])


def build_blocks(segs: list[dict], target: int = 220, max_paras: int = 8) -> list[dict]:
    """Gộp paragraph ngắn thành block ~220 chữ = đơn vị dịch thật.

    Đo trên nguồn thật: median paragraph = 33 chữ, 74% < 50 chữ.
    Dịch từng paragraph = dịch từng câu → mất đại từ hồi chỉ, văn rời rạc.
    Không bao giờ gộp qua ranh giới chương.
    """
    blocks: list[dict] = []
    buf: list[dict] = []

    def flush():
        if not buf:
            return
        k = len(blocks) + 1
        bid = f"b{buf[0]['seg_id'][1:5]}-c{buf[0]['chapter_idx']:04d}-k{k:03d}"
        blocks.append({
            "block_id": bid,
            "chapter_idx": buf[0]["chapter_idx"],
            "chapter_title": buf[0]["chapter_title"],
            "first_seg_id": buf[0]["seg_id"],
            "last_seg_id": buf[-1]["seg_id"],
            "n_paras": len(buf),
            "zh": "\n".join(s["zh"] for s in buf),
            "seg_ids": [s["seg_id"] for s in buf],
            "source_urls": list(dict.fromkeys(s.get("src", "") for s in buf if s.get("src"))),
        })
        for s in buf:
            s["block_id"] = bid
        buf.clear()

    prev_ch = None
    for s in segs:
        if prev_ch is not None and s["chapter_idx"] != prev_ch:
            flush()
        prev_ch = s["chapter_idx"]
        buf.append(s)
        if sum(x["zh_len"] for x in buf) >= target or len(buf) >= max_paras:
            flush()
    flush()
    return blocks


def build_segments(chapters: list[dict], book_no: int) -> list[dict]:
    segs = []
    for ch in chapters:
        for i, p in enumerate(ch["paras"], 1):
            st = cjk_stats(p)
            segs.append({
                "seg_id": seg_id(book_no, ch["idx"], i),
                "chapter_idx": ch["idx"],
                "chapter_title": ch["title"],
                "para_idx": i,
                "sent_idx": 0,
                "unit": "para",
                "zh": p,
                "zh_len": st["chars"],
                "zh_hash": short_hash(p),
                "sent_n": count_sentences(p),
                "src": ch.get("para_sources", [""] * len(ch["paras"]))[i - 1],
            })
    return segs
