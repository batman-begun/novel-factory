"""Content integrity and recovery cases added while fixing the crawler review."""
import contextlib
import gzip
import io
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from novelcrawl import db as D, pipeline as P
from novelcrawl.fetch import Fetcher, Page, CircuitOpen, _decode
from novelcrawl.sources import paragraphs_from, toc_candidates, Config
import lxml.html as LH

PROSE = '她走进房间，看着桌上的书，终于明白了事情的经过。' * 30


class Fetch:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, url, **kw):
        self.calls.append(url)
        value = self.pages[url]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, Page):
            return value
        return Page(url, url, 200, value, 'utf-8', False, len(value))


class Response(io.BytesIO):
    headers = {'Content-Type': 'text/html; charset=utf-8'}
    status = 200

    def geturl(self):
        return 'https://mirror.invalid/c1'


class Improvements(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        self.db = D.DB(str(self.out / 'crawl.db'))
        self.url = 'https://origin.invalid/c1'
        self.jid = self.db.create_job(self.url)

    def prepare(self, urls=None, **kw):
        plan = dict(template='config', title='测试书', author='甲', status='完结',
                    url=self.url, follow_next=True, adapter_config={'content': '#story'})
        plan.update(kw)
        P._atomic_json(Path(P._job_dir(str(self.out), self.jid), 'plan.json'), plan)
        self.db.set_tasks(self.jid, urls or [self.url])

    def runjob(self, fetch):
        with contextlib.redirect_stderr(io.StringIO()):
            P.run_job(self.jid, self.db, fetch, str(self.out))
        return self.db.job(self.jid)

    def test_navigation_removed_without_losing_adjacent_tail(self):
        html = '<article>开头。<p>正文。</p><div class="pagination2"><a>目录</a> 下一页</div>结尾。</article>'
        self.assertEqual(paragraphs_from(LH.fromstring(html)), ['开头。', '正文。', '结尾。'])

    def test_suggested_toc_selector_is_usable_by_config(self):
        html = '<h1>测试书</h1><ul id="toc">' + ''.join(
            f'<a href="/{i}">第{i}章</a>' for i in range(1, 7)) + '</ul>'
        selector = toc_candidates(html)[0]['selector']
        self.assertEqual(len(Config({'toc': selector}).discover(html, self.url).urls), 6)

    def test_quoted_login_dialogue_is_kept(self):
        P._check_access(['第1章', '他说：“请先登录后阅读。”她点了点头。'])
        with self.assertRaisesRegex(RuntimeError, 'CONTENT_BLOCKED'):
            P._check_access(['第1章', '本章节为付费内容，请登录后购买阅读全文。' * 30])

    def test_missing_heading_uses_catalog_label_with_warning(self):
        self.prepare(chapter_titles={self.url: '第1章 起点'})
        j = self.runjob(Fetch({self.url: '<div id="story"><p>' + PROSE + '</p></div>'}))
        self.assertEqual(j['state'], D.DONE)
        qa = json.loads(Path(j['xlsx_path']).with_name('qa.json').read_text())
        self.assertEqual(qa['inferred_headings'], [1])

    def test_catalog_heading_mismatch_fails(self):
        self.prepare(chapter_titles={self.url: '第1章'})
        j = self.runjob(Fetch({self.url: '<div id="story"><h1>第9章</h1><p>' + PROSE + '</p></div>'}))
        self.assertEqual(j['state'], D.FAILED)
        self.assertIn('CHAPTER_MISMATCH', self.db.tasks(self.jid)[0]['error'])

    def test_continuation_provenance_reaches_every_output(self):
        self.prepare()
        nxt = 'https://origin.invalid/c1/page2'
        f = Fetch({self.url: '<div id="story"><h1>第1章</h1><p>' + PROSE + '</p></div><a href="/c1/page2">下一页</a>',
                   nxt: '<div id="story"><p>' + PROSE + '</p></div>'})
        j = self.runjob(f)
        root = Path(j['xlsx_path']).parent
        segs = [json.loads(x) for x in (root / 'segments.jsonl').read_text().splitlines()]
        self.assertEqual([s['src'] for s in segs], [self.url, nxt])
        chapters = [json.loads(x) for x in (root / 'chapters.jsonl').read_text().splitlines()]
        self.assertEqual(chapters[0]['source_urls'], [self.url, nxt])
        from noveltranslate.core import source_snapshot
        self.assertEqual(source_snapshot(root)['quality']['status'], 'checked')

    def test_single_reader_is_partial_and_downstream_needs_acceptance(self):
        self.prepare(template='generic-single', adapter_config=None,
                     unit_kind='single', completeness='unknown', follow_next=False)
        j = self.runjob(Fetch({self.url: '<article><h1>第1章</h1><p>' + PROSE + '</p></article>'}))
        self.assertEqual((j['state'], j['completeness']), (D.PARTIAL, 'unknown'))
        from noveltranslate.core import source_snapshot
        source = source_snapshot(Path(j['xlsx_path']).parent)
        self.assertEqual(source['quality']['status'], 'errors')
        self.assertTrue(any('COMPLETENESS_UNKNOWN' in x for x in source['quality']['errors']))

    def test_corrupt_done_artifact_refetched(self):
        self.prepare()
        Path(P._page_path(P._job_dir(str(self.out), self.jid), 1)).write_text('{invalid')
        self.db.mark_task(self.jid, 1, 'done')
        f = Fetch({self.url: '<div id="story"><h1>第1章</h1><p>' + PROSE + '</p></div>'})
        self.assertEqual(self.runjob(f)['state'], D.DONE)
        self.assertEqual(f.calls, [self.url])

    def test_circuit_stops_without_burning_pending_task_attempts(self):
        self.prepare(urls=[self.url, self.url + '/second'])
        f = Fetch({self.url: CircuitOpen('CIRCUIT_OPEN')})
        j = self.runjob(f)
        self.assertEqual(j['state'], D.FAILED)
        self.assertEqual(f.calls, [self.url])
        self.assertEqual([(t['state'], t['attempts']) for t in self.db.tasks(self.jid)], [('pending', 0)] * 2)

    def test_next_catalogued_task_is_not_duplicated_as_continuation(self):
        nxt = self.url + '/next'
        self.prepare(urls=[self.url, nxt])
        f = Fetch({self.url: '<div id="story"><h1>第1章</h1><p>' + PROSE + '</p></div><a href="' + nxt + '">下一页</a>',
                   nxt: '<div id="story"><h1>第2章</h1><p>' + PROSE + '</p></div>'})
        j = self.runjob(f)
        self.assertEqual(j['state'], D.DONE)
        self.assertEqual(j['chapters'], 2)
        self.assertEqual(f.calls, [self.url, nxt])

    def test_bad_metadata_cache_refetches(self):
        f = Fetcher(str(self.out / 'raw'), delay=0, retries=1)
        body, meta = f._paths(self.url)
        Path(body).write_bytes(gzip.compress(b'old'))
        Path(meta).write_text('{bad')
        with patch('novelcrawl.fetch.urllib.request.urlopen', return_value=Response('正文内容。'.encode())) as net:
            self.assertEqual(f.get(self.url).html, '正文内容。')
        self.assertEqual(net.call_count, 1)
        self.assertTrue(f.get(self.url).from_cache)

    def test_concurrent_cache_fetch_is_serialized(self):
        f = Fetcher(str(self.out / 'raw'), delay=0, retries=1)
        with patch('novelcrawl.fetch.urllib.request.urlopen', side_effect=lambda *a, **kw: Response('正文。'.encode())) as net:
            with ThreadPoolExecutor(max_workers=8) as pool:
                pages = list(pool.map(lambda _: f.get(self.url), range(8)))
        self.assertEqual(net.call_count, 1)
        self.assertTrue(all(p.html == '正文。' for p in pages))

    def test_open_origin_uses_real_mirror_response(self):
        f = Fetcher(str(self.out / 'raw'), delay=0, retries=1)
        f._mirrors = {'origin.invalid': ['mirror.invalid']}
        for _ in range(5):
            f.breaker.fail('origin.invalid')
        with patch('novelcrawl.fetch.urllib.request.urlopen', return_value=Response('镜像正文。'.encode())) as net:
            page = f.get(self.url)
        self.assertEqual(net.call_args[0][0].full_url, 'https://mirror.invalid/c1')
        self.assertEqual((page.url, page.final_url), (self.url, 'https://mirror.invalid/c1'))
        f.reset_hosts([self.url])
        self.assertTrue(f.breaker.ok('origin.invalid'))

    def test_encoding_gb18030_and_utf8_stale_header(self):
        text = '这是一段简体中文小说内容，测试编码。'
        self.assertEqual(_decode(text.encode('gb18030'), 'text/html')[0], text)
        self.assertEqual(_decode(text.encode(), 'text/html; charset=gbk')[0], text)

    def test_dedup_is_atomic_and_independent_of_job_list_limit(self):
        self.db.set_state(self.jid, D.PAUSED)
        for i in range(55):
            self.db.create_job('https://other.invalid/' + str(i))
        with ThreadPoolExecutor(max_workers=6) as pool:
            result = list(pool.map(lambda _: self.db.create_or_reuse(self.url), range(6)))
        self.assertEqual(result, [(self.jid, False)] * 6)
        self.assertEqual(len(self.db.jobs()), 56)
        self.assertEqual(len(self.db.jobs(limit=10, offset=50)), 6)

    def test_db_migrates_existing_jobs_without_dropping_them(self):
        path = self.out / 'old.db'
        with sqlite3.connect(path) as conn:
            conn.executescript(D.DDL)
            conn.execute('INSERT INTO jobs(id,url,state,created_at,updated_at) VALUES(?,?,?,?,?)', ('old', self.url, 'done', 0, 0))
        db = D.DB(str(path))
        self.assertEqual(db.job('old')['completeness'], 'unknown')

    def test_oversized_xlsx_cell_never_silently_truncates_source(self):
        self.prepare()
        text = PROSE * 60
        j = self.runjob(Fetch({self.url: '<div id="story"><h1>第1章</h1><p>' + text + '</p></div>'}))
        self.assertEqual(j['state'], D.FAILED)
        self.assertIn('XLSX_CELL_LIMIT', j['error'])
        self.assertIsNone(j['xlsx_path'])
        source = next((self.out / 'books').glob('*/segments.jsonl'))
        self.assertEqual(json.loads(source.read_text())['zh'], text)
        qa = json.loads(source.with_name('qa.json').read_text())
        self.assertTrue(any('EXPORT_FAILED' in e for e in qa['errors']))

    def test_legacy_adapter_reuses_lossless_reader(self):
        from novelcrawl.adapter_52shuku import parse_book_page, parse_reading_page
        html = '<h1 class="article-title">测试_甲【完结】</h1><article class="article-content">开头。<p>第1章</p><p>正文。</p>结尾。</article><a href="c1_2.html">第2页</a>'
        self.assertEqual(parse_reading_page(html), ['开头。', '第1章', '正文。', '结尾。'])
        self.assertEqual(parse_book_page(html, self.url + '.html').page_urls[0], self.url + '.html')


if __name__ == '__main__':
    unittest.main()
