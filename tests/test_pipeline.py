"""Regression tests for checkpoints, extraction selection and incomplete output."""
import gzip
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from novelcrawl import db as D, pipeline as P
from novelcrawl.fetch import Fetcher
from novelcrawl.text import split_chapters


class Fetch:
    def __init__(self, pages, callback=None):
        self.pages, self.calls, self.callback = pages, [], callback

    def get(self, url, **kwargs):
        self.calls.append(url)
        if self.callback:
            self.callback(url)
        html = self.pages[url]
        if isinstance(html, Exception):
            raise html
        return SimpleNamespace(html=html, final_url=url, status=200,
                               bytes=len(html), challenge=False)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = self.tmp.name
        self.d = D.DB(str(Path(self.out) / 'crawl.db'))
        self.url = 'https://test.invalid/book/123.html'
        self.jid = self.d.create_job(self.url)

    def plan(self, urls):
        jdir = Path(P._job_dir(self.out, self.jid))
        plan = dict(template='config', title='测试', author='作家', status='完结',
                    url=self.url, follow_next=True,
                    adapter_config={'content': '#story'})
        (jdir / 'plan.json').write_text(json.dumps(plan))
        self.d.set_tasks(self.jid, urls)

    def test_recovery_preserves_done_tasks_and_config_snapshot(self):
        urls = ['https://test.invalid/1', 'https://test.invalid/2']
        self.plan(urls)
        page = Path(P._page_path(P._job_dir(self.out, self.jid), 1))
        page.write_text(json.dumps({'paras': ['第1章', '这是足够长的中文正文。' * 40]}))
        self.d.mark_task(self.jid, 1, 'done')
        self.d.set_state(self.jid, D.CRAWLING)
        self.d.recover_on_start()
        f = Fetch({urls[1]: '<h1>第2章</h1><div id="story"><p>' + '这是足够长的后续正文。' * 40 + '</p></div>'})
        P.run_job(self.jid, self.d, f, self.out)
        self.assertEqual(f.calls, [urls[1]])
        self.assertEqual(self.d.job(self.jid)['state'], D.DONE)
        self.assertEqual(self.d.job(self.jid)['chapters'], 2)

    def test_failed_page_produces_failed_job_with_reviewable_export(self):
        urls = ['https://test.invalid/1', 'https://test.invalid/2']
        self.plan(urls)
        f = Fetch({urls[0]: '<h1>第1章</h1><div id="story"><p>' + '这是足够长的中文正文。' * 40 + '</p></div>',
                   urls[1]: RuntimeError('network down')})
        P.run_job(self.jid, self.d, f, self.out)
        j = self.d.job(self.jid)
        self.assertEqual(j['state'], D.FAILED)
        self.assertTrue(Path(j['xlsx_path']).exists())
        report = json.loads(Path(j['xlsx_path']).with_name('qa.json').read_text())
        self.assertEqual(report['missing_pages'], [2])
        self.assertEqual(self.d.task_stats(self.jid)['failed'], 1)

    def test_pause_then_resume_does_not_fetch_completed_page(self):
        urls = ['https://test.invalid/1', 'https://test.invalid/2']
        self.plan(urls)
        f = Fetch({u: '<div id="story"><p>第%d章</p><p>%s</p></div>' % (i, '这是足够长的中文正文。' * 40)
                   for i, u in enumerate(urls, 1)},
                  lambda u: self.d.set_state(self.jid, D.PAUSED))
        P.run_job(self.jid, self.d, f, self.out)
        self.assertEqual(self.d.state_of(self.jid), D.PAUSED)
        self.assertEqual(self.d.job(self.jid)['pages_done'], 1)
        f.callback = None
        self.d.set_state(self.jid, D.CRAWLING)
        P.run_job(self.jid, self.d, f, self.out)
        self.assertEqual(f.calls, urls)
        self.assertEqual(self.d.state_of(self.jid), D.DONE)

    def test_subpage_relative_urls_use_current_page(self):
        root = 'https://test.invalid/chapter/123/999.html'
        self.plan([root])
        f = Fetch({root: '<div id="story"><h1>第1章</h1><p>甲。</p></div><a href="999/1.html">下一章</a>',
                   root[:-5] + '/1.html': '<div id="story"><p>乙。</p></div><a href="2.html">下一页</a>',
                   root[:-5] + '/2.html': '<div id="story"><p>丙。</p></div>'})
        P.crawl(self.jid, self.d, f, self.out)
        page = json.loads(Path(P._page_path(P._job_dir(self.out, self.jid), 1)).read_text())
        self.assertEqual(page['paras'], ['第1章', '甲。', '乙。', '丙。'])

    def test_cached_gbk_decodes_identically(self):
        f = Fetcher(str(Path(self.out) / 'raw'))
        body, meta = f._paths(self.url)
        with gzip.open(body, 'wb') as stream:
            stream.write('中文测试'.encode('gb18030'))
        Path(meta).write_text(json.dumps({'encoding': 'gb18030'}))
        self.assertEqual(f.get(self.url).html, '中文测试')

    def test_embedded_heading_ends_author_note_across_page_labels(self):
        chapters = split_chapters(['第1节（第1页）', '前言', '☆、01开始', '甲。',
                                   '作者有话要说：谢谢', '第2节（第1页）', '☆、02继续', '乙。'])
        self.assertEqual([c['num'] for c in chapters], [1, 2])
        self.assertEqual(chapters[1]['paras'], ['乙。'])
        self.assertNotIn('乙', chapters[0]['note'])


if __name__ == '__main__':
    unittest.main()

class DiscoveryTests(unittest.TestCase):
    def test_config_paginated_toc(self):
        from novelcrawl.sources import Config
        first = '<h1>测试书</h1><ul><a href="/1.html">第1章</a></ul><a class="next" href="/toc2">下一页</a>'
        second = '<ul><a href="/2.html">第2章</a></ul><a class="next" href="/toc1">上一页</a>'
        f = Fetch({'https://test.invalid/toc2': second})
        plan = Config({'toc': 'ul a', 'toc_next': 'a.next'}).discover(first, 'https://test.invalid/toc1', f)
        self.assertEqual(plan.urls, ['https://test.invalid/1.html', 'https://test.invalid/2.html'])
        self.assertEqual(len(f.calls), 1)

    def test_one_page_book(self):
        from novelcrawl.sources import Generic
        html = '<title>测试书</title><article><h1>第1章</h1><p>' + '正文内容足够长。' * 100 + '</p></article>'
        plan = Generic().discover(html, 'https://test.invalid/book')
        self.assertEqual(plan.urls, ['https://test.invalid/book'])
        self.assertEqual(plan.template, 'generic-single')
