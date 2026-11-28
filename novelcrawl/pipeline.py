"""Pipeline: discover → crawl (pause/resume được) → assemble → export."""
from __future__ import annotations
import json
import os
import re
import threading
import traceback
import tempfile
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urljoin, urlparse

import lxml.html as LH

from . import db as D
from .export_xlsx import export
from .fetch import Fetcher, CircuitOpen
from .sources import Config, Legado, Generic, fingerprint, get_adapter, Plan
from .text import (build_blocks, build_segments, split_chapters, CHAPTER_RE,
                   EXTRA_RE, STAR_CHAPTER_RE, clean_para, cn2int)
from .validate import validate

RUNNING: dict[str, threading.Thread] = {}
LOCK = threading.Lock()


def slug(s: str) -> str:
    s = re.sub(r"[^\w\-]+", "-", s or "book", flags=re.UNICODE)
    return s.strip("-_")[:60] or "book"


def _atomic_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _atomic_json(path, obj):
    _atomic_text(path, json.dumps(obj, ensure_ascii=False, indent=2))


def _mode(plan):
    return plan.get("unit_kind") or ("page" if "linear" in plan["template"] else
                                     "single" if plan["template"] == "generic-single" else "chapter")


def _heading(text):
    text = clean_para(text)
    return CHAPTER_RE.match(text) or STAR_CHAPTER_RE.match(text) or EXTRA_RE.match(text)


def _check_access(paras):
    body = "\n".join(p for p in paras if not _heading(p))
    body = re.sub(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"\n]*"',
                  lambda match: " " * len(match.group()), body)
    # Only explicit reader gates; quoted dialogue mentioning login is insufficient.
    gate = re.compile(r"(?:本章(?:节)?(?:为|是)?(?:付费|VIP|vip|订阅).{0,100}?(?:阅读全文|阅读|内容)[。！!]?|"
                      r"(?:请先|请您|请)?登录后(?:购买|订阅|阅读|查看).{0,60}|"
                      r"(?:请先|请您|请)(?:登录|登陆).{0,40}(?:阅读全文|继续阅读|查看本章)|"
                      r"(?:订阅本章|购买本章).{0,40}(?:阅读|查看)|"
                      r"正文.{0,20}(?:加载失败|加载中|暂未开放))")
    hits = list(gate.finditer(body))
    covered = sum(m.end() - m.start() for m in hits)
    if hits and (covered > len(body) * .35 or
                 (len(body) < 400 and hits[0].start() == 0)):
        raise RuntimeError("CONTENT_BLOCKED: login/paywall/loading placeholder; " + hits[0].group()[:100])


def _check_chapter(paras, expected=""):
    if any(_heading(p) for p in paras):
        expected_num = CHAPTER_RE.match(expected)
        actual = next((CHAPTER_RE.match(p) for p in paras if CHAPTER_RE.match(p)), None)
        if expected_num and actual and cn2int(expected_num.group(1)) != cn2int(actual.group(1)):
            raise RuntimeError("CHAPTER_MISMATCH: TOC=" + expected + "; page=" + actual.group())
        return paras, False
    if expected and _heading(expected):
        return [expected] + paras, True
    raise RuntimeError("MISSING_HEADING: chapter task không có heading hoặc nhãn TOC tin cậy")


def reconcile(jid, d, jdir, plan=None):
    for task in d.tasks(jid):
        if task["state"] != "done":
            continue
        try:
            artifact = json.loads(Path(_page_path(jdir, task["ordinal"])).read_text(encoding="utf-8"))
            paras = artifact["paras"]
            if artifact.get("error") or not paras or not isinstance(paras, list) or not all(isinstance(p, str) for p in paras):
                raise ValueError("invalid page artifact")
            if artifact.get("url", task["url"]) != task["url"]:
                raise ValueError("artifact URL mismatch")
            if "sources" in artifact and len(artifact["sources"]) != len(paras):
                raise ValueError("source/paragraph mismatch")
            _check_access(paras)
            if plan and _mode(plan) == "chapter":
                repaired, inferred = _check_chapter(paras, plan.get("chapter_titles", {}).get(task["url"], ""))
                if inferred:
                    artifact["paras"] = repaired
                    artifact["sources"] = [task["url"]] + artifact.get("sources", [task["url"]] * len(paras))
                    artifact["inferred_heading"] = True
                    _atomic_json(_page_path(jdir, task["ordinal"]), artifact)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            d.mark_task(jid, task["ordinal"], "pending", attempts=0,
                        error="CHECKPOINT_REPAIR: missing/corrupt artifact")


def _job_dir(out: str, jid: str) -> str:
    d = os.path.join(out, "jobs", jid)
    os.makedirs(os.path.join(d, "pages"), exist_ok=True)
    return d


def _page_path(jdir: str, ordinal: int) -> str:
    return os.path.join(jdir, "pages", f"{ordinal:05d}.json")


def _next_page_url(html: str, url: str) -> str | None:
    doc = LH.fromstring(html)
    # (a) chương bị chia trang theo URL con: /chapter/ID.html -> /chapter/ID/1.html
    #     (81txt ghi "下一章" nhưng thực chất là trang kế của CÙNG chương)
    base = re.sub(r"(/chapter/[^/]+/[^/]+)(?:/\d+)?\.s?html?$", r"\1", url)
    base = re.sub(r"\.s?html?$", "", base)
    for a in doc.iter("a"):
        href = a.get("href") or ""
        if not href or href.startswith(("javascript", "#")):
            continue
        nxt = urljoin(url, href)
        if re.match(re.escape(base) + r"/\d+\.s?html?$", nxt):
            current = re.search(r"/(\d+)\.s?html?$", url[len(base):])
            target = re.search(r"/(\d+)\.s?html?$", nxt[len(base):])
            if target and (not current or int(target.group(1)) > int(current.group(1))):
                return nxt
    for a in doc.iter("a"):
        t = (a.text_content() or "").strip()
        if t in ("下一页", "下页", "下一頁", "next"):
            href = a.get("href") or ""
            if href and not href.startswith(("javascript", "#")):
                return urljoin(url, href)
    return None


def discover(jid: str, d: D.DB, f: Fetcher, out: str) -> Plan:
    j = d.job(jid)
    d.activate(jid, D.DISCOVERING)
    page = f.get(j["url"])
    if page.challenge:
        raise RuntimeError("bị chặn (Cloudflare/WAF challenge) — cần browser tier")
    adapter, plan, _ = resolve_plan(page, f, j["url"])

    if plan.template == "unsupported" or not plan.urls:
        raise RuntimeError(f"UNSUPPORTED: {plan.note or 'không tìm được TOC'}")

    d.update_meta(jid, template=plan.template, title=plan.title, author=plan.author,
                  status_note=plan.status, completeness="unknown")
    d.set_tasks(jid, plan.urls)
    jdir = _job_dir(out, jid)
    _atomic_json(Path(jdir, "plan.json"), {**asdict(plan), "url": j["url"], "n": len(plan.urls)})
    return plan


def crawl(jid: str, d: D.DB, f: Fetcher, out: str) -> None:
    j = d.job(jid)
    jdir = _job_dir(out, jid)
    plan = json.loads(Path(jdir, "plan.json").read_text(encoding="utf-8"))
    adapter = (Config(plan["adapter_config"]) if plan.get("adapter_config") else
               Legado(plan["adapter_rule"]) if plan.get("adapter_rule") else
               get_adapter(plan["template"]))
    if plan["template"] in ("config", "legado") and not (plan.get("adapter_config") or plan.get("adapter_rule")):
        raise RuntimeError("OLD_PLAN: tạo job mới để lưu config/rule vào checkpoint")
    if not d.activate(jid, D.CRAWLING):
        return

    reconcile(jid, d, jdir, plan)
    planned_urls = {task["url"] for task in d.tasks(jid)}
    while True:
        st = d.state_of(jid)
        if st in (D.PAUSED, D.CANCELLED):
            return
        task = d.next_pending(jid)
        if not task:
            break
        fetched_urls = {task["url"]}
        try:
            pg = f.get(task["url"], referer=j["url"])
            fetched_urls.add(pg.final_url)
            if pg.challenge:
                raise RuntimeError("challenge")
            paras = adapter.extract(pg.html, pg.final_url)
            if not paras:
                raise RuntimeError("EMPTY_PAGE: content selector không có nội dung")

            _check_access(paras)
            inferred = False
            if _mode(plan) == "chapter":
                paras, inferred = _check_chapter(paras, plan.get("chapter_titles", {}).get(task["url"], ""))
            sources = [pg.final_url] * len(paras)
            # chương bị chia nhiều trang: đi theo "下一页" trong giới hạn
            seen, cur, current_url, n = {task["url"], pg.final_url}, pg.html, pg.final_url, 0
            while plan.get("follow_next"):
                nxt = _next_page_url(cur, current_url)
                if not nxt:
                    break
                if nxt in seen:
                    raise RuntimeError("PAGINATION_CYCLE: " + nxt)
                if nxt in planned_urls:
                    break  # next chapter is fetched independently, not appended twice
                if d.state_of(jid) in (D.PAUSED, D.CANCELLED):
                    return
                if n >= 100:
                    raise RuntimeError("PAGINATION_LIMIT: hơn 100 trang trong một chương")
                seen.add(nxt)
                fetched_urls.add(nxt)
                p2 = f.get(nxt, referer=current_url)
                fetched_urls.add(p2.final_url)
                if p2.challenge:
                    raise RuntimeError("challenge trên trang tiếp")
                more = adapter.extract(p2.html, p2.final_url)
                if not more:
                    raise RuntimeError("EMPTY_PAGE: trang tiếp rỗng")
                if p2.final_url in seen and p2.final_url != nxt:
                    raise RuntimeError("PAGINATION_CYCLE: redirect to " + p2.final_url)
                seen.add(p2.final_url)
                _check_access(more)
                paras.extend(more)
                sources.extend([p2.final_url] * len(more))
                cur, current_url, n = p2.html, p2.final_url, n + 1

            page_path = _page_path(jdir, task["ordinal"])
            _atomic_json(page_path, {"url": task["url"], "paras": paras,
                                     "sources": sources, "inferred_heading": inferred})
            d.mark_task(jid, task["ordinal"], "done", http_status=pg.status,
                        bytes=pg.bytes, error=None)
        except CircuitOpen:
            # Keep this and remaining tasks pending; don't burn every task's retries.
            raise
        except Exception as e:  # noqa: BLE001
            if hasattr(f, "invalidate"):
                for bad_url in fetched_urls:
                    f.invalidate(bad_url)
            att = task["attempts"] + 1
            state = "failed" if att >= 3 else "pending"
            d.mark_task(jid, task["ordinal"], state, attempts=att, error=str(e)[:300])
            if state == "failed":
                _atomic_json(_page_path(jdir, task["ordinal"]),
                             {"url": task["url"], "paras": [], "error": str(e)[:300]})


def assemble(jid: str, d: D.DB, out: str) -> str:
    j = d.job(jid)
    jdir = _job_dir(out, jid)
    plan = json.loads(Path(jdir, "plan.json").read_text(encoding="utf-8"))
    if not d.activate(jid, D.ASSEMBLING):
        return ""

    paras, sources, chapters, missing, inferred = [], [], [], [], []
    task_errors = []
    for task in d.tasks(jid):
        i = task["ordinal"]
        try:
            page = json.loads(Path(_page_path(jdir, i)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            page = {}
        if task["state"] != "done" or page.get("error") or not page.get("paras"):
            missing.append(i)
            if task.get("error"):
                task_errors.append(f"TASK {i}: {task['error']}")
            continue
        content = page["paras"]
        src = page.get("sources") or [page.get("url", task["url"])] * len(content)
        if page.get("inferred_heading"):
            inferred.append(i)
        if _mode(plan) == "chapter":
            for ch in split_chapters(content, src):
                ch["idx"] = len(chapters) + 1
                chapters.append(ch)
        else:
            paras.extend(content)
            sources.extend(src)
    if _mode(plan) != "chapter":
        chapters = split_chapters(paras, sources)
    if not chapters:
        raise RuntimeError(
            "NO_CHAPTERS: extract ra 0 chương — kiểm tra content selector, "
            "heading chương, hoặc nội dung nằm trong JS/ảnh")
    report = validate({"title": plan["title"], "author": plan["author"],
                       "status": plan["status"], "url": plan["url"]}, chapters, [])
    segs = build_segments(chapters, 1)
    blocks = build_blocks(segs)
    report["segments"] = len(segs)
    report["blocks"] = len(blocks)
    report["missing_pages"] = missing
    report["task_errors"] = task_errors
    report["unit_kind"] = _mode(plan)
    report["inferred_headings"] = inferred
    report["completeness"] = ("incomplete" if missing or report["errors"] else
                              plan.get("completeness", "unknown" if _mode(plan) == "single" else "catalogued"))
    report["full_book_verified"] = False
    if report["completeness"] == "unknown":
        # Existing downstream importers require explicit acceptance of QA errors.
        report["errors"].append("COMPLETENESS_UNKNOWN: chỉ xác nhận nội dung trang đọc, chưa xác nhận toàn bộ truyện")
    if inferred:
        report["warnings"].append(f"TOC_HEADING_USED: {inferred}")
    if missing:
        report["errors"].append(f"MISSING_PAGES: {missing[:20]} (n={len(missing)})")

    books_root = Path(out, "books").resolve()
    bdir = books_root / f"{slug(plan['title'])}-{jid}"
    if not bdir.resolve().is_relative_to(books_root):
        raise RuntimeError("UNSAFE_OUTPUT_PATH")
    bdir.mkdir(parents=True, exist_ok=True)
    for name, rows in (("chapters", chapters), ("segments", segs), ("blocks", blocks)):
        _atomic_text(bdir / (name + ".jsonl"),
                     "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))

    class M:
        title = plan["title"]
        author = plan["author"]
        status = plan["status"]
        url = plan["url"]

    xlsx = os.path.join(bdir, f"{slug(plan['title'])}.xlsx")
    temp_xlsx = xlsx + ".tmp"
    _atomic_json(Path(bdir, "qa.json"), report)
    try:
        export(temp_xlsx, M, chapters, segs, blocks, report)
        os.replace(temp_xlsx, xlsx)
    except Exception as error:
        report["errors"].append(f"EXPORT_FAILED: {error}")
        report["completeness"] = "incomplete"
        _atomic_json(Path(bdir, "qa.json"), report)
        d.update_meta(jid, xlsx_path=None, chapters=len(chapters),
                      chars=report.get("total_chars", 0), completeness="incomplete")
        raise
    finally:
        Path(temp_xlsx).unlink(missing_ok=True)
    d.update_meta(jid, chapters=len(chapters), chars=report.get("total_chars", 0),
                  xlsx_path=xlsx, completeness=report["completeness"])
    return xlsx


def run_job(jid: str, d: D.DB, f: Fetcher, out: str) -> None:
    try:
        j = d.job(jid)
        if j["state"] in (D.PAUSED, D.CANCELLED):
            return
        if not os.path.exists(os.path.join(out, "jobs", jid, "plan.json")) or not j["pages_total"]:
            discover(jid, d, f, out)
        if d.state_of(jid) in (D.PAUSED, D.CANCELLED):
            return
        crawl(jid, d, f, out)
        if d.state_of(jid) in (D.PAUSED, D.CANCELLED):
            return
        assemble(jid, d, out)
        if d.state_of(jid) in (D.PAUSED, D.CANCELLED):
            return
        report = json.loads(Path(d.job(jid)["xlsx_path"]).with_name("qa.json").read_text(encoding="utf-8"))
        fatal_errors = [e for e in report["errors"] if not e.startswith("COMPLETENESS_UNKNOWN:")]
        if d.task_stats(jid).get("failed") or fatal_errors:
            d.update_meta(jid, completeness="incomplete")
            d.set_state(jid, D.FAILED, error="QA_FAILED: " + "; ".join(report["errors"])[:1000])
        else:
            d.update_meta(jid, error=None)
            d.set_state(jid, D.PARTIAL if report["completeness"] == "unknown" else D.DONE)
    except Exception as e:  # noqa: BLE001
        if d.state_of(jid) not in (D.PAUSED, D.CANCELLED):
            d.update_meta(jid, completeness="incomplete")
            d.set_state(jid, D.FAILED, error=f"{e}")
        traceback.print_exc()
    finally:
        with LOCK:
            RUNNING.pop(jid, None)


def start(jid: str, d: D.DB, f: Fetcher, out: str) -> bool:
    with LOCK:
        if jid in RUNNING:
            return False
        t = threading.Thread(target=run_job, args=(jid, d, f, out), daemon=True)
        RUNNING[jid] = t
        t.start()
    return True


def resolve_plan(page, fetcher, original_url):
    from .sources import load_config, load_legado_rule
    cfg = load_config(urlparse(page.final_url).netloc) or load_config(urlparse(original_url).netloc)
    adapter = cfg or get_adapter(fingerprint(page.html, page.final_url))
    rule_path = os.path.join("rules", re.sub(r"[^a-z0-9]+", "_", urlparse(page.final_url).netloc) + ".json")
    if cfg is None and os.path.exists(rule_path):
        adapter = load_legado_rule(rule_path) or adapter
    plan = adapter.discover(page.html, page.final_url, fetcher)
    if not plan.urls and not isinstance(adapter, Generic):
        fallback = Generic()
        alt = fallback.discover(page.html, page.final_url, fetcher)
        if alt.urls:
            alt.note = f"(fallback từ {type(adapter).__name__}) " + alt.note
            adapter, plan = fallback, alt
    if isinstance(adapter, Config) and plan.template == "config":
        plan.adapter_config = adapter.cfg
    elif isinstance(adapter, Legado) and plan.template == "legado":
        plan.adapter_rule = adapter.rule
    return adapter, plan, cfg


def probe(url: str, f: Fetcher) -> dict:
    pg = f.get(url)
    if pg.challenge:
        raise RuntimeError("UNSUPPORTED: Cloudflare/WAF challenge — cần browser tier")
    adapter, plan, cfg = resolve_plan(pg, f, url)
    sample = []
    if plan.urls:
        p2 = f.get(plan.urls[0], referer=pg.final_url)
        if p2.challenge:
            raise RuntimeError("UNSUPPORTED: trang chương bị WAF chặn")
        sample = adapter.extract(p2.html, p2.final_url)[:6]
    return {"url": url, "final_url": pg.final_url, "template": plan.template,
            "title": plan.title, "author": plan.author, "status": plan.status,
            "chapters_found": len(plan.urls), "note": plan.note,
            "challenge": pg.challenge, "encoding": pg.encoding,
            "host": urlparse(pg.final_url).netloc,
            "config": bool(cfg),
            "chapter_url": plan.urls[0] if plan.urls else None,
            "unit_kind": plan.unit_kind, "completeness": plan.completeness,
            "sample": sample}
