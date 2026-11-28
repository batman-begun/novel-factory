"""User-journey regressions found during the no-LLM review (2026-11-27)."""
from __future__ import annotations

import json
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree
import zipfile
from copy import deepcopy

import test_translate as fixtures
from test_translate import VI
from noveltranslate.core import Glossary, Invalid, Settings, canonical, source_snapshot, validate_deltas
from noveltranslate.engine import Engine, Manager, audit_results, request_for
from noveltranslate.export import export_run
from noveltranslate.providers import HTTPProvider, Profile, ProviderError, Reply, _retry_seconds


# Reuse fixtures/setup only, not the original test class's methods.
class JourneyCase(unittest.TestCase):
    setUp = fixtures.PipelineCase.setUp
    create = fixtures.PipelineCase.create

    def test_pause_cannot_erase_provider_cooldown(self):
        rid=self.create()
        def limited(request):
            raise ProviderError('HTTP_429',quota=True,retryable=True,retry_after=120)
        self.fake.hook=limited;self.engine.run(rid)
        deadline=self.store.run(rid)['retry_at']
        self.store.control(rid,'pause')
        self.assertEqual(self.store.run(rid)['retry_at'],deadline)
        with self.assertRaises(Invalid):self.store.control(rid,'resume')

    def test_retry_only_problem_unit_does_not_require_unlocking_good_sibling(self):
        rid=self.create();self.engine.run(rid);aid=self.store.create_audit(rid,self.profile)
        once=[True]
        def issue(request):
            if request['stage']=='audit' and once[0]:
                once[0]=False
                ids=[t['unit_id'] for t in request['input']['target']]
                return Reply({'checked_unit_ids':ids,'corrections':[],
                              'issues_unresolved':[{'unit_id':ids[0],'reason':'Cần đối chiếu'}],
                              'context_delta':[]},'stop',model='fake')
        self.fake.hook=issue;self.engine.run(aid)
        values=self.store.revisions(aid)
        bad=next(r for r in values if r['unresolved'])
        good=next(r for r in values if r['unit_id']!=bad['unit_id'] and r['ordinal']==bad['ordinal']+1)
        self.store.lock(good['id']);count=len(self.fake.calls)
        self.store.control(aid,'retry_failed');self.engine.run(aid)
        self.assertEqual(self.store.run(aid)['state'],'completed')
        retried=[t['unit_id'] for r in self.fake.calls[count:] for t in r['input']['target']]
        self.assertEqual(retried,[bad['unit_id']])
        self.assertEqual(next(r for r in self.store.revisions(aid) if r['unit_id']==good['unit_id'])['id'],good['id'])

    def test_retry_export_remains_a_draft_until_work_is_finished(self):
        rid=self.create();self.engine.run(rid)
        # A stopped worker was asked to redo a task whose old result still exists.
        with self.store.connection() as c:
            c.execute("UPDATE runs SET state='failed' WHERE id=?",(rid,))
            c.execute("UPDATE tasks SET state='failed' WHERE id=(SELECT id FROM tasks WHERE run_id=? ORDER BY position LIMIT 1)",(rid,))
        self.store.control(rid,'retry_failed')
        with self.assertRaises(Invalid):export_run(self.store,rid,self.root/'old-as-final.txt')
        manifest=export_run(self.store,rid,self.root/'draft.jsonl',allow_partial=True)
        self.assertTrue(manifest['draft'])

    def test_invalid_glossary_priority_rejected_before_a_generation(self):
        with self.assertRaises(Invalid):
            self.create(glossary=Glossary([{'id':'bad','pattern':'anh','replacement':'cậu','priority':'high'}]))
        self.assertFalse(self.fake.calls)

    def test_glossary_configuration_error_does_not_consume_three_generations(self):
        rid=self.create(glossary=Glossary([{'id':'one','pattern':'Lục Hiên','replacement':'A'},
                                          {'id':'two','pattern':'A','replacement':'B'}]))
        self.engine.run(rid)
        self.assertEqual(len(self.fake.calls),1)
        self.assertEqual(self.store.run(rid)['state'],'failed')
        self.assertIn('GLOSSARY',self.store.run(rid)['error'])

    def test_optional_bad_delta_cannot_crash_or_discard_valid_translation(self):
        once=[True]
        def bad_delta(request):
            if once[0]:
                once[0]=False
                return Reply({'translations':[{'unit_id':t['unit_id'],'paragraphs_vi':[VI[p] for p in t['source_paragraphs']]}
                                              for t in request['input']['target']],
                              'context_delta':[{'key':'x','kind':'entity','aliases':['陆轩'],'value':'Lục Hiên',
                                                'evidence':{'unit_id':[], 'quote':'陆轩'}}]},'stop',model='fake')
        self.fake.hook=bad_delta;rid=self.create();self.engine.run(rid)
        self.assertEqual(self.store.run(rid)['state'],'completed')
        self.assertEqual(len(self.fake.calls),2)
        self.assertEqual(len(self.store.revisions(rid)),4)

    def test_bad_patch_type_is_a_validation_error_not_worker_crash(self):
        rid=self.create();self.engine.run(rid);aid=self.store.create_audit(rid,self.profile)
        targets=self.store.run(aid)['targets']
        reply=Reply({'checked_unit_ids':[t['id'] for t in targets],
                     'corrections':[{'unit_id':[]}],'issues_unresolved':[],'context_delta':[]},'stop')
        with self.assertRaises(Invalid):audit_results(reply,targets,Glossary(),Settings())

    def test_plan_returns_checkpoint_not_recomputed_context(self):
        rid=self.create();owner='preview';self.store.acquire(rid,owner)
        task=self.store.next_task(rid,owner)
        request=request_for(self.store,self.store.run(rid),task['payload'])
        request['input']['context_only']['source_before']='CHECKPOINT MARKER'
        self.store.save_request(rid,owner,task['id'],request)
        result=self.engine.preview(rid)
        self.assertEqual(result['request'],request)
        self.assertTrue(result['request_is_frozen'])

    def test_plan_can_explain_too_small_input_budget_without_calling_model(self):
        rid=self.create(settings=Settings(input_budget=1024))
        plan=self.engine.preview(rid)
        self.assertTrue(plan['problems'])
        self.assertFalse(self.fake.calls)

    def test_manager_does_not_leave_resumed_job_queued_without_a_worker(self):
        rid=self.create();self.store.control(rid,'pause')
        manager=Manager(self.store,lambda p:self.fake)
        stopping=threading.Event()
        old=threading.Thread(target=lambda:stopping.wait(5),daemon=True);old.start()
        manager.threads[rid]=old
        try:
            with self.assertRaises(Invalid):manager.control(rid,'resume')
            self.assertEqual(self.store.run(rid)['state'],'paused')
        finally:stopping.set();old.join(1)

    def test_audit_revisions_keep_parent_source_hashes(self):
        rid=self.create();self.engine.run(rid)
        aid=self.store.create_audit(rid,self.profile);self.engine.run(aid)
        self.assertEqual(self.store.run(aid)['state'],'completed')
        # All original result IDs stay unique and their parent source hashes remain traceable.
        values=self.store.revisions(aid)
        self.assertEqual(len({r['id'] for r in values}),len(values))
        self.assertTrue(all(self.store.revision(r['parent_revision'])['source_hash']==r['source_hash'] for r in values))

    def test_summary_and_state_poll_do_not_load_the_whole_story_in_python(self):
        rid=self.create()
        with patch.object(self.store,'run',side_effect=AssertionError('full run loaded')), \
             patch.object(self.store,'book',side_effect=AssertionError('whole book loaded')):
            summary=self.store.summary(rid)
        self.assertEqual(summary['target_count'],4)

    def test_docx_line_break_inside_paragraph_survives_as_word_break(self):
        rid=self.create();self.engine.run(rid)
        with self.store.connection() as c:
            row=c.execute('SELECT id,data FROM revisions WHERE run_id=? ORDER BY rowid LIMIT 1',(rid,)).fetchone()
            data=json.loads(row['data']);data['paragraphs']=['Dòng một\nDòng hai']
            c.execute('UPDATE revisions SET data=? WHERE id=?',(canonical(data),row['id']))
        output=self.root/'break.docx';export_run(self.store,rid,output)
        with zipfile.ZipFile(output) as z:doc=ElementTree.fromstring(z.read('word/document.xml'))
        self.assertTrue(doc.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}br'))

    def test_source_completeness_receipt_cannot_be_dropped_on_import(self):
        qa = self.source / 'qa.json'
        for completeness in ('unknown', 'incomplete'):
            with self.subTest(completeness=completeness):
                qa.write_text(canonical({'book': '测试小说', 'errors': [], 'warnings': [],
                                         'completeness': completeness, 'full_book_verified': False}))
                book = self.store.import_source(self.source)
                with self.assertRaises(Invalid):
                    self.store.create_translation(book['id'], self.profile, Settings(), Glossary())
                rid = self.store.create_translation(book['id'], self.profile, Settings(), Glossary(), allow_partial=True)
                self.assertTrue(self.store.run(rid)['partial'])
                self.assertEqual(book['quality']['completeness'], completeness)

    def test_coherently_reversed_chapters_are_not_imported_out_of_order(self):
        for name in ('chapters', 'segments', 'blocks'):
            path = self.source / (name + '.jsonl')
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            key = 'idx' if name == 'chapters' else 'chapter_idx'
            rows.sort(key=lambda row: -row[key])
            path.write_text(''.join(canonical(row) + '\n' for row in rows))
        with self.assertRaises(Invalid):
            source_snapshot(self.source)

    def test_review_page_is_bounded_and_includes_missing_unit_error(self):
        rid = self.create(settings=Settings(input_budget=1024))
        self.engine.run(rid)
        with patch.object(self.store, 'run', side_effect=AssertionError('full run loaded')), \
             patch.object(self.store, 'revisions', side_effect=AssertionError('all revisions loaded')):
            page = self.store.review_page(rid, offset=1, limit=1)
        self.assertEqual(page['total'], 4)
        self.assertEqual(len(page['items']), 1)
        item = page['items'][0]
        self.assertIsNone(item['result'])
        self.assertEqual(item['task']['error'], 'INPUT_BUDGET_EXCEEDED')

    def test_unchanged_chinese_output_requires_review_and_draft_export(self):
        rid = self.create()
        self.fake.hook = lambda request: Reply({
            'translations': [{'unit_id': t['unit_id'], 'paragraphs_vi': t['source_paragraphs']}
                             for t in request['input']['target']], 'context_delta': []}, 'stop')
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)['state'], 'completed_with_issues')
        with self.assertRaises(Invalid):
            export_run(self.store, rid, self.root / 'untranslated.txt')
        result = export_run(self.store, rid, self.root / 'draft.txt', allow_partial=True)
        self.assertTrue(result['draft'])
        self.assertEqual(result['unresolved_units'], 4)

    def test_provider_cooldown_applies_to_another_run_in_the_same_scope(self):
        first = self.create()
        self.fake.hook = lambda request: (_ for _ in ()).throw(
            ProviderError('HTTP_429', quota=True, retry_after=120))
        self.engine.run(first)
        self.fake.hook = None
        second = self.create()
        self.engine.run(second)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.store.run(second)['state'], 'waiting_quota')

    def test_resume_after_repeated_429_preserves_a_full_content_attempt_budget(self):
        rid = self.create(settings=Settings(max_attempts=1))
        count = [0]
        def throttle(request):
            count[0] += 1
            if count[0] <= 2:
                raise ProviderError('HTTP_429', quota=True, retry_after=1)
        self.fake.hook = throttle
        for index in range(2):
            self.engine.run(rid)
            self.assertEqual(self.store.run(rid)['state'], 'waiting_quota')
            with self.store.connection() as c:
                c.execute('UPDATE runs SET retry_at=0 WHERE id=?', (rid,))
                c.execute('UPDATE provider_cooldowns SET until=0')
            self.store.control(rid, 'resume')
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)['state'], 'completed')
        self.assertEqual(len(self.fake.calls), 4)

    def test_retry_history_preserves_issue_while_current_result_is_resolved(self):
        rid = self.create()
        self.engine.run(rid)
        aid = self.store.create_audit(rid, self.profile)
        once = [True]
        def unresolved(request):
            if once[0]:
                once[0] = False
                ids = [t['unit_id'] for t in request['input']['target']]
                return Reply({'checked_unit_ids': ids, 'corrections': [], 'context_delta': [],
                              'issues_unresolved': [{'unit_id': ids[0], 'reason': 'Cần kiểm tra'}]}, 'stop')
        self.fake.hook = unresolved
        self.engine.run(aid)
        old = next(r for r in self.store.revisions(aid) if r['unresolved'])
        self.store.control(aid, 'retry_failed')
        self.engine.run(aid)
        self.assertFalse(any(r['unresolved'] for r in self.store.revisions(aid)))
        self.assertEqual(self.store.revision(old['id'])['unresolved'], ['Cần kiểm tra'])
        self.assertEqual(len(self.store.revisions(aid, history=True)), 5)

    def test_retry_retires_provisional_context_from_the_problem_unit(self):
        rid = self.create()
        self.engine.run(rid)
        aid = self.store.create_audit(rid, self.profile)
        count = [0]
        def propose(request):
            count[0] += 1
            if count[0] not in (1, 3):
                return
            targets = request['input']['target']
            body = next(t for t in targets if t['kind'] == 'body')
            entries = request['input']['context_only']['entries']
            self.assertFalse(any(e['value'] == 'Tên cũ' for e in entries))
            return Reply({'checked_unit_ids': [t['unit_id'] for t in targets], 'corrections': [],
                          'issues_unresolved': [{'unit_id': body['unit_id'], 'reason': 'Tên cần kiểm tra'}] if count[0] == 1 else [],
                          'context_delta': [{'key': 'lu', 'kind': 'entity', 'aliases': ['陆轩'],
                              'value': 'Tên cũ' if count[0] == 1 else 'Lục Hiên',
                              'evidence': {'unit_id': body['unit_id'], 'quote': '陆轩'}}]}, 'stop')
        self.fake.hook = propose
        self.engine.run(aid)
        self.store.control(aid, 'retry_failed')
        self.engine.run(aid)
        entries = self.store.entries(aid)
        self.assertEqual({e['value']: e['status'] for e in entries},
                         {'Tên cũ': 'superseded', 'Lục Hiên': 'provisional'})

    def test_rejected_context_does_not_conflict_with_a_corrected_proposal(self):
        rid = self.create()
        owner = 'test'
        self.store.acquire(rid, owner)
        task = self.store.next_task(rid, owner)
        target = next(t for t in task['payload'] if t['kind'] == 'body')
        delta = {'key': 'lu', 'kind': 'entity', 'value': 'Tên đã bác', 'aliases': ['陆轩'],
                 'valid_from': target['ordinal'], 'status': 'rejected',
                 'evidence': {'unit_id': target['id'], 'quote': '陆轩'}}
        with self.store.connection() as c:
            c.execute('INSERT INTO context_entries VALUES(?,?,?,?)', ('rejected', rid, task['id'], canonical(delta)))
        self.store.complete(rid, owner, task, [], [{**delta, 'value': 'Lục Hiên', 'status': 'provisional'}])
        self.assertEqual(sorted(e['status'] for e in self.store.entries(rid)), ['provisional', 'rejected'])
        self.store.release(rid, owner)

    def test_invalid_correction_matrix_does_not_mutate_the_parent(self):
        rid = self.create()
        self.engine.run(rid)
        aid = self.store.create_audit(rid, self.profile)
        targets = self.store.run(aid)['targets']
        target = next(t for t in targets if t['kind'] == 'body')
        valid = {'unit_id': target['id'], 'paragraph_index': 0, 'base_hash': target['base_hash'],
                 'before': target['raw_vi'][0], 'after': 'Một cách diễn đạt khác.',
                 'category': 'meaning', 'reason': 'Đối chiếu nguồn',
                 'evidence': {'unit_id': target['id'], 'quote': target['paragraphs'][0]}}
        for field, value in [('unit_id', []), ('paragraph_index', True), ('paragraph_index', -1),
                             ('paragraph_index', 999), ('base_hash', 'stale'), ('before', 'wrong'),
                             ('after', ''), ('after', []), ('reason', None), ('category', []),
                             ('evidence', []), ('evidence', {'unit_id': target['id'], 'quote': '不在这里'})]:
            with self.subTest(field=field, value=value):
                correction = {**deepcopy(valid), field: value}
                with self.assertRaises(Invalid):
                    audit_results(Reply({'checked_unit_ids': [t['id'] for t in targets],
                        'corrections': [correction], 'issues_unresolved': [], 'context_delta': []}, 'stop'),
                        targets, Glossary(), Settings())
        self.assertEqual(len(self.store.revisions(rid)), 4)
        self.assertFalse(self.store.revisions(aid))


class ConfigAndShapeTests(unittest.TestCase):
    def test_openrouter_uses_its_own_key_by_default(self):
        self.assertEqual(Profile(kind='openrouter',model='model:free').key_env,'OPENROUTER_API_KEY')

    def test_infinite_retry_after_is_not_a_permanent_unserializable_deadline(self):
        self.assertIsNone(_retry_seconds('inf'))

    def test_optional_metadata_wrong_top_level_is_rejected_without_exception(self):
        accepted,rejected=validate_deltas({'not':'a list'},[],8)
        self.assertEqual(accepted,[]);self.assertTrue(rejected)

    def test_glossary_replacement_group_is_checked_at_configuration(self):
        with self.assertRaises(Invalid):Glossary([{'id':'broken','regex':True,'pattern':'(a)','replacement':r'\2'}])

    def test_unknown_named_replacement_group_is_a_configuration_error(self):
        with self.assertRaises(Invalid):
            Glossary([{'id': 'bad', 'regex': True, 'pattern': '(a)', 'replacement': r'\g<missing>'}])

    def test_malformed_provider_envelope_is_a_provider_error(self):
        request = {'instruction': 'translate', 'input': {}, 'schema': {}, 'output_budget': 500}
        for kind, envelope in [('local', {'choices': [None]}), ('local', {'choices': [{'message': []}]}),
                               ('gemini', {'candidates': [None]}), ('gemini', {'candidates': [{'content': {'parts': [None]}}]})]:
            with self.subTest(kind=kind, envelope=envelope):
                provider = HTTPProvider(Profile(kind=kind, model='fake', free_project_confirmed=True))
                with patch.object(provider, '_call', return_value=envelope), self.assertRaises(ProviderError):
                    provider.generate(request)

    def test_malformed_model_metadata_does_not_crash_worker(self):
        provider = HTTPProvider(Profile(kind='local', model='fake'))
        with patch.object(provider, '_call', return_value={'data': [None]}), self.assertRaises(ProviderError):
            provider.preflight()
