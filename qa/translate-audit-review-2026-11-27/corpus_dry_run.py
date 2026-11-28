"""Read local crawl snapshots, verify all source offsets, never call a model."""

import hashlib
import json
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from noveltranslate.core import Glossary, Invalid, Settings, digest
from noveltranslate.engine import Engine
from noveltranslate.providers import Profile
from noveltranslate.store import Store


def file_hashes(source):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in source.iterdir()
            if p.name in {'chapters.jsonl', 'segments.jsonl', 'blocks.jsonl', 'qa.json'}}


def no_provider(profile):
    raise AssertionError('Dry-run must never initialize a provider')


def main():
    paths = sorted(path.parent for folder in ('data', 'data2', 'data3', 'data4', 'data5', 'data6')
                   for path in (ROOT / folder / 'books').glob('*/blocks.jsonl'))
    results = []
    with tempfile.TemporaryDirectory() as temporary:
        store = Store(Path(temporary) / 'dry-run.db')
        for source in paths:
            before = file_hashes(source)
            started = time.perf_counter()
            try:
                book = store.import_source(source)
            except Invalid as exc:
                assert before == file_hashes(source)
                results.append({'source': str(source.relative_to(ROOT)), 'status': 'rejected',
                                'error': str(exc), 'sources_unchanged': True})
                continue
            rid = store.create_translation(book['id'], Profile(kind='local', model='unused', rpm=0),
                Settings(), Glossary(), allow_partial=True)
            run = store.run(rid)
            reconstructed = defaultdict(str)
            for target in run['targets']:
                assert digest(target['paragraphs']) == target['source_hash']
                for text, span in zip(target['paragraphs'], target['spans'], strict=True):
                    key = (target['base_id'], span.get('segment_id', span.get('title')))
                    assert len(reconstructed[key]) == span['start'], (source, key, span)
                    reconstructed[key] += text
                    assert len(reconstructed[key]) == span['end']
            for unit in book['units']:
                for i, paragraph in enumerate(unit['paragraphs']):
                    identity = unit['spans'][i]['segment_id'] if unit['spans'] else unit['base_id']
                    assert reconstructed[(unit['base_id'], identity)] == paragraph
            plan = Engine(store, no_provider).preview(rid)
            with patch.object(store, 'run', side_effect=AssertionError('Unbounded run load')), \
                 patch.object(store, 'book', side_effect=AssertionError('Unbounded book load')), \
                 patch.object(store, 'revisions', side_effect=AssertionError('Unbounded revision load')):
                bounded_started = time.perf_counter()
                summary = store.summary(rid)
                page = store.review_page(rid, offset=max(0, len(run['targets']) - 10), limit=10)
                bounded_seconds = time.perf_counter() - bounded_started
            assert before == file_hashes(source)
            assert summary['target_count'] == len(run['targets'])
            assert len(page['items']) <= 10
            results.append({'source': str(source.relative_to(ROOT)), 'status': 'accepted', 'source_hashes': before,
                'snapshot_id': book['id'], 'quality': book['quality'], 'partial': bool(run['partial']),
                'chapters': sum(u['kind'] == 'title' for u in book['units']),
                'body_paragraphs': sum(len(u['paragraphs']) for u in book['units'] if u['kind'] == 'body'),
                'body_characters': sum(len(p) for u in book['units'] if u['kind'] == 'body' for p in u['paragraphs']),
                'target_count': len(run['targets']), 'next_plan_problems': plan['problems'],
                'reconstruction_exact': True, 'sources_unchanged': True,
                'summary_and_last_review_page_seconds': round(bounded_seconds, 4),
                'elapsed_seconds': round(time.perf_counter() - started, 4)})
    accepted = sum(row['status'] == 'accepted' for row in results)
    report = {'model_calls': 0, 'network_calls': 0, 'snapshot_count': len(results),
              'accepted': accepted, 'rejected': len(results) - accepted,
              'note': 'Several paths contain revisions/copies of the same books; counts are per snapshot.',
              'snapshots': results}
    destination = Path(__file__).with_name('corpus-dry-run.json')
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'artifact': str(destination), 'snapshots': len(results),
                      'accepted': accepted, 'rejected': len(results) - accepted,
                      'model_calls': 0, 'all_accepted_reconstructed': True}, ensure_ascii=False))


if __name__ == '__main__':
    main()
