"""Correctness requirements from crawler review; known failures intentionally return nonzero.
Run from repo root: .venv/bin/python qa/crawler-review-2026-11-27/test_review_regressions.py
Uses temp directories and synthetic pages only; production code/data are not changed.
"""
import base64
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import lxml.html as LH
from openpyxl import load_workbook
from novelcrawl import db as D, pipeline as P
from novelcrawl.fetch import Fetcher, Page, _decode
from novelcrawl.sources import Config, Generic, Legado, LinearReader, paragraphs_from
from novelcrawl.text import build_blocks, build_segments, cn2int, split_chapters
from novelcrawl.export_xlsx import export
from novelcrawl.validate import validate

PROSE = '她走进房间，看着桌上的书，终于明白了事情的经过。' * 30

class Fetch:
    def __init__(self,pages): self.pages=pages; self.calls=[]
    def get(self,url,**kw):
        self.calls.append(url)
        html=self.pages[url]
        if isinstance(html,Exception):raise html
        return Page(url,url,200,html,'utf-8',False,len(html))

def chapter(n,body=None,nav=''):
    return '<h1>第%d章</h1><div id="story"><p>%s</p></div>%s' % (n,body or PROSE,nav)

def toc(nums,next_url=None):
    return '<h1>测试书</h1><ul>'+''.join('<a href="/c/%d">第%d章</a>'%(n,n) for n in nums)+'</ul>'+('<a class="next" href="%s">下一页</a>'%next_url if next_url else '')

class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.out=self.temp.name;self.d=D.DB(self.out+'/crawl.db')
        self.url='https://origin.invalid/book/123.html';self.jid=self.d.create_job(self.url)

    def prepare(self,urls,follow=True):
        folder=Path(P._job_dir(self.out,self.jid))
        (folder/'plan.json').write_text(json.dumps({'template':'config','title':'测试书','author':'甲',
            'status':'完结','url':self.url,'follow_next':follow,'adapter_config':{'content':'#story'}}))
        self.d.set_tasks(self.jid,urls)

    def runjob(self,f):
        with contextlib.redirect_stderr(io.StringIO()):P.run_job(self.jid,self.d,f,self.out)
        return self.d.job(self.jid)

    def test_CR01_mixed_direct_and_p_text_is_lossless(self):
        """CR01: direct text and tails must survive alongside >=3 p elements."""
        html='<div>正文开头。<p>段落甲。</p>中间正文。<p>段落乙。</p><p>段落丙。</p>最后正文。</div>'
        text=''.join(paragraphs_from(LH.fromstring(html)))
        self.assertIn('中间正文',text,repr(text))
        self.assertIn('最后正文',text)

    def test_CR02_entities_are_decoded(self):
        """CR02: <br>-based fallback must decode HTML entities."""
        result=paragraphs_from(LH.fromstring('<div>甲&amp;乙。<br>他说：&lt;结束&gt;。</div>'))
        self.assertEqual(result,['甲&乙。','他说：<结束>。'])

    def test_CR03_mixed_payload_and_visible_prose_survive(self):
        """CR03: decoded JS payload must not replace unrelated visible prose."""
        payload=base64.b64encode(('<p>'+PROSE+'</p>').encode()).decode()
        html='<div><p>必须保留的开场。</p><script>document.writeln(fn("'+payload+'"));</script><p>必须保留的结尾。</p></div>'
        result=''.join(paragraphs_from(LH.fromstring(html)))
        self.assertIn('必须保留的开场',result)
        self.assertIn('必须保留的结尾',result)

    def test_CR04_noise_filter_does_not_delete_real_dialogue(self):
        """CR04: real dialogue containing ad-like text must not be deleted."""
        body='他说：“请大家收藏这本书，那是她唯一留下的东西。”'
        result=split_chapters(['第1章',body,'她点了点头。'])
        self.assertIn(body,result[0]['paras'])

    def test_CR05_extra_heading_requires_structural_boundary(self):
        """CR05: prose beginning 尾声 is not automatically an extra chapter."""
        result=split_chapters(['第1章','她继续弹琴。','尾声渐渐消散，她终于放下了手。'])
        self.assertEqual(len(result),1,repr([c['title'] for c in result]))

    def test_CR06_digit_by_digit_chinese_numerals(self):
        """CR06: Chinese digit sequence 一〇一 should mean 101."""
        self.assertEqual(cn2int('一〇一'),101)

    def test_CR07_short_descending_toc_is_ordered(self):
        """CR07: 5 chapter newest-first TOC must still start at chapter 1."""
        plan=Generic().discover(toc(range(5,0,-1)),self.url)
        self.assertTrue(plan.urls[0].endswith('/1'),repr(plan.urls))

    def test_CR08_descending_paginated_toc_is_globally_ordered(self):
        """CR08: sort entire paginated TOC, not each page separately."""
        f=Fetch({'https://origin.invalid/toc2':toc(range(6,0,-1))})
        plan=Config({'toc':'ul a','toc_next':'a.next'}).discover(toc(range(12,6,-1),'/toc2'),self.url,f)
        self.assertEqual([int(u.rsplit('/',1)[1]) for u in plan.urls],list(range(1,13)))

    def test_CR09_linear_reader_keeps_current_body_page(self):
        """CR09: current linear-reader page containing prose must be retained."""
        html='<h1 class="article-title">测试_甲【完结】</h1><article class="article-content"><p>第1章</p><p>'+PROSE+'</p></article><a href="book_2.html">第2页</a>'
        plan=LinearReader().discover(html,'https://origin.invalid/book.html')
        self.assertIn('https://origin.invalid/book.html',plan.urls)

    def test_CR10_pagination_cycle_is_not_success(self):
        """CR10: cycle in a next-page chain must report incomplete rather than done."""
        u='https://origin.invalid/c1';self.prepare([u])
        j=self.runjob(Fetch({u:chapter(1,nav='<a href="/c1">下一页</a>')}))
        self.assertNotEqual(j['state'],D.DONE,'cycle was silently accepted as complete')

    def test_CR11_last_task_without_heading_is_detected(self):
        """CR11: 2 chapter tasks must not silently merge into 1 successful chapter."""
        urls=['https://origin.invalid/c1','https://origin.invalid/c2'];self.prepare(urls)
        j=self.runjob(Fetch({urls[0]:chapter(1),urls[1]:'<div id="story"><p>'+PROSE+'</p></div>'}))
        self.assertTrue(j['state']!=D.DONE or j['chapters']==2,repr(j))

    def test_CR12_duplicate_content_is_flagged(self):
        """CR12: identical chapter bodies across distinct titles should raise a flag."""
        chs=split_chapters(['第1章',PROSE,'第2章',PROSE])
        report=validate({'title':'测试'},chs,[])
        self.assertTrue(any('DUPLICATE_CONTENT' in x for x in report['errors']+report['warnings']),repr(report))

    def test_CR13_paywall_placeholder_not_accepted_as_story(self):
        """CR13: 200-OK login/payment placeholder is not a successfully crawled chapter."""
        u='https://origin.invalid/c1';self.prepare([u])
        j=self.runjob(Fetch({u:chapter(1,'本章节为付费内容，请登录后购买阅读全文。'*30)}))
        self.assertNotEqual(j['state'],D.DONE,repr(j))

    def test_CR14_title_cannot_escape_books_directory(self):
        """CR14: source title must never become path traversal in output paths."""
        books=Path(self.out,'books')
        output=books/(P.slug('../escape')+'-'+self.jid)
        self.assertTrue(output.resolve().is_relative_to(books.resolve()),str(output.resolve()))

    def test_CR15_resume_recovers_missing_done_artifact(self):
        """CR15: missing artifact of a done task must be refetched by resume."""
        u='https://origin.invalid/c1';self.prepare([u]);self.d.mark_task(self.jid,1,'done')
        self.d.set_state(self.jid,D.INTERRUPTED);f=Fetch({u:chapter(1)})
        j=self.runjob(f)
        self.assertEqual(j['state'],D.DONE,'calls='+repr(f.calls)+' error='+str(j['error']))
        self.assertEqual(f.calls,[u])

    def test_CR16_broken_cache_does_not_permanently_poison_url(self):
        """CR16: corrupt gzip cache should invalidate/refetch, not fail before network."""
        f=Fetcher(self.out+'/raw');body,meta=f._paths(self.url);Path(body).write_bytes(b'not gzip')
        try:
            with patch('novelcrawl.fetch.urllib.request.urlopen') as network:
                f.get(self.url)
        except Exception as e:
            self.assertTrue(network.called,'network was never attempted: '+repr(e))

    def test_CR17_open_primary_breaker_can_use_mirror(self):
        """CR17: open breaker for primary should still allow healthy mirror."""
        f=Fetcher(self.out+'/raw');f._mirrors={'origin.invalid':['mirror.invalid']}
        for _ in range(5):f.breaker.fail('origin.invalid')
        with patch('novelcrawl.fetch.urllib.request.urlopen') as network:
            try:f.get(self.url)
            except RuntimeError:pass
        self.assertTrue(network.called,'returned before mirror fallback')

    def test_CR18_big5_without_charset_is_not_garbled(self):
        """CR18: valid Big5 with missing charset must not be guessed as GB18030."""
        text='這是一段繁體中文小說內容，測試編碼。'
        decoded,encoding=_decode(text.encode('big5'),'text/html')
        self.assertEqual(decoded,text,'encoding='+encoding)

    def test_CR19_xlsx_source_is_text_not_formula(self):
        """CR19: source starting with = must stay literal in XLSX."""
        chs=split_chapters(['第1章','=1+1',PROSE]);segs=build_segments(chs,1);blocks=build_blocks(segs)
        path=self.out+'/export.xlsx';export(path,SimpleNamespace(title='测试',author='甲',status='完结',url=self.url),chs,segs,blocks,validate({'title':'测试'},chs,segs))
        w=load_workbook(path);self.addCleanup(w.close)
        self.assertEqual(w['segments']['F2'].data_type,'s','formula='+str(w['segments']['F2'].value))

    def test_CR20_export_provenance_is_actual_origin(self):
        """CR20: a non-52shuku crawl must not be labelled 52shuku."""
        chs=split_chapters(['第1章',PROSE]);segs=build_segments(chs,1);blocks=build_blocks(segs)
        path=self.out+'/export.xlsx';export(path,SimpleNamespace(title='测试',author='甲',status='完结',url=self.url),chs,segs,blocks,validate({'title':'测试'},chs,segs))
        w=load_workbook(path);self.addCleanup(w.close)
        self.assertNotEqual(w['segments']['I2'].value,'52shuku')

    def test_CR21_explicit_content_selector_should_not_silently_fallback(self):
        """CR21: broken explicit selector must not silently extract another container."""
        result=Config({'content':'#does-not-exist'}).extract('<h1>第1章</h1><div id="other"><p>'+PROSE+'</p></div>',self.url)
        self.assertEqual(result,[],'explicit config was silently ignored')

    def test_CR22_legado_nested_link_accessor_works(self):
        """CR22: supported CSS chapterUrl a@href must work on selected li wrappers."""
        rule={'ruleToc':{'chapterList':'li','chapterUrl':'a@href'}}
        plan=Legado(rule).discover('<ul><li><a href="/c1">第1章</a></li></ul>',self.url)
        self.assertEqual(plan.urls,['https://origin.invalid/c1'])

    def test_CR23_generic_toc_excludes_unrelated_sidebar(self):
        """CR23: unrelated sidebar chapter links must not join selected book TOC."""
        main=''.join('<a href="/current/%d">第%d章</a>'%(i,i) for i in range(1,7))
        other=''.join('<a href="/other/%d">第%d章</a>'%(i,i) for i in range(1,7))
        html='<html><head><title>测试书</title></head><body><main><ul id="chapters">'+main+'</ul></main><aside>'+other+'</aside></body></html>'
        plan=Generic().discover(html,self.url)
        self.assertEqual(len(plan.urls),6,repr(plan.urls))
        self.assertTrue(all('/current/' in u for u in plan.urls))

    def test_control_normal_config_job(self):
        u='https://origin.invalid/c1';self.prepare([u]);j=self.runjob(Fetch({u:chapter(1)}))
        self.assertEqual(j['state'],D.DONE)
        self.assertEqual(j['chapters'],1)

    def test_control_failed_fetch_not_done(self):
        u='https://origin.invalid/c1';self.prepare([u]);j=self.runjob(Fetch({u:RuntimeError('network down')}))
        self.assertEqual(j['state'],D.FAILED)

if __name__=='__main__':
    folder=Path(__file__).parent
    with (folder/'regression-results.txt').open('w') as out:
        result=unittest.TextTestRunner(stream=out,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(ReviewTests))
    summary={'tests':result.testsRun,'failures':[{'test':t.id(),'traceback':tb} for t,tb in result.failures],
             'errors':[{'test':t.id(),'traceback':tb} for t,tb in result.errors]}
    (folder/'regression-results.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2))
    print('REVIEW REGRESSIONS:',result.testsRun,'tests;',len(result.failures),'failures;',len(result.errors),'errors')
    for t,tb in result.failures+result.errors:print(t.id().split('.')[-1],tb.splitlines()[-1])
    sys.exit(0 if result.wasSuccessful() else 1)
