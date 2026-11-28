"""L2 — fingerprint + adapters + Legado rule interpreter.

Một adapter trả về Plan: danh sách URL theo ĐÚNG thứ tự đọc.
Nhờ vậy pipeline không cần biết site là TOC-based hay linear-reader.
"""
from __future__ import annotations
import base64
import json
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import lxml.html as LH

from .text import CHAPTER_RE, EXTRA_RE, clean_para, cn2int

DROP_CLASSES = re.compile(
    r"(nav|menu|footer|header|breadcrumb|comment|share|related|sidebar|advert|"
    r"recommend|ranking|copyright|tag)", re.I)


@dataclass
class Plan:
    template: str
    title: str = ""
    author: str = ""
    status: str = "?"
    intro: str = ""
    urls: list[str] = field(default_factory=list)
    follow_next: bool = False
    note: str = ""
    adapter_config: dict | None = None
    adapter_rule: dict | None = None
    unit_kind: str = "chapter"
    chapter_titles: dict[str, str] = field(default_factory=dict)
    completeness: str = "catalogued"


def _txt(el) -> str:
    return re.sub(r"\s+", " ", el.text_content() or "").strip()


def _looks_js_shell(html: str) -> bool:
    body = re.sub(r"(?s)<script.*?</script>|<style.*?</style>", "", html)
    body = re.sub(r"<[^>]+>", "", body)
    return len(body.strip()) < 400 and "window." in html


def fingerprint(html: str, url: str) -> str:
    if 'class="mulu"' in html and "_2.html" in html and "开始阅读" in html:
        return "linear"
    if "window.__NUXT__" in html or "__NEXT_DATA__" in html:
        return "ssr-json"
    if "modules/article" in html or "list-chapterAll" in html or "jieqi" in html.lower():
        return "jieqi"
    if any(k in html for k in ("chaptercontent", "booktxt", "biquge", "showtxt")):
        return "biquge"
    return "generic"


# --------------------------------------------------------------------------
# text extraction dùng chung
# --------------------------------------------------------------------------
def _paragraphs(el, decode_scripts: bool = False) -> list[str]:
    """Read text/tails in DOM order, keeping inline text and block boundaries."""
    blocks = {"p", "div", "article", "section", "li", "blockquote", "pre",
              "h1", "h2", "h3", "h4", "h5", "h6", "td", "tr"}
    out, buf = [], []

    def flush():
        text = clean_para("".join(buf))
        if text:
            out.append(text)
        buf.clear()

    def walk(node):
        if not isinstance(node.tag, str):
            return
        tag = node.tag.lower()
        if tag in ("style", "noscript"):
            return
        if tag in ("nav", "aside", "footer") or re.search(
                r"(?:^|\s)(?:pagination\d*|page[-_]nav)(?:\s|$)",
                node.get("class", ""), re.I):
            return
        if tag == "script":
            if decode_scripts:
                decoded = _writeln_html(node)
                if decoded:
                    walk(LH.fragment_fromstring(decoded, create_parent="div"))
            return
        if tag == "br":
            flush()
            return
        if tag in blocks:
            flush()
        if node.text:
            buf.append(node.text)
        for child in node:
            walk(child)
            if child.tail:
                buf.append(child.tail)
        if tag in blocks:
            flush()

    walk(el)
    flush()
    return out


def _plain_paragraphs(el) -> list[str]:
    return _paragraphs(el)


def _writeln_html(el) -> str:
    """Giải nội dung bị giấu trong `document.writeln(fn('BASE64'))`.

    Gặp thật ở 81txt.net: toàn bộ thân chương nằm trong các chuỗi base64
    của document.writeln, HTML thật không có trong DOM. Nếu không giải
    thì crawler trả về rỗng mà không báo lỗi.
    """
    raw = LH.tostring(el, encoding="unicode")
    if "document.write" not in raw:
        return ""
    parts = []
    pattern = r"""document\.write(?:ln)?\s*\(\s*(?:[\w.$]+\s*\(\s*)?(['"])([A-Za-z0-9+/=]{16,})\1"""
    for _, b64 in re.findall(pattern, raw):
        try:
            dec = base64.b64decode(b64).decode("utf-8")
        except Exception:
            continue
        if "<" in dec:
            parts.append(dec)
    return "".join(parts)


def paragraphs_from(el) -> list[str]:
    """Expand supported payloads in place; never discard surrounding prose."""
    return _paragraphs(el, decode_scripts=True)


def with_heading(doc, paras: list[str]) -> list[str]:
    """Reader titles often sit outside the content container."""
    if paras and not (CHAPTER_RE.match(paras[0]) or EXTRA_RE.match(paras[0])):
        for node in doc.xpath("//h1|//h2|//h3"):
            title = _txt(node)
            if CHAPTER_RE.match(title) or EXTRA_RE.match(title):
                return [title] + paras
    return paras


def best_text_container(doc):
    """Generic: chọn khối text lớn nhất & 'nhiều đoạn' nhất, bỏ nav/sidebar.

    Hai bẫy đã gặp thật:
      - wrapper (#neirong) chứa cả toolbar + content (#txt) → phải chọn THẲNG SÂU NHẤT
      - khối "bản quyền / hotbook / footer" có chữ dài nhưng không phải truyện
    """
    cands = []
    for el in doc.iter("div", "article", "section", "td"):
        cls = f'{el.get("class","")} {el.get("id","")}'
        if DROP_CLASSES.search(cls):
            continue
        raw = (el.text_content() or "").strip()
        n = len(raw)
        if n < 400:
            continue
        paras = el.findall(".//p")
        brs = len(el.findall(".//br"))
        blocks = max(len(paras), brs, 1)
        link_text = sum(len((a.text_content() or "")) for a in el.iter("a"))
        # trừ text của <a> thay vì loại cả khối: trang chương thật thường có
        # nav "上一章 / 目录 / 下一章" chiếm 40-60% ký tự của cả container.
        prose = n - link_text
        if prose < 300:
            continue                      # menu / danh sách chương
        avg = prose / blocks
        score = prose * (1 + min(blocks, 80) / 80.0)
        if avg < 8:
            score *= 0.3                  # toàn dòng cụt → nhiều khả năng nav
        cands.append((score, prose, el))

    # loại ancestor: nếu con chứa >= 60% prose của cha thì cha là wrapper
    keep = []
    for s, n, el in cands:
        dominated = False
        for s2, n2, el2 in cands:
            if el2 is el:
                continue
            if el in el2.iterancestors() and n2 >= 0.6 * n:
                dominated = True
                break
        if not dominated:
            keep.append((s, n, el))

    pool = keep or cands
    return max(pool, key=lambda x: x[0])[2] if pool else None


# --------------------------------------------------------------------------
# adapters
# --------------------------------------------------------------------------
class LinearReader:
    """52shuku: book page chứa "第N页" → _2.._N.html; mỗi trang là 1 khối text."""
    name = "linear"

    def discover(self, html: str, url: str, fetcher=None) -> Plan:
        doc = LH.fromstring(html)
        title = _txt(doc.cssselect("h1.article-title")[0]) if doc.cssselect("h1.article-title") else ""
        status = "完结" if "完结" in title else ("连载" if "连载" in title else "?")
        m = re.match(r"^(.*?)_([^_【]+)(【.*】)?$", title)
        t, a = (m.group(1).strip(), m.group(2).strip()) if m else (title, "")
        intro = ""
        art = doc.cssselect("article.article-content")
        if art:
            intro = "\n".join(paragraphs_from(art[0])[:4])[:1500]
        canonical = re.sub(r"_\d+(\.html)$", r"\1", url)
        stem = canonical[:-5] if canonical.endswith(".html") else canonical
        links = {urljoin(url, a.get("href")) for a in doc.iter("a") if a.get("href")}
        numbered = {u for u in links if re.fullmatch(re.escape(stem) + r"_\d+\.html", u)}
        has_body = bool(art and any(CHAPTER_RE.match(p) or EXTRA_RE.match(p)
                                   for p in paragraphs_from(art[0])))
        urls = sorted(numbered, key=lambda u: int(re.search(r"_(\d+)\.html$", u).group(1)))
        if urls:
            last = int(re.search(r"_(\d+)\.html$", urls[-1]).group(1))
            if last > 10000:
                raise RuntimeError("LINEAR_LIMIT: hơn 10000 trang")
            urls = [f"{stem}_{n}.html" for n in range(2, last + 1)]
        if has_body and canonical == url:
            urls.insert(0, url)
        elif has_body and url not in urls:
            urls.append(url)
        return Plan("linear", t, a, status, intro, urls, follow_next=False,
                    unit_kind="page")

    def extract(self, html: str, url: str) -> list[str]:
        doc = LH.fromstring(html)
        art = doc.cssselect("article.article-content")
        return paragraphs_from(art[0]) if art else []


class Jieqi:
    """杰奇CMS / 笔趣阁: book page có TOC; mỗi URL = 1 chương."""
    name = "jieqi"
    TOC = ["#list-chapterAll dd a", ".mulu a", "#chapterlist a",
           ".listmain dd a", "#list dd a", "div#content a"]
    BODY = ["#content", "#chaptercontent", ".readcontent", "#nr1", ".nr1",
            "div.content", "article.article-content"]

    def discover(self, html: str, url: str, fetcher=None) -> Plan:
        doc = LH.fromstring(html)
        h1 = doc.cssselect("h1")
        title = _txt(h1[0]) if h1 else (_txt(doc.cssselect("title")[0]) if doc.cssselect("title") else "")
        title = re.split(r"[_\-–—]|小说|最新章节", title)[0].strip()
        author = ""
        m = re.search(r"作\s*者[：:]\s*([^\s<]{1,20})", doc.text_content())
        if m:
            author = m.group(1)

        anchors = []
        for sel in self.TOC:
            current = [a for a in doc.cssselect(sel) if _eligible_chapter_anchor(a)]
            if len(current) > len(anchors):
                anchors = current
        urls, seen = [], set()
        pairs: list[tuple[int | None, str]] = []
        for a in anchors:
            href = a.get("href")
            if not href or href.startswith(("javascript", "#")):
                continue
            t = _txt(a)
            if not (CHAPTER_RE.match(t) or EXTRA_RE.match(t) or "章" in t):
                continue
            full = urljoin(url, href)
            if full in seen:
                pairs = [(n, u) for n, u in pairs if u != full]
            seen.add(full)
            pairs.append((cn2int(CHAPTER_RE.match(t).group(1)) if CHAPTER_RE.match(t) else None, full))
        urls = _order_fix(pairs) if pairs else []
        status = "完结" if "完结" in html[:4000] else "?"
        return Plan("jieqi", title, author, status, "", urls, follow_next=True,
                    chapter_titles={urljoin(url, a.get("href")): _txt(a)
                                    for a in anchors if a.get("href") and
                                    _eligible_chapter_anchor(a)})

    def extract(self, html: str, url: str) -> list[str]:
        doc = LH.fromstring(html)
        for sel in self.BODY:
            els = doc.cssselect(sel)
            if els:
                paras = paragraphs_from(els[0])
                if sum(len(p) for p in paras) > 300:
                    return with_heading(doc, paras)
        el = best_text_container(doc)
        return with_heading(doc, paragraphs_from(el)) if el is not None else []


def _eligible_chapter_anchor(a) -> bool:
    if not (CHAPTER_RE.match(_txt(a)) or EXTRA_RE.match(_txt(a))):
        return False
    for node in [a, *a.iterancestors()]:
        if node.tag in ("aside", "nav", "footer", "header"):
            return False
        if DROP_CLASSES.search(f"{node.get('class', '')} {node.get('id', '')}"):
            return False
    return True


def _toc_container(doc):
    candidates = []
    for el in doc.iter("ul", "dl", "div", "ol", "table", "section", "article", "main", "body"):
        anchors = [a for a in el.iter("a") if _eligible_chapter_anchor(a)]
        keys = {(a.get("href") or a.get("onclick") or _txt(a)) for a in anchors}
        if keys:
            candidates.append((len(keys), len(list(el.iterancestors())), el, anchors))
    if not candidates:
        return None, []
    _, _, el, anchors = max(candidates, key=lambda c: (c[0], c[1]))
    return el, anchors


class Generic:
    """Site lạ: tự tìm TOC (nhóm link chương) hoặc tự nhận linear pages.

    Đây là tầng hứng long-tail. Không hoàn hảo — nhưng khi fail thì
    pipeline báo UNSUPPORTED kèm lý do, không âm thầm ra rác.
    """
    name = "generic"

    def discover(self, html: str, url: str, fetcher=None, _depth: int = 0) -> Plan:
        doc = LH.fromstring(html)
        title = _txt(doc.cssselect("title")[0]) if doc.cssselect("title") else ""
        title = re.split(r"[_\-–—]|最新章节|小说", title)[0].strip()

        # (a) linear reader: nhiều link cùng prefix dạng _N.html
        hits = re.findall(r'href="([^"]+?)(_\d+)\.html"', html)
        if len(hits) >= 5:
            prefix = max(set(h[0] for h in hits), key=lambda p: sum(1 for h in hits if h[0] == p))
            cand = sorted({urljoin(url, f"{p}{s}.html") for p, s in hits if p == prefix},
                          key=lambda u: int(re.search(r"_(\d+)\.html$", u).group(1)))
            canonical = re.sub(r"_\d+(\.html)$", r"\1", url)
            if len(cand) >= 5 and urljoin(url, prefix + ".html") == canonical:
                paras = self.extract(html, url)
                if any(CHAPTER_RE.match(p) or EXTRA_RE.match(p) for p in paras) and url not in cand:
                    cand.insert(0, url)
                return Plan("generic-linear", title, "", "?", "", cand, False,
                            "phát hiện linear pagination", unit_kind="page")

        # (b) TOC: đếm anchor chương trong từng container.
        # KHÔNG dùng id(element) — lxml trả proxy mới mỗi lần, id() không ổn định.
        best_el, best_anchors = _toc_container(doc)
        best_n = len(best_anchors)

        # (c) nhiều site chỉ để "chương mới nhất" trên trang sách; TOC thật
        #     nằm sau link "全部章节目录" / "章节目录". Nếu inline quá ít thì
        #     PHẢI follow trước, không được coi 6-8 chương mới nhất là cả bộ.
        if fetcher is not None and _depth < 1 and best_n < 30:
            for a in doc.iter("a"):
                t = _txt(a)
                if len(t) > 12 or not re.search(
                        r"(全部章节目录|章节目录|查看目录|全部章节|目录列表|章节列表)", t):
                    continue
                href = a.get("href") or ""
                if not href or href.startswith(("javascript", "#")):
                    continue
                nxt = urljoin(url, href)
                if nxt.rstrip("/") == url.rstrip("/"):
                    continue
                try:
                    pg = fetcher.get(nxt, referer=url)
                    deeper = self.discover(pg.html, pg.final_url, fetcher, _depth + 1)
                    if deeper.urls:
                        deeper.note = (deeper.note + f" · TOC từ {nxt}").strip(" ·")
                        return deeper
                except Exception:
                    continue

        if best_n >= 1:
            pairs2: list[tuple[int | None, str]] = []
            seen = set()
            for a in best_anchors:
                t = _txt(a)
                href = a.get("href") or ""
                if not (CHAPTER_RE.match(t) or EXTRA_RE.match(t)):
                    continue
                if not href or href.startswith(("javascript", "#")):
                    continue
                full = urljoin(url, href)
                if full in seen:
                    pairs2 = [(n, u) for n, u in pairs2 if u != full]
                seen.add(full)
                mnum = CHAPTER_RE.match(t)
                pairs2.append((cn2int(mnum.group(1)) if mnum else None, full))
            urls = _order_fix(pairs2) if pairs2 else []
            if len(urls) >= min(5, best_n):
                return Plan("generic-toc", title, "", "?", "", urls, True,
                            f"TOC heuristic: {len(urls)} chương / {best_n} anchor",
                            chapter_titles={urljoin(url, a.get("href")): _txt(a)
                                            for a in best_anchors if a.get("href") and
                                            not a.get("href").startswith(("javascript", "#"))})

        # (d) TOC dùng onclick JS: <a onclick="nljqx(48298175)">第1节</a>
        #     Không có href → lấy mẫu URL chương thật trên trang rồi thay cụm số.
        sample = None
        for a in doc.iter("a"):
            h = a.get("href") or ""
            if not h or h.startswith(("javascript", "#")):
                continue
            if (CHAPTER_RE.match(_txt(a)) or EXTRA_RE.match(_txt(a))) and re.search(r"\d{2,}", h):
                sample = urljoin(url, h)
                break
        if sample:
            mm = re.search(r"(\d{2,})(\.s?html?)?$", sample)
            if mm:
                tmpl = sample[: mm.start(1)] + "{id}" + (mm.group(2) or "")
                ids: list[tuple[int | None, str]] = []
                seen_ids = set()
                for a in doc.iter("a"):
                    t = _txt(a)
                    if not (CHAPTER_RE.match(t) or EXTRA_RE.match(t)):
                        continue
                    href = a.get("href") or ""
                    if href and not href.startswith(("javascript", "#")):
                        continue          # anchor có href thật đã xử lý ở nhánh trên
                    blob = " ".join(str(v) for k, v in a.attrib.items()
                                    if k in ("onclick", "onmouseover", "data-id",
                                             "data-href", "data-url", "href"))
                    mid = re.search(r"(\d{3,})", blob)
                    if not mid:
                        continue
                    cid = mid.group(1)
                    if cid in seen_ids:
                        continue
                    seen_ids.add(cid)
                    mnum = CHAPTER_RE.match(t)
                    ids.append((cn2int(mnum.group(1)) if mnum else None, cid))
                if len(ids) >= 5:
                    ordered = _order_fix([(n, tmpl.format(id=i)) for n, i in ids])
                    return Plan("generic-toc", title, "", "?", "", ordered, True,
                                f"TOC onclick-JS: {len(ordered)} chương")

        content = best_text_container(doc)
        if content is not None:
            paras = with_heading(doc, paragraphs_from(content))
            if any(CHAPTER_RE.match(p) or EXTRA_RE.match(p) for p in paras):
                return Plan("generic-single", title, "", "?", "", [url], False,
                            "trang đọc đơn; chưa xác nhận đây là toàn bộ truyện",
                            unit_kind="single", completeness="unknown")
        return Plan("unsupported", title, "", "?", "", [], False,
                    "không thấy TOC hoặc pagination — cần config; SPA/ảnh cần browser tier")

    def extract(self, html: str, url: str) -> list[str]:
        doc = LH.fromstring(html)
        el = best_text_container(doc)
        return with_heading(doc, paragraphs_from(el)) if el is not None else []


# --------------------------------------------------------------------------
# Config theo domain — đường tất định khi heuristic sai
# --------------------------------------------------------------------------
class Config:
    """Adapter đọc `configs/<host>.json`.

    Đây là đầu ra của "click-to-pick" trong UI: người dùng chỉ ra selector
    một lần, tool chạy đúng mãi. Không cần sửa code cho từng site.

    Schema:
      toc_url      : template trang mục lục, dùng {book}
      chapter_url  : template URL chương khi <a> không có href, dùng {book} {id}
      toc          : CSS selector cho danh sách chương (khi href có sẵn)
      content      : CSS selector khối nội dung
      title/author : CSS selector metadata
      remove       : list selector cần xoá (nav, quảng cáo, toolbar)
      follow_next  : có đi theo "下一页"/trang con không
    """
    name = "config"

    def __init__(self, cfg: dict):
        self.cfg = cfg

    @staticmethod
    def _book_id(url: str) -> str:
        # chỉ lấy số trong PATH: netloc kiểu biquge365.net chứa "365" sẽ lừa
        path = urlparse(url).path
        ids = re.findall(r"(\d+)", path)
        return ids[-1] if ids else ""

    @staticmethod
    def _pick(doc, sel: str) -> str:
        if not sel:
            return ""
        try:
            els = doc.cssselect(sel)
        except Exception:
            return ""
        return _txt(els[0]) if els else ""

    def discover(self, html: str, url: str, fetcher=None) -> Plan:
        cfg = self.cfg
        book = self._book_id(url)
        doc0 = LH.fromstring(html)

        def meta(doc):
            t = self._pick(doc, cfg.get("title"))
            if not t and doc.cssselect("h1"):
                t = _txt(doc.cssselect("h1")[0])
            if not t and doc.cssselect("title"):
                t = _txt(doc.cssselect("title")[0])
            a = self._pick(doc, cfg.get("author"))
            if not a:
                m = re.search(r"作\s*者[：:\s]*([^\s<、，,]{1,20})", doc.text_content())
                a = m.group(1) if m else ""
            s = "完结" if "完结" in (doc.text_content() or "")[:8000] else "?"
            return t, a, s

        title, author, status = meta(doc0)

        page_url = url
        toc_url = cfg.get("toc_url")
        if toc_url and fetcher:
            tu = toc_url.replace("{book}", book)
            if tu.rstrip("/") != url.rstrip("/"):
                pg = fetcher.get(tu, referer=url)
                html, page_url = pg.html, pg.final_url
        doc = LH.fromstring(html)
        if not title or not author or status == "?":
            t2, a2, s2 = meta(doc)
            title, author = title or t2, author or a2
            status = status if status != "?" else s2
        title = re.split(r"[_\-–—]|最新章节|小说", title)[0].strip()

        tmpl = (cfg.get("chapter_url") or "").replace("{book}", book)
        pairs: list[tuple[int | None, str]] = []
        titles = {}

        def collect(page_doc, current_url):
            selector = cfg.get("toc")
            anchors = page_doc.cssselect(selector) if selector else page_doc.iter("a")
            for a in anchors:
                t = _txt(a)
                if not (CHAPTER_RE.match(t) or EXTRA_RE.match(t)):
                    continue
                href = a.get("href") or ""
                if href and not href.startswith(("javascript", "#")):
                    full = urljoin(current_url, href)
                elif tmpl:
                    blob = " ".join(str(v) for v in a.attrib.values())
                    match = re.search(r"(\d{3,})", blob)
                    if not match:
                        continue
                    full = tmpl.replace("{id}", match.group(1))
                else:
                    continue
                mnum = CHAPTER_RE.match(t)
                pairs.append((cn2int(mnum.group(1)) if mnum else None, full))
                titles[full] = t

        collect(doc, page_url)
        toc_next = cfg.get("toc_next")
        visited = {page_url}
        while toc_next and fetcher:
            links = doc.cssselect(toc_next)
            href = next((a.get("href") for a in links if a.get("href")), None)
            nxt = urljoin(page_url, href) if href else None
            if not nxt or nxt in visited:
                break
            if len(visited) >= 100:
                raise RuntimeError("TOC_LIMIT: hơn 100 trang mục lục")
            visited.add(nxt)
            pg = fetcher.get(nxt, referer=page_url)
            if pg.challenge:
                raise RuntimeError("challenge trên trang mục lục")
            doc, page_url = LH.fromstring(pg.html), pg.final_url
            collect(doc, page_url)
        # Dedupe once and order the complete TOC, retaining numbering resets.
        unique = {}
        for number, full in pairs:
            unique.pop(full, None)
            unique[full] = number
        urls = _order_fix([(number, full) for full, number in unique.items()])
        if not urls:
            return Plan("unsupported", title, author, status, "", [], False,
                        f"config {cfg.get('host','?')} không khớp TOC")
        return Plan("config", title, author, status, "", urls,
                    bool(cfg.get("follow_next", True)), f"config/{cfg.get('host','?')}",
                    chapter_titles=titles)

    def extract(self, html: str, url: str) -> list[str]:
        doc = LH.fromstring(html)
        el = None
        sel = self.cfg.get("content")
        if sel:
            try:
                els = doc.cssselect(sel)
                el = els[0] if els else None
            except Exception:
                return []
            if el is None:
                return []
        for rm in (self.cfg.get("remove") or []):
            try:
                for node in doc.cssselect(rm):
                    if node.getparent() is not None:
                        node.drop_tree()
            except Exception:
                continue
        if el is None:
            el = best_text_container(doc)
        return with_heading(doc, paragraphs_from(el)) if el is not None else []


def load_config(host: str) -> Config | None:
    import os

    path = os.path.join("configs", f"{host}.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        cfg.setdefault("host", host)
        return Config(cfg)
    except Exception:
        return None


# --------------------------------------------------------------------------
# Gợi ý selector cho UI (click-to-pick)
# --------------------------------------------------------------------------
def _css_selector(el) -> str | None:
    if not isinstance(el.tag, str):
        return None
    ident = el.get("id") or ""
    if re.match(r"^[A-Za-z][\w-]*$", ident):
        return "#" + ident
    cls = [c for c in (el.get("class") or "").split()
           if re.match(r"^[A-Za-z][\w-]*$", c)]
    if cls:
        return el.tag + "." + ".".join(cls[:2])
    parts = []
    cur = el
    for _ in range(3):
        if not isinstance(cur.tag, str):
            break
        parent = cur.getparent()
        if parent is None:
            break
        parts.append(f"{cur.tag}:nth-child({list(parent).index(cur) + 1})")
        cur = parent
    return " > ".join(reversed(parts)) if parts else None


def _prose_stats(el) -> tuple[int, int]:
    raw = (el.text_content() or "").strip()
    link = sum(len(a.text_content() or "") for a in el.iter("a"))
    return len(raw), max(0, len(raw) - link)


def _order_fix(pairs: list[tuple[int | None, str]]) -> list[str]:
    """Chuẩn hoá thứ tự TOC.

    Duplicate URLs are resolved by callers, keeping the TOC occurrence.
    Number resets across volumes must preserve every distinct URL.
    2. Nếu TOC xếp mới→cũ (>70% giảm dần) thì đảo lại.
    """
    pairs = list(pairs)
    nums = [n for n, _ in pairs if n]
    if len(nums) >= 2:
        desc = sum(1 for a, b in zip(nums, nums[1:]) if a > b)
        if desc >= 0.7 * (len(nums) - 1):
            pairs = list(reversed(pairs))
    return [u for _, u in pairs]


def content_candidates(html: str, limit: int = 8) -> list[dict]:
    """Trả các khối ứng viên cho nội dung chương, để người dùng chọn 1."""
    doc = LH.fromstring(html)
    out, seen = [], set()
    for el in doc.iter("div", "article", "section", "td"):
        cls = f'{el.get("class","")} {el.get("id","")}'
        if DROP_CLASSES.search(cls):
            continue
        n, prose = _prose_stats(el)
        if prose < 250:
            continue
        sel = _css_selector(el)
        if not sel or sel in seen:
            continue
        seen.add(sel)
        paras = paragraphs_from(el)
        sample = paras[0][:110] if paras else (el.text_content() or "")[:110]
        key = (prose, len(paras), sample[:40])
        if key in seen:
            continue
        seen.add(key)
        out.append({"selector": sel, "chars": prose, "paras": len(paras),
                    "score": round(prose * (1 + min(len(paras), 80) / 80), 0),
                    "sample": sample})
    out.sort(key=lambda x: -x["score"])
    return out[:limit]


def toc_candidates(html: str, limit: int = 5) -> list[dict]:
    """Trả các khối ứng viên cho danh sách chương."""
    doc = LH.fromstring(html)
    out, seen = [], set()
    for el in doc.iter("ul", "dl", "div", "ol", "table", "section", "article"):
        n = sum(1 for a in el.iter("a")
                if CHAPTER_RE.match(_txt(a)) or EXTRA_RE.match(_txt(a)))
        if n < 5:
            continue
        sel = _css_selector(el)
        if not sel or sel in seen:
            continue
        seen.add(sel)
        first = next((_txt(a) for a in el.iter("a")
                      if CHAPTER_RE.match(_txt(a))), "")
        out.append({"selector": sel + " a", "chapters": n, "sample": first})
    out.sort(key=lambda x: -x["chapters"])
    return out[:limit]


# --------------------------------------------------------------------------
# Legado (阅读) rule interpreter — subset
# --------------------------------------------------------------------------
class Legado:
    """Chạy rule JSON của app 阅读. Hỗ trợ subset phổ biến:

        css / xpath, @text @textNodes @html @href @src, .0 .-1,
        ##regex##replacement##, &&

    Không hỗ trợ @js (cần sandbox riêng) — rule có @js sẽ fallback generic.
    """
    name = "legado"

    def __init__(self, rule: dict):
        self.rule = rule

    # ---- selector engine ----
    @staticmethod
    def _pick(doc, selector: str):
        if not selector:
            return []
        if selector.startswith(("//", "/")):
            try:
                return doc.xpath(selector)
            except Exception:
                return []
        try:
            return doc.cssselect(selector)
        except Exception:
            return []

    def _sel(self, doc, expr: str):
        if not expr:
            return []
        for part in expr.split("&&"):
            out = self._sel_one(doc, part.strip())
            if out:
                return out
        return []

    def _sel_one(self, doc, expr: str):
        transform = None
        if "##" in expr:
            bits = expr.split("##")
            expr = bits[0]
            if len(bits) >= 2 and bits[1]:
                transform = (bits[1], bits[2] if len(bits) > 2 else "")

        accessor = "text"
        if "@" in expr:
            expr, accessor = expr.rsplit("@", 1)

        idx = None
        m = re.search(r"\.(-?\d+)$", expr)
        if m and not expr.endswith(")"):
            idx = int(m.group(1))
            expr = expr[: m.start()]

        els = self._pick(doc, expr)
        if idx is not None and els:
            try:
                els = [els[idx]]
            except IndexError:
                els = []

        out = []
        for el in els:
            if isinstance(el, str):
                out.append(el)
                continue
            if accessor in ("text", "ownText"):
                out.append(_txt(el))
            elif accessor == "textNodes":
                out.extend(x.strip() for x in (el.text_content() or "").split("\n") if x.strip())
            elif accessor == "html":
                out.append(LH.tostring(el, encoding="unicode"))
            elif accessor in ("href", "src"):
                out.append(el.get(accessor) or "")
            else:
                out.append(_txt(el))

        if transform:
            pat, repl = transform
            try:
                out = [re.sub(pat, repl, x) for x in out]
            except re.error:
                pass
        return [x for x in out if x]

    # ---- adapter API ----
    def discover(self, html: str, url: str, fetcher=None) -> Plan:
        doc = LH.fromstring(html)
        info = self.rule.get("ruleBookInfo") or {}
        title = (self._sel(doc, info.get("name", "")) or [""])[0]
        author = (self._sel(doc, info.get("author", "")) or [""])[0]
        intro = (self._sel(doc, info.get("intro", "")) or [""])[0]

        toc = self.rule.get("ruleToc") or {}
        list_sel = toc.get("chapterList", "")
        els = self._pick(doc, list_sel.split("@")[0].split("##")[0]) if list_sel else []
        url_expr = toc.get("chapterUrl", "href")

        urls, seen, titles = [], set(), {}
        for el in els:
            if isinstance(el, str):
                continue
            if url_expr in ("href", "@href"):
                href = el.get("href") or ""
            else:
                vals = self._sel(el, url_expr)
                href = vals[0] if vals else ""
            if not href:
                continue
            full = urljoin(url, href)
            if full not in seen:
                seen.add(full)
                urls.append(full)
                titles[full] = _txt(el)

        if not urls:
            return Plan("unsupported", title, author, "?", intro, [], False,
                        "rule không khớp TOC")
        return Plan("legado", title, author, "?", intro, urls, True,
                    f"legado rule: {self.rule.get('bookSourceName','?')}", chapter_titles=titles)

    def extract(self, html: str, url: str) -> list[str]:
        doc = LH.fromstring(html)
        content = (self.rule.get("ruleContent") or {}).get("content", "")
        vals = self._sel(doc, content)
        if not vals:
            return []
        # @textNodes trả nhiều dòng; @html trả 1 khối
        if len(vals) == 1 and ("<" in vals[0] or "\n" in vals[0]):
            raw = vals[0]
            raw = re.sub(r"(?i)<br\s*/?>", "\n", raw)
            raw = re.sub(r"<[^>]+>", "\n", raw)
            return [clean_para(x) for x in raw.split("\n") if clean_para(x)]
        return [clean_para(v) for v in vals if clean_para(v)]


ADAPTERS = {"linear": LinearReader(), "jieqi": Jieqi(), "biquge": Jieqi(),
            "generic": Generic()}


def get_adapter(name: str):
    return ADAPTERS.get(name, ADAPTERS["generic"])


def load_legado_rule(path: str) -> Legado | None:
    try:
        with open(path, encoding="utf-8") as f:
            rule = json.load(f)
        return Legado(rule)
    except Exception:
        return None
