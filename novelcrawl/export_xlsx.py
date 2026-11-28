"""L7 — export XLSX.

Hai bề mặt, đừng lẫn:
  blocks   = ĐƠN VỊ DỊCH  (gộp paragraph ngắn, ~220 chữ)  ← sửa cột vi/status
  segments = ĐƠN VỊ ĐỐI SOÁT (paragraph gốc, read-only)    ← QA, reconcile
"""
from __future__ import annotations
import os

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

BLOCK_COLS = [
    ("block_id", 17), ("chapter_idx", 11), ("chapter_title", 30), ("n_paras", 8),
    ("zh_len", 7), ("zh", 92), ("vi", 92), ("vi_len", 7), ("ratio", 7),
    ("status", 10), ("mt_model", 12), ("glossary_hits", 24),
    ("qa_flags", 18), ("notes", 20), ("seg_range", 22),
]

SEG_COLS = [
    ("seg_id", 17), ("block_id", 17), ("chapter_idx", 11), ("chapter_title", 30),
    ("para_idx", 8), ("zh", 95), ("zh_len", 7), ("zh_hash", 10), ("src", 11),
    ("confidence", 10), ("qa_flags", 18), ("notes", 18),
]

HDR_FILL = PatternFill("solid", fgColor="1F2937")
HDR_FONT = Font(color="FFFFFF", bold=True, size=10)
WARN_FILL = PatternFill("solid", fgColor="FEE2E2")
DONE_FILL = PatternFill("solid", fgColor="DCFCE7")
COL = {name: get_column_letter(i) for i, (name, _) in enumerate(SEG_COLS, 1)}
BCOL = {name: get_column_letter(i) for i, (name, _) in enumerate(BLOCK_COLS, 1)}


def _header(ws, cols, freeze="A2"):
    for i, (name, width) in enumerate(cols, 1):
        c = ws.cell(row=1, column=i, value=name)
        c.fill, c.font = HDR_FILL, HDR_FONT
        c.alignment = Alignment(vertical="center")
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = freeze
    ws.sheet_view.zoomScale = 90


def export(path: str, meta, chapters, segs, blocks, report) -> str:
    # openpyxl silently clips long cell values. Keep JSONL intact and fail
    # explicitly instead of producing a workbook that appears lossless.
    strings = [meta.title, meta.author, meta.status, meta.url]
    strings.extend(s["zh"] for s in segs)
    strings.extend(b["zh"] for b in blocks)
    strings.extend(ch.get(k, "") for ch in chapters for k in ("title", "note", "src"))
    if any(isinstance(value, str) and len(value) > 32767 for value in strings):
        raise ValueError("XLSX_CELL_LIMIT: text vượt 32767 ký tự/cell; bản đầy đủ vẫn nằm trong JSONL")
    wb = Workbook()
    nseg = len(segs)
    nblk = len(blocks)

    # ---------- blocks: nơi dịch ----------
    wb0 = wb.active
    wb0.title = "blocks"
    _header(wb0, BLOCK_COLS)
    for r, b in enumerate(blocks, start=2):
        row = {
            "block_id": b["block_id"], "chapter_idx": b["chapter_idx"],
            "chapter_title": b["chapter_title"], "n_paras": b["n_paras"],
            "zh_len": len(b["zh"]), "zh": b["zh"], "vi": None,
            "status": "todo", "mt_model": None, "glossary_hits": None,
            "qa_flags": None, "notes": None,
            "seg_range": f'{b["first_seg_id"]} … {b["last_seg_id"]}',
        }
        for i, (name, _) in enumerate(BLOCK_COLS, 1):
            cell = wb0.cell(row=r, column=i, value=row.get(name))
            if name in ("zh", "vi"):
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        v, z = BCOL["vi"], BCOL["zh_len"]
        wb0.cell(row=r, column=BLOCK_COLS.index(("vi_len", 7)) + 1,
                 value=f'=IF(${v}{r}="","",LEN(${v}{r}))')
        wb0.cell(row=r, column=BLOCK_COLS.index(("ratio", 7)) + 1,
                 value=f'=IF(OR(${v}{r}="",${z}{r}=0),"",ROUND(LEN(${v}{r})/${z}{r},2))')

    lastb = max(nblk + 1, 2)
    wb0.auto_filter.ref = f"A1:{get_column_letter(len(BLOCK_COLS))}{lastb}"
    dv = DataValidation(type="list", formula1='"todo,mt,edited,reviewed,locked"', allow_blank=True)
    wb0.add_data_validation(dv)
    s = BCOL["status"]
    dv.add(f"{s}2:{s}{lastb}")
    q = BCOL["qa_flags"]
    wb0.conditional_formatting.add(f"{q}2:{q}{lastb}", FormulaRule(formula=[f'${q}2<>""'], fill=WARN_FILL))
    wb0.conditional_formatting.add(f"{s}2:{s}{lastb}", FormulaRule(formula=[f'${s}2="reviewed"'], fill=DONE_FILL))

    # ---------- segments: nơi đối soát ----------
    ws = wb.create_sheet("segments")
    _header(ws, SEG_COLS)
    for r, sg in enumerate(segs, start=2):
        vals = [sg["seg_id"], sg.get("block_id", ""), sg["chapter_idx"],
                sg["chapter_title"], sg["para_idx"], sg["zh"], sg["zh_len"],
                sg["zh_hash"], sg.get("src") or meta.url, None, None, None]
        for i, v in enumerate(vals, 1):
            cell = ws.cell(row=r, column=i, value=v)
            if i == 6:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
    ws.auto_filter.ref = f"A1:{get_column_letter(len(SEG_COLS))}{max(nseg+1,2)}"

    # ---------- chapters ----------
    wc = wb.create_sheet("chapters")
    _header(wc, [("chapter_idx", 11), ("chapter_num", 11), ("title", 38),
                 ("zh_len", 9), ("seg_count", 10), ("block_count", 11),
                 ("src", 11), ("flags", 20), ("author_note", 55)])
    outliers = {idx for idx, _ in report.get("len_outliers", [])}
    blk_per_ch: dict[int, int] = {}
    for b in blocks:
        blk_per_ch[b["chapter_idx"]] = blk_per_ch.get(b["chapter_idx"], 0) + 1
    for r, ch in enumerate(chapters, start=2):
        flags = []
        if not ch["paras"]:
            flags.append("EMPTY")
        if ch["idx"] in outliers:
            flags.append("LEN_OUTLIER")
        if ch.get("note"):
            flags.append("NOTE_CUT")
        wc.cell(row=r, column=1, value=ch["idx"])
        wc.cell(row=r, column=2, value=ch.get("num"))
        wc.cell(row=r, column=3, value=ch["title"])
        wc.cell(row=r, column=4, value=sum(len(p) for p in ch["paras"]))
        wc.cell(row=r, column=5, value=len(ch["paras"]))
        wc.cell(row=r, column=6, value=blk_per_ch.get(ch["idx"], 0))
        wc.cell(row=r, column=7, value=ch.get("src") or meta.url)
        wc.cell(row=r, column=8, value=";".join(flags))
        nc = wc.cell(row=r, column=9, value=ch.get("note", ""))
        nc.alignment = Alignment(wrap_text=True, vertical="top")
    lastc = max(len(chapters) + 1, 2)
    wc.auto_filter.ref = f"A1:I{lastc}"
    wc.conditional_formatting.add(f"H2:H{lastc}", FormulaRule(formula=['$H2<>""'], fill=WARN_FILL))

    # ---------- glossary ----------
    wg = wb.create_sheet("glossary")
    _header(wg, [("zh", 14), ("vi", 20), ("loại", 10), ("variants", 22),
                 ("count", 7), ("first_chapter", 12), ("locked", 8), ("note", 34)])
    wg.cell(row=2, column=1, value="（mẫu）王爷")
    wg.cell(row=2, column=3, value="称谓")
    wg.cell(row=2, column=4, value="王爷/王爷们")
    wg.cell(row=2, column=8,
            value="← xoá dòng mẫu. locked=✓ thì segment chứa term phải dùng đúng rendering")

    # ---------- qa ----------
    wq = wb.create_sheet("qa")
    _header(wq, [("check", 26), ("value", 12), ("detail", 105)])
    r = 2
    for k in ("errors", "warnings"):
        for item in report.get(k, []):
            wq.cell(row=r, column=1, value=k[:-1].upper())
            wq.cell(row=r, column=2, value=1)
            wq.cell(row=r, column=3, value=item)
            r += 1
    for k, v in report.items():
        if k in ("errors", "warnings"):
            continue
        wq.cell(row=r, column=1, value=k)
        wq.cell(row=r, column=2, value=v if isinstance(v, (int, float)) else "")
        wq.cell(row=r, column=3, value="" if isinstance(v, (int, float)) else str(v))
        r += 1

    # ---------- readme ----------
    wr = wb.create_sheet("readme")
    wr.column_dimensions["A"].width = 116
    lines = [
        f"{meta.title} — {meta.author} [{meta.status}]",
        f"nguồn: {meta.url}",
        "",
        "HAI BỀ MẶT — ĐỪNG LẪN",
        "• blocks   = ĐƠN VỊ DỊCH. Gộp các paragraph ngắn (~220 chữ) để giữ mạch văn.",
        "             Chỉ sửa cột vi / status / mt_model / glossary_hits / notes.",
        "• segments = ĐƠN VỊ ĐỐI SOÁT. Paragraph gốc, READ-ONLY. Dùng để QA.",
        "",
        "VÌ SAO CÓ blocks",
        "Nguồn dùng <p> ở mức CÂU: median 33 chữ, 74% dưới 50 chữ. Dịch từng dòng",
        "như vậy thì mất đại từ hồi chỉ và văn sẽ rời rạc. blocks gộp 4–8 câu lại.",
        "",
        "QUY TẮC",
        "1. block_id / seg_id là khoá merge — KHÔNG ĐƯỢC ĐỔI.",
        "2. status: todo → mt (AI dịch) → edited (người sửa) → reviewed → locked.",
        "3. vi_len và ratio là công thức, đừng gõ tay. ratio kỳ vọng 1.3–2.0.",
        "4. Đừng merge cell, đừng chèn/xoá dòng.",
        "",
        "CỜ TRONG qa_flags",
        "STALE          = text gốc đã đổi sau re-crawl, bản dịch cũ được giữ",
        "CJK_LEFT       = bản dịch còn sót chữ Hán",
        "RATIO_HIGH/LOW = độ dài bất thường",
        "NAME_MISMATCH  = thuật ngữ đã lock nhưng vi không dùng đúng",
        "",
        f"Thống kê: {len(chapters)} chương · {nblk} block · {nseg} segment · "
        f"{report.get('total_chars')} chữ Hán",
    ]
    for i, line in enumerate(lines, start=1):
        c = wr.cell(row=i, column=1, value=line)
        if i <= 2:
            c.font = Font(bold=True, size=12)

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    # Source text and metadata are literal strings, including leading '='.
    # Only our two authored calculation columns contain executable formulas.
    formula_cols = {i for i, (name, _) in enumerate(BLOCK_COLS, 1)
                    if name in ("vi_len", "ratio")}
    for sheet in wb:
        for row in sheet:
            for cell in row:
                if cell.data_type == "f" and not (sheet is wb0 and cell.row >= 2
                                                  and cell.column in formula_cols):
                    cell.data_type = "s"
    wb.save(path)
    wb.close()
    return path
