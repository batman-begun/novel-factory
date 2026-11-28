"""Reviewable exports: original text, raw, audited revisions and explicit coverage."""

from __future__ import annotations

import json
import os
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from .core import Glossary, Invalid, canonical
from .store import Store

FORMATS = {"jsonl", "xlsx", "txt", "docx"}


def export_run(
    store: Store, run_id: str, path: str | Path, *, allow_partial=False, tts=False
):
    run = store.run(run_id)
    book = store.book(run["book_id"])
    revisions = {r["unit_id"]: r for r in store.revisions(run_id)}
    complete = len(revisions) == len(run["targets"]) and all(
        t["id"] in revisions for t in run["targets"]
    )
    unresolved = sum(bool(r.get("unresolved")) for r in revisions.values())
    partial = not complete or bool(run["partial"])
    unfinished = any(t["state"] not in {"done", "split"} for t in store.task_records(run_id))
    draft = partial or bool(unresolved) or unfinished or run["state"] != "completed"
    if draft and not allow_partial:
        raise Invalid(
            "Export has missing/source-partial/unresolved or unfinished work; explicitly allow partial/draft"
        )
    destination = Path(path)
    fmt = destination.suffix.lstrip(".").lower()
    if fmt not in FORMATS:
        raise Invalid("Export format must be jsonl, xlsx, txt or docx")
    glossary = Glossary(run["glossary"])
    rows = []
    for target in run["targets"]:
        rev = revisions.get(target["id"])
        paras = rev["paragraphs"] if rev else []
        if tts:
            paras = [glossary.apply(p, "export")[0] for p in paras]
        rows.append(
            {
                "unit_id": target["id"],
                "base_id": target["base_id"],
                "chapter": target["chapter"],
                "kind": target["kind"],
                "source": target["paragraphs"],
                "spans": target["spans"],
                "raw": (
                    rev.get("raw_paragraphs", rev.get("base_paragraphs", []))
                    if rev
                    else []
                ),
                "vi": paras,
                "stage": rev["stage"] if rev else "missing",
                "flags": rev.get("flags", []) if rev else ["MISSING"],
                "unresolved": rev.get("unresolved", []) if rev else [],
                "corrections": rev.get("corrections", []) if rev else [],
                "revision_id": rev["id"] if rev else None,
                "parent_revision": rev.get("parent_revision") if rev else None,
                "source_hash": target["source_hash"],
                "locked": rev.get("locked", False) if rev else False,
            }
        )
    manifest = {
        "run_id": run_id,
        "book_snapshot": book["id"],
        "source_revision": book["revision"],
        "title": book["title"],
        "stage": run["stage"],
        "parent_run_id": run["parent_id"],
        "partial": partial,
        "draft": draft,
        "unfinished_work": unfinished,
        "unresolved_units": unresolved,
        "target_count": len(run["targets"]),
        "result_count": len(revisions),
        "human_approved": False,
        "tts_variant": tts,
        "source_quality": book["quality"],
        "execution_state": run["state"],
    }
    # A missing target must be visible in a readable partial export; never concatenate across the gap.
    lines = [
        book["title"],
        f"[{run['stage']} | {'PARTIAL / DRAFT' if draft else 'MACHINE OUTPUT — NOT HUMAN APPROVED'}]",
        "",
    ]
    previous_segment = None
    for row in rows:
        if not row["vi"]:
            lines.extend([f"[CHƯA CÓ BẢN DỊCH: {row['unit_id']}]", ""])
            previous_segment = None
            continue
        if row["kind"] == "title":
            lines.extend(["", " ".join(row["vi"]), ""])
            previous_segment = None
            continue
        for i, text in enumerate(row["vi"]):
            span = row["spans"][i]
            identity = span.get("segment_id")
            if (
                previous_segment
                and identity == previous_segment[0]
                and span["start"] == previous_segment[1]
            ):
                lines[-1] += " " + text
            else:
                lines.append(text)
            previous_segment = (identity, span["end"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=destination.stem + "-", suffix=destination.suffix, dir=destination.parent
    )
    os.close(fd)
    try:
        if fmt == "jsonl":
            Path(tmp).write_text(
                canonical({"manifest": manifest})
                + "\n"
                + "".join(canonical(r) + "\n" for r in rows),
                encoding="utf-8",
            )
        elif fmt == "txt":
            Path(tmp).write_text("\n".join(lines) + "\n", encoding="utf-8")
        elif fmt == "docx":
            ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            document = (
                f'<w:document xmlns:w="{ns}"><w:body>'
                + "".join(
                    '<w:p><w:r><w:t xml:space="preserve">'
                    + escape(line).replace("\t", "</w:t><w:tab/><w:t xml:space=\"preserve\">").replace("\n", "</w:t><w:br/><w:t xml:space=\"preserve\">")
                    + "</w:t></w:r></w:p>"
                    for line in lines
                )
                + "<w:sectPr/></w:body></w:document>"
            )
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(
                    "[Content_Types].xml",
                    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
                )
                z.writestr(
                    "_rels/.rels",
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
                )
                z.writestr("word/document.xml", document)
        else:
            wb = Workbook()
            ws = wb.active
            ws.title = "review"
            headers = [
                "unit_id",
                "chapter",
                "kind",
                "source_zh",
                "raw_model_or_before_audit",
                "current_vi",
                "stage",
                "flags",
                "unresolved",
                "revision_id",
                "locked",
            ]
            ws.append(headers)
            for row in rows:
                values = [
                    row["unit_id"],
                    row["chapter"],
                    row["kind"],
                    "\n".join(row["source"]),
                    "\n".join(row["raw"]),
                    (
                        "\n".join(row["vi"])
                        if run["stage"] == "audit"
                        else "\n".join(row["vi"])
                    ),
                    row["stage"],
                    ",".join(row["flags"]),
                    "; ".join(row["unresolved"]),
                    row["revision_id"],
                    row["locked"],
                ]
                for value in values:
                    if isinstance(value, str) and len(value) > 32767:
                        raise Invalid("Excel cell exceeds limit; export JSONL instead")
                ws.append(values)
                for cell in ws[ws.max_row]:
                    if isinstance(cell.value, str):
                        cell.data_type = (
                            "s"  # Source must never execute Excel formulas.
                        )
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
            ws.freeze_panes = "D2"
            ws.auto_filter.ref = ws.dimensions
            for c in ws[1]:
                c.font = Font(bold=True, color="FFFFFF")
                c.fill = PatternFill("solid", fgColor="1F2937")
            for key in ["D", "E", "F"]:
                ws.column_dimensions[key].width = 65
            meta = wb.create_sheet("manifest")
            meta.append(["key", "value"])
            for k, v in manifest.items():
                meta.append([k, canonical(v)])
                meta.cell(meta.max_row, 2).data_type = "s"
            changes = wb.create_sheet("changes")
            changes.append(["unit_id", "correction_json"])
            for row in rows:
                for patch in row["corrections"]:
                    text = canonical(patch)
                    if len(text) > 32767:
                        raise Invalid(
                            "Correction exceeds Excel cell limit; export JSONL"
                        )
                    changes.append([row["unit_id"], text])
                    for c in changes[changes.max_row]:
                        c.data_type = "s"
            wb.save(tmp)
            wb.close()
        os.replace(tmp, destination)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return manifest
