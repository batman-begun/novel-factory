"""Immutable sources, bounded chunks, deterministic glossary and story context."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


class Invalid(ValueError):
    """Input cannot be used without changing its meaning or losing alignment."""


class GlossaryError(Invalid):
    """Deterministic configuration failure; another generation cannot repair it."""


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def estimated_tokens(text: str) -> int:
    """Conservative planning heuristic, NOT a provider tokenizer or quota meter."""
    return max(1, len(text.encode("utf-8")))


def read_jsonl(path: Path) -> list[dict]:
    result = []
    with path.open(encoding="utf-8-sig") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except (ValueError, TypeError) as exc:
                raise Invalid(f"{path.name}:{line_no}: invalid JSON") from exc
            if not isinstance(value, dict):
                raise Invalid(f"{path.name}:{line_no}: expected object")
            result.append(value)
    return result


def source_snapshot(directory: str | Path) -> dict:
    """Read existing crawl artifacts without mutating them; verify every mapping."""
    root = Path(directory).resolve()
    blocks = read_jsonl(root / "blocks.jsonl")
    segments = read_jsonl(root / "segments.jsonl")
    chapters = read_jsonl(root / "chapters.jsonl")
    if not blocks or not segments or not chapters:
        raise Invalid("Source has no blocks, paragraphs or chapters")
    by_seg, by_ch = {}, {}
    for ch in chapters:
        idx = ch.get("idx")
        if (
            type(idx) is not int
            or idx < 1
            or idx in by_ch
            or not isinstance(ch.get("title"), str)
        ):
            raise Invalid("Invalid/duplicate chapter identity")
        if by_ch and idx <= max(by_ch):
            raise Invalid("Source chapters must be ordered by chapter index")
        by_ch[idx] = ch
    for seg in segments:
        sid = seg.get("seg_id")
        if (
            not isinstance(sid, str)
            or not sid
            or sid in by_seg
            or not isinstance(seg.get("zh"), str)
        ):
            raise Invalid("Invalid/duplicate source paragraph")
        by_seg[sid] = seg
    units, seen_blocks, used_segments, emitted_chapters = [], set(), [], set()
    last_ch = None
    for block in blocks:
        bid, chapter = block.get("block_id"), block.get("chapter_idx")
        if (
            not isinstance(bid, str)
            or not bid
            or bid in seen_blocks
            or type(chapter) is not int
            or chapter not in by_ch
        ):
            raise Invalid("Invalid/duplicate source block")
        if last_ch is not None and chapter != last_ch and chapter in emitted_chapters:
            raise Invalid("Chapter blocks must be contiguous")
        if last_ch is not None and chapter < last_ch:
            raise Invalid("Source blocks must be ordered by chapter index")
        seen_blocks.add(bid)
        if chapter not in emitted_chapters:
            emitted_chapters.add(chapter)
            title = by_ch[chapter]["title"]
            if title.strip():
                units.append(
                    dict(
                        id=f"@title:{chapter}",
                        base_id=f"@title:{chapter}",
                        chapter=chapter,
                        kind="title",
                        paragraphs=[title],
                        spans=[],
                    )
                )
        ids = block.get("seg_ids")
        if not isinstance(ids, list) or not ids or any(x not in by_seg for x in ids):
            raise Invalid(f"{bid}: invalid seg_ids")
        selected = [by_seg[x] for x in ids]
        if any(s.get("chapter_idx") != chapter for s in selected):
            raise Invalid(f"{bid}: paragraph belongs to a different chapter")
        paragraphs = [s["zh"] for s in selected]
        if any(not p.strip() for p in paragraphs):
            raise Invalid(f"{bid}: blank paragraph")
        if "\n".join(paragraphs) != block.get("zh"):
            raise Invalid(f"{bid}: block text differs from paragraph source")
        units.append(
            dict(
                id=bid,
                base_id=bid,
                chapter=chapter,
                kind="body",
                paragraphs=paragraphs,
                spans=[
                    dict(segment_id=s["seg_id"], start=0, end=len(s["zh"]))
                    for s in selected
                ],
            )
        )
        used_segments.extend(ids)
        last_ch = chapter
    if used_segments != [s["seg_id"] for s in segments]:
        raise Invalid(
            "Paragraphs missing, duplicated, reordered or not mapped to blocks"
        )
    if list(emitted_chapters) and set(by_ch) != emitted_chapters:
        raise Invalid("Source has chapters without body blocks")
    for ch in chapters:
        actual = [s["zh"] for s in segments if s.get("chapter_idx") == ch["idx"]]
        if actual != ch.get("paras"):
            raise Invalid(f"Chapter {ch['idx']}: source paragraph mismatch")
    qa_path = root / "qa.json"
    qa = json.loads(qa_path.read_text(encoding="utf-8")) if qa_path.exists() else None
    if qa is not None and not isinstance(qa, dict):
        raise Invalid("qa.json must be an object")
    receipt = qa or {}
    for key in ("errors", "warnings"):
        value = receipt.get(key, [])
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise Invalid(f"qa.json {key} must be a list of strings")
    completeness = receipt.get("completeness", "unreported")
    verified = receipt.get("full_book_verified", False)
    if not isinstance(completeness, str) or type(verified) is not bool:
        raise Invalid("Invalid source completeness receipt")
    # No QA receipt is unknown, not evidence that the crawler verified the source.
    quality = {
        "status": (
            "errors" if receipt.get("errors") or completeness == "incomplete"
            else "unknown" if qa is None or completeness == "unknown" else "checked"
        ),
        "errors": (qa or {}).get("errors", []),
        "warnings": (qa or {}).get("warnings", []),
        "completeness": completeness,
        "full_book_verified": verified,
    }
    title = (qa or {}).get("book") or root.name
    if not isinstance(title, str):
        raise Invalid("Source book title must be a string")
    payload = {"title": title, "units": units, "quality": quality}
    revision = digest(payload)
    book_id = digest(str(root))[:24]
    return dict(
        id=digest([book_id, revision])[:32],
        book_id=book_id,
        revision=revision,
        title=title,
        origin=str(root),
        units=units,
        quality=quality,
    )


@dataclass(frozen=True)
class Settings:
    source_chars: int = 2400
    unit_chars: int = 1000
    input_budget: int = 24000
    output_budget: int = 8192
    context_budget: int = 2200
    neighbor_chars: int = 350
    max_attempts: int = 3
    max_delta: int = 8
    max_review_expansion: int = 0

    def __post_init__(self):
        limits = {
            "source_chars": (100, 20000),
            "unit_chars": (50, 10000),
            "input_budget": (1024, 200000),
            "output_budget": (256, 32768),
            "context_budget": (0, 16000),
            "neighbor_chars": (0, 3000),
            "max_attempts": (1, 5),
            "max_delta": (0, 20),
            "max_review_expansion": (0, 0),
        }
        for name, (low, high) in limits.items():
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise Invalid(f"{name}: expected integer {low}..{high}")
        if self.unit_chars > self.source_chars:
            raise Invalid("unit_chars cannot exceed source_chars")

    def as_dict(self):
        return asdict(self)


def _pieces(text: str, size: int) -> list[tuple[int, int]]:
    """Lossless offsets: prefer punctuation, otherwise explicit character boundary."""
    result, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            matches = list(re.finditer(r"[。！？!?；;…]\s*", text[start:end]))
            if matches and matches[-1].end() >= size // 2:
                end = start + matches[-1].end()
        if not text[end:].strip():
            end = len(text)
        result.append((start, end))
        start = end
    return result


def work_units(units: list[dict], settings: Settings) -> list[dict]:
    result = []
    for unit in units:
        pieces = []
        for i, para in enumerate(unit["paragraphs"]):
            for start, end in _pieces(para, settings.unit_chars):
                span = (
                    {**unit["spans"][i], "start": start, "end": end}
                    if unit["spans"]
                    else {"title": unit["base_id"], "start": start, "end": end}
                )
                pieces.append((para[start:end], span))
        groups, current, count = [], [], 0
        for piece in pieces:
            if current and count + len(piece[0]) > settings.unit_chars:
                groups.append(current)
                current, count = [], 0
            current.append(piece)
            count += len(piece[0])
        if current:
            groups.append(current)
        for index, group in enumerate(groups):
            target = {
                **unit,
                "id": unit["id"] if len(groups) == 1 else f"{unit['id']}~{index+1:04d}",
                "paragraphs": [p for p, _ in group],
                "spans": [s for _, s in group],
            }
            target["ordinal"] = len(result)
            target["source_hash"] = digest(target["paragraphs"])
            result.append(target)
    if len({u["id"] for u in result}) != len(result):
        raise Invalid("Source/sub-unit IDs collide")
    return result


def chunk_units(units: list[dict], settings: Settings) -> list[list[dict]]:
    groups, current, chars = [], [], 0
    for unit in units:
        size = sum(map(len, unit["paragraphs"]))
        if current and (
            current[-1]["chapter"] != unit["chapter"]
            or chars + size > settings.source_chars
        ):
            groups.append(current)
            current, chars = [], 0
        current.append(unit)
        chars += size
    if current:
        groups.append(current)
    return groups


class Glossary:
    """One-pass matching over original input: longest match, explicit priority."""

    def __init__(self, rules: list[dict] | None = None):
        if rules is not None and (not isinstance(rules, list) or any(not isinstance(r, dict) for r in rules)):
            raise Invalid("Glossary must be a list of rule objects")
        self.rules = [dict(r) for r in (rules or [])]
        self.version = digest(self.rules)
        self.compiled = []
        ids = set()
        for r in self.rules:
            if set(r) - {
                "id",
                "pattern",
                "replacement",
                "stage",
                "regex",
                "priority",
                "ignore_case",
            }:
                raise Invalid("Unknown glossary rule field")
            if not isinstance(r.get("id"), str) or not r["id"] or r["id"] in ids:
                raise Invalid("Glossary requires unique rule IDs")
            ids.add(r["id"])
            if r.get("stage", "translation") not in {"translation", "export"}:
                raise Invalid("Invalid glossary stage")
            if type(r.get("priority", 0)) is not int:
                raise Invalid("Glossary priority must be an integer")
            if any(type(r.get(k, False)) is not bool for k in ("regex", "ignore_case")):
                raise Invalid("Glossary regex/ignore_case must be booleans")
            pattern, replacement = r.get("pattern"), r.get("replacement")
            if (
                not isinstance(pattern, str)
                or not pattern
                or len(pattern) > 1000
                or not isinstance(replacement, str)
            ):
                raise Invalid("Invalid glossary pattern/replacement")
            if len(replacement) > 4000:
                raise Invalid("Glossary replacement too long")
            try:
                rx = re.compile(
                    pattern if r.get("regex") else re.escape(pattern),
                    re.IGNORECASE if r.get("ignore_case") else 0,
                )
                if r.get("regex"):
                    rx.sub(replacement, "")  # Validates group references even without a match.
            except (re.error, IndexError) as exc:
                raise Invalid(f"Invalid regex: {r['id']}") from exc
            if rx.search(""):
                raise Invalid("Empty-match glossary regex is not supported")
            self.compiled.append((r, rx))

    def _once(self, text: str, stage: str):
        matches = []
        for rule, rx in self.compiled:
            if rule.get("stage", "translation") != stage:
                continue
            for match in rx.finditer(text):
                if match.start() == match.end():
                    raise GlossaryError(f"Zero-width glossary match: {rule['id']}")
                try:
                    replacement = (
                        match.expand(rule["replacement"])
                        if rule.get("regex")
                        else rule["replacement"]
                    )
                except re.error as exc:
                    raise GlossaryError(f"Invalid replacement: {rule['id']}") from exc
                matches.append(
                    (
                        match.start(),
                        match.end(),
                        -int(rule.get("priority", 0)),
                        rule["id"],
                        replacement,
                    )
                )
        matches.sort(key=lambda m: (m[0], -(m[1] - m[0]), m[2], m[3]))
        out, changes, cursor = [], [], 0
        for start, end, _, rid, replacement in matches:
            if start < cursor:
                continue
            before = text[start:end]
            out.append(text[cursor:start])
            out.append(replacement)
            if before != replacement:
                changes.append(
                    dict(
                        rule_id=rid,
                        start=start,
                        end=end,
                        before=before,
                        after=replacement,
                    )
                )
            cursor = end
        out.append(text[cursor:])
        return "".join(out), changes

    def apply(self, text: str, stage="translation"):
        output, changes = self._once(text, stage)
        again, _ = self._once(output, stage)
        if again != output:
            raise GlossaryError(
                "Glossary rules are not idempotent on this text; review conflicting rules"
            )
        return output, changes


def select_context(
    entries: list[dict], targets: list[dict], neighbors: str, budget: int
) -> list[dict]:
    text = "\n".join(p for t in targets for p in t["paragraphs"]) + neighbors
    start = min(t["ordinal"] for t in targets)
    candidates = []
    for entry in entries:
        if entry.get("status") not in {"confirmed", "provisional"}:
            continue
        if entry.get("valid_from", 0) > start or (
            entry.get("valid_to") is not None and entry["valid_to"] < start
        ):
            continue
        if not any(alias in text for alias in entry.get("aliases", [])):
            continue
        candidates.append(entry)
    candidates.sort(
        key=lambda e: (e["status"] != "confirmed", -e.get("valid_from", 0), e["key"])
    )
    selected, used, seen = [], 0, set()
    for entry in candidates:
        if entry["key"] in seen:
            continue
        seen.add(entry["key"])
        item = {
            k: entry[k]
            for k in [
                "key",
                "kind",
                "aliases",
                "value",
                "status",
                "valid_from",
                "evidence",
            ]
            if k in entry
        }
        size = estimated_tokens(canonical(item))
        if used + size <= budget:
            selected.append(item)
            used += size
    return selected


def validate_deltas(
    deltas: Any, targets: list[dict], max_delta: int
) -> tuple[list[dict], list[dict]]:
    """Validate evidence anchoring only; never certify the semantic claim."""
    if not isinstance(deltas, list) or len(deltas) > max_delta:
        return [], [{"reason": "Invalid/excessive context_delta"}]
    accepted, rejected = [], []
    by_id = {t["id"]: t for t in targets}
    for delta in deltas:
        try:
            if not isinstance(delta, dict):
                raise Invalid("delta must be an object")
            if (
                not isinstance(delta.get("key"), str)
                or not 0 < len(delta["key"]) <= 120
            ):
                raise Invalid("invalid key")
            if not isinstance(delta.get("kind"), str) or delta["kind"] not in {"entity", "term", "relationship", "scene"}:
                raise Invalid("invalid kind")
            value, aliases, evidence = (
                delta.get("value"),
                delta.get("aliases"),
                delta.get("evidence"),
            )
            if not isinstance(value, str) or not 0 < len(value) <= 500:
                raise Invalid("invalid value")
            if (
                not isinstance(aliases, list)
                or not 0 < len(aliases) <= 12
                or any(not isinstance(x, str) or not x or len(x) > 100 for x in aliases)
            ):
                raise Invalid("invalid aliases")
            if not isinstance(evidence, dict) or not isinstance(evidence.get("unit_id"), str) or evidence["unit_id"] not in by_id:
                raise Invalid("evidence outside current target")
            target = by_id[evidence["unit_id"]]
            quote = evidence.get("quote")
            if (
                not isinstance(quote, str)
                or not quote
                or quote not in "\n".join(target["paragraphs"])
            ):
                raise Invalid("quote not in source")
            if not any(a in "\n".join(target["paragraphs"]) for a in aliases):
                raise Invalid("no alias in source")
            accepted.append(
                dict(
                    key=delta["key"],
                    kind=delta["kind"],
                    aliases=aliases,
                    value=value,
                    evidence=evidence,
                    status="provisional",
                    valid_from=target["ordinal"],
                )
            )
        except Invalid as exc:
            rejected.append({"reason": str(exc)})
    return accepted, rejected
