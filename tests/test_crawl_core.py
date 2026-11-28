"""Test offline — không gọi mạng. Chạy: .venv/bin/python -m unittest discover tests"""
from __future__ import annotations
import base64
import unittest
from types import SimpleNamespace

from novelcrawl.sources import Config, Generic, best_text_container, paragraphs_from
from novelcrawl.text import build_blocks, build_segments, split_chapters
from novelcrawl.validate import validate


class FakeFetcher:
    def __init__(self, pages: dict[str, str]):
        self.pages = pages

    def get(self, url, referer=None, **kw):
        if url not in self.pages:
            raise RuntimeError("no page " + url)
        return SimpleNamespace(html=self.pages[url], final_url=url,
                               status=200, encoding="utf-8", challenge=False)


def toc_html(items: list[tuple[str, str]]) -> str:
    body = "".join(f'<li><a href="{h}">{t}</a></li>' for t, h in items)
    return f"<html><head><title>书_作者</title></head><body><ul>{body}</ul></body></html>"


class TestToc(unittest.TestCase):
    def test_newest_first_is_reversed(self):
        items = [(f"第{i}章", f"/c/{i}.html") for i in range(20, 0, -1)]
        plan = Generic().discover(toc_html(items), "https://x.test/book/1.html")
        self.assertEqual(plan.template, "generic-toc")
        self.assertTrue(plan.urls[0].endswith("/c/1.html"))
        self.assertTrue(plan.urls[-1].endswith("/c/20.html"))

    def test_latest_preview_does_not_steal_full_toc_order(self):
        items = [(f"第{i}章", f"/c/{i}.html") for i in range(20, 14, -1)]
        items += [(f"第{i}章", f"/c/{i}.html") for i in range(1, 21)]
        plan = Generic().discover(toc_html(items), "https://x.test/book/1.html")
        self.assertEqual(len(plan.urls), 20)
        self.assertTrue(plan.urls[0].endswith("/c/1.html"))
        self.assertTrue(plan.urls[-1].endswith("/c/20.html"))

    def test_volume_reset_keeps_distinct_urls(self):
        items = [(f"第{i}章", f"/v{v}/{i}.html") for v in [1, 2] for i in range(1, 8)]
        plan = Generic().discover(toc_html(items), "https://x.test/book/1.html")
        self.assertEqual(len(plan.urls), 14)
        self.assertTrue(plan.urls[6].endswith("/v1/7.html"))

    def test_onclick_js_toc_uses_sample_url(self):
        html = ("<html><body>"
                '<a href="/chapter/55/900.html">第3章</a>'
                '<div><a onclick="go(901);">第1章</a><a onclick="go(902);">第2章</a>'
                '<a onclick="go(903);">第4章</a><a onclick="go(904);">第5章</a>'
                '<a onclick="go(905);">第6章</a></div></body></html>')
        plan = Generic().discover(html, "https://x.test/book/55/")
        self.assertEqual(plan.template, "generic-toc")
        urls = plan.urls
        self.assertTrue(all(u.startswith("https://x.test/chapter/55/") for u in urls))
        self.assertIn("901", urls[0])

    def test_toc_link_followed_when_only_latest_chapters(self):
        book = ('<html><body><a href="/toc/7/">章节目录</a><div>'
                + "".join(f'<a href="/c/{i}.html">第{i}章</a>' for i in range(90, 96))
                + "</div></body></html>")
        full = toc_html([(f"第{i}章", f"/c/{i}.html") for i in range(1, 41)])
        plan = Generic().discover(book, "https://x.test/book/7.html",
                                  FakeFetcher({"https://x.test/toc/7/": full}))
        self.assertEqual(len(plan.urls), 40)


class TestExtract(unittest.TestCase):
    def test_base64_document_writeln(self):
        chunks = ["<p>" + "第一段内容比较长。" * 20 + "</p>",
                  "<p>" + "第二段，也是比较长的一句话。" * 20 + "</p>"]
        scripts = "".join(
            f"<script>document.writeln(fn('{base64.b64encode(c.encode()).decode()}'));</script>"
            for c in chunks)
        html = f'<html><body><div class="word_read"><h3>第1章</h3>{scripts}</div></body></html>'
        import lxml.html as LH
        paras = paragraphs_from(best_text_container(LH.fromstring(html)))
        self.assertEqual(paras[0], "第1章")
        self.assertEqual(len(paras), 3)
        self.assertTrue(paras[1].startswith("第一段内容"))
        self.assertTrue(paras[2].startswith("第二段"))

    def test_ancestor_wrapper_is_not_picked(self):
        import lxml.html as LH
        inner = "<p>" + "</p><p>".join(["正文内容很长很长。" * 8] * 6) + "</p>"
        html = (f'<html><body><div id="wrap"><div class="toolbar">导航 菜单</div>'
                f'<div id="txt">{inner}</div></div></body></html>')
        el = best_text_container(LH.fromstring(html))
        self.assertEqual(el.get("id"), "txt")


class TestCleanSplit(unittest.TestCase):
    def test_repeated_heading_across_pages_is_one_chapter(self):
        paras = ["第1章 开始", "第一段。", "第1章（第2页）", "第二段。",
                 "第2章 继续", "第三段。"]
        chs = split_chapters(paras)
        self.assertEqual(len(chs), 2)
        self.assertEqual(len(chs[0]["paras"]), 2)

    def test_author_note_is_cut(self):
        paras = ["第1章", "正文一。", "【作者有话说】", "今天三更"]
        chs = split_chapters(paras)
        self.assertEqual(chs[0]["paras"], ["正文一。"])
        self.assertIn("今天三更", chs[0]["note"])

    def test_noise_and_volume_removed(self):
        paras = ["第1章", "第一卷 风起", "正文一。", "本站所有小说为转载作品，请收藏本站。",
                 "传送门：排行榜单"]
        chs = split_chapters(paras)
        self.assertEqual(chs[0]["paras"], ["正文一。"])

    def test_blocks_never_cross_chapter(self):
        chs = split_chapters(["第1章", "甲。" * 40, "第2章", "乙。" * 40])
        segs = build_segments(chs, 1)
        blocks = build_blocks(segs)
        by_ch: dict[int, str] = {}
        for b in blocks:
            self.assertEqual(by_ch.setdefault(b["chapter_idx"], b["block_id"]), b["block_id"])
            self.assertNotIn("乙", b["zh"]) if b["chapter_idx"] == 1 else None


class TestValidate(unittest.TestCase):
    def _mk(self, nums):
        return [{"idx": i, "num": n, "title": f"第{n}章", "paras": ["正文。" * 30], "note": ""}
                for i, n in enumerate(nums, 1)]

    def test_gap_reported_as_summary(self):
        r = validate({"title": "t"}, self._mk([1, 2, 5, 6]), [])
        gap = [e for e in r["errors"] if e.startswith("GAP")]
        self.assertTrue(gap)
        self.assertEqual(r["missing_chapters"], 2)

    def test_num_reset_is_warning_not_error(self):
        r = validate({"title": "t"}, self._mk([1, 2, 3, 1, 2]), [])
        self.assertFalse([e for e in r["errors"] if e.startswith("GAP")])
        self.assertTrue([w for w in r["warnings"] if w.startswith("NUM_RESET")])


class TestConfigAdapter(unittest.TestCase):
    def test_config_follows_toc_and_builds_chapter_urls(self):
        book = "<html><body><h1>无名书</h1><p>作者：张三</p></body></html>"
        toc = ('<html><body><ul class="lst">'
               + "".join(f'<li><a onclick="open(88{i})">第{i}章</a></li>' for i in range(1, 9))
               + "</ul></body></html>")
        cfg = Config({"host": "x.test", "toc_url": "https://x.test/book/{book}/1.html",
                      "chapter_url": "https://x.test/c/{book}/{id}.html",
                      "toc": "ul.lst a", "content": "#txt", "title": "h1"})
        f = FakeFetcher({"https://x.test/book/4321/1.html": toc})
        plan = cfg.discover(book, "https://x.test/book/4321.html", f)
        self.assertEqual(plan.template, "config")
        self.assertEqual(len(plan.urls), 8)
        self.assertEqual(plan.urls[0], "https://x.test/c/4321/881.html")
        self.assertEqual(plan.title, "无名书")


if __name__ == "__main__":
    unittest.main()
