"""No network: alignment, recovery, quota, context and safe bilingual corrections."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

from openpyxl import load_workbook

from noveltranslate.core import (
    Glossary,
    Invalid,
    Settings,
    canonical,
    digest,
    source_snapshot,
    work_units,
    chunk_units,
    select_context,
    validate_deltas,
)
from noveltranslate.engine import Engine, audit_results, request_for, translate_results
from noveltranslate.export import export_run
from noveltranslate.providers import HTTPProvider, Profile, ProviderError, Reply
from noveltranslate.store import LeaseLost, Store

SOURCE = [
    ("第一章 开始", ["林清和看着陆轩。", "他没有开枪。"]),
    ("第二章 后来", ["陆轩仍然活着。", "他们在办公室谈话。"]),
]
VI = {
    "第一章 开始": "Chương một: bắt đầu",
    "第二章 后来": "Chương hai: về sau",
    "林清和看着陆轩。": "Lâm Thanh Hòa nhìn Lục Hiên.",
    "他没有开枪。": "Anh không nổ súng.",
    "陆轩仍然活着。": "Lục Hiên vẫn còn sống.",
    "他们在办公室谈话。": "Họ nói chuyện trong văn phòng.",
}


def fixture(root: Path, source=SOURCE, qa=True):
    root.mkdir(parents=True, exist_ok=True)
    chapters = []
    blocks = []
    segments = []
    for idx, (title, paras) in enumerate(source, 1):
        chapters.append(dict(idx=idx, num=idx, title=title, paras=paras, note=""))
        sid = []
        for n, p in enumerate(paras, 1):
            identity = f"b0001-c{idx:04d}-p{n:03d}"
            sid.append(identity)
            segments.append(dict(seg_id=identity, chapter_idx=idx, para_idx=n, zh=p))
        blocks.append(
            dict(
                block_id=f"b0001-c{idx:04d}-k001",
                chapter_idx=idx,
                seg_ids=sid,
                zh="\n".join(paras),
            )
        )
    for name, rows in [
        ("chapters", chapters),
        ("blocks", blocks),
        ("segments", segments),
    ]:
        (root / (name + ".jsonl")).write_text(
            "".join(canonical(x) + "\n" for x in rows), encoding="utf-8"
        )
    if qa:
        (root / "qa.json").write_text(
            canonical(dict(book="测试小说", errors=[], warnings=[])), encoding="utf-8"
        )
    return root


class Fake:
    def __init__(self):
        self.calls = []
        self.hook = None
        self.preflights = 0
        self.audit_patch = None

    def preflight(self):
        self.preflights += 1

    def generate(self, request):
        self.calls.append(request)
        if self.hook:
            result = self.hook(request)
            if result is not None:
                return result
        targets = request["input"]["target"]
        if request["stage"] == "translate":
            value = {
                "translations": [
                    {
                        "unit_id": t["unit_id"],
                        "paragraphs_vi": [
                            VI.get(p, "Bản dịch tiếng Việt thử nghiệm.")
                            for p in t["source_paragraphs"]
                        ],
                    }
                    for t in targets
                ],
                "context_delta": [],
            }
        else:
            value = {
                "checked_unit_ids": [t["unit_id"] for t in targets],
                "corrections": [],
                "issues_unresolved": [],
                "context_delta": [],
            }
            if self.audit_patch:
                correction = self.audit_patch(request)
                if correction:
                    value["corrections"] = correction
        return Reply(
            value,
            "stop",
            {"input_tokens": 100, "output_tokens": 100, "total_tokens": 200},
            "fake-model",
            {},
        )


class PipelineCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = fixture(self.root / "books" / "novel")
        self.store = Store(self.root / "translate.db")
        self.book = self.store.import_source(self.source)
        self.profile = Profile(kind="local", model="fake", rpm=0)
        self.fake = Fake()
        self.engine = Engine(self.store, lambda p: self.fake)

    def create(self, **kwargs):
        return self.store.create_translation(
            self.book["id"],
            self.profile,
            kwargs.pop("settings", Settings()),
            kwargs.pop("glossary", Glossary()),
            **kwargs,
        )

    def test_full_translation_audit_and_exports(self):
        rid = self.create()
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)["state"], "completed")
        aid = self.store.create_audit(rid, self.profile)
        self.engine.run(aid)
        self.assertEqual(self.store.run(aid)["state"], "completed")
        self.assertTrue(
            all(r["stage"] == "audit_checked" for r in self.store.revisions(aid))
        )
        for suffix in ["jsonl", "txt", "xlsx", "docx"]:
            path = self.root / ("export." + suffix)
            manifest = export_run(self.store, aid, path)
            self.assertFalse(manifest["partial"])
            self.assertFalse(manifest["human_approved"])
            self.assertGreater(path.stat().st_size, 0)
            if suffix == "docx":
                with zipfile.ZipFile(path) as z:
                    ElementTree.fromstring(z.read("word/document.xml"))
            if suffix == "xlsx":
                w = load_workbook(path, read_only=True)
                self.assertEqual(w["review"].max_row, 5)
                w.close()
        self.assertEqual(
            source_snapshot(self.source)["revision"], self.book["revision"]
        )

    def test_audit_correction_is_anchored_and_preserves_raw(self):
        rid = self.create()
        self.engine.run(rid)
        aid = self.store.create_audit(rid, self.profile)

        def patches(request):
            result = []
            for t in request["input"]["target"]:
                if "他没有开枪。" in t["source_paragraphs"]:
                    # Test correction mechanics; benchmark semantics are intentionally separate.
                    result.append(
                        {
                            "unit_id": t["unit_id"],
                            "paragraph_index": 1,
                            "base_hash": t["base_hash"],
                            "before": t["paragraphs_vi"][1],
                            "after": "Anh đã không nổ súng.",
                            "category": "negation",
                            "reason": "Giữ rõ phủ định.",
                            "evidence": {
                                "unit_id": t["unit_id"],
                                "quote": "他没有开枪。",
                            },
                        }
                    )
            return result

        self.fake.audit_patch = patches
        self.engine.run(aid)
        changed = [r for r in self.store.revisions(aid) if r.get("corrections")]
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0]["paragraphs"][1], "Anh đã không nổ súng.")
        self.assertIn(
            "Anh không nổ súng.",
            [p for r in self.store.revisions(rid) for p in r["paragraphs"]],
        )

    def test_pause_checkpoint_and_resume_without_repeating_finished_targets(self):
        rid = self.create()
        once = [False]

        def hook(request):
            if not once[0]:
                once[0] = True
                self.store.control(rid, "pause")

        self.fake.hook = hook
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)["state"], "paused")
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(len(self.store.revisions(rid)), 2)
        self.fake.hook = None
        self.store.control(rid, "resume")
        self.engine.run(rid)
        self.assertEqual(len(self.fake.calls), 2)
        self.assertEqual(self.store.run(rid)["state"], "completed")

    def test_crash_lease_recovery_and_stale_worker_rejected(self):
        rid = self.create()
        self.assertTrue(self.store.acquire(rid, "old"))
        task = self.store.next_task(rid, "old")
        with self.store.connection() as c:
            c.execute("UPDATE runs SET lease_until=0 WHERE id=?", (rid,))
        self.store.recover()
        self.assertEqual(self.store.run(rid)["state"], "interrupted")
        self.store.control(rid, "resume")
        with self.assertRaises(LeaseLost):
            self.store.mark_task(rid, "old", task["id"], "done")
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)["state"], "completed")

    def test_duplicate_worker_cannot_claim_run(self):
        rid = self.create()
        self.assertTrue(self.store.acquire(rid, "one"))
        self.assertFalse(self.store.acquire(rid, "two"))
        self.store.release(rid, "one")

    def test_missing_output_ids_never_marked_complete(self):
        rid = self.create(settings=Settings(max_attempts=2))
        self.fake.hook = lambda r: Reply(
            {"translations": [], "context_delta": []}, "stop"
        )
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)["state"], "completed_with_issues")
        self.assertEqual(self.store.revisions(rid), [])
        self.assertTrue(all(t["attempts"] == 2 for t in self.store.task_records(rid)))
        with self.assertRaises(Invalid):
            export_run(self.store, rid, self.root / "full.txt")
        export_run(self.store, rid, self.root / "partial.txt", allow_partial=True)
        self.assertIn("CHƯA CÓ BẢN DỊCH", (self.root / "partial.txt").read_text())
        with self.assertRaises(Invalid):
            self.store.create_audit(rid, self.profile)

    def test_truncation_splits_request_and_retries_smaller_targets(self):
        rid = self.create()

        def hook(request):
            if len(request["input"]["target"]) > 1:
                return Reply(None, "length")

        self.fake.hook = hook
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)["state"], "completed")
        self.assertEqual(len(self.store.revisions(rid)), 4)
        self.assertEqual(
            sum(t["state"] == "split" for t in self.store.task_records(rid)), 2
        )

    def test_quota_wait_has_no_placeholder_and_resumes(self):
        rid = self.create(settings=Settings(max_attempts=1))
        count = [0]

        def hook(request):
            if count[0] == 0:
                count[0] += 1
                raise ProviderError(
                    "HTTP_429", quota=True, retryable=True, retry_after=1
                )

        self.fake.hook = hook
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)["state"], "waiting_quota")
        self.assertEqual(self.store.revisions(rid), [])
        with self.assertRaises(Invalid):
            self.store.control(rid, "resume")
        with self.store.connection() as c:
            c.execute("UPDATE runs SET retry_at=0 WHERE id=?", (rid,))
            c.execute("UPDATE provider_cooldowns SET until=0 WHERE scope=?", (self.profile.scope,))
        self.store.control(rid, "resume")
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)["state"], "completed")

    def test_fatal_auth_stops_without_three_content_retries(self):
        rid = self.create()

        def fail(request):
            raise ProviderError("AUTH_FAILED")

        self.fake.hook = fail
        self.engine.run(rid)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.store.run(rid)["state"], "failed")
        self.fake.hook = None
        self.store.control(rid, "resume")
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)["state"], "completed")

    def test_cache_reuses_valid_response_and_reapplies_glossary(self):
        first = self.create()
        self.engine.run(first)
        count = len(self.fake.calls)
        second = self.create(
            glossary=Glossary(
                [{"id": "name", "pattern": "Lục Hiên", "replacement": "Lục Huyên"}]
            )
        )
        self.engine.run(second)
        self.assertEqual(len(self.fake.calls), count)
        self.assertIn(
            "Lục Huyên vẫn còn sống.",
            [p for r in self.store.revisions(second) for p in r["paragraphs"]],
        )
        self.assertIn(
            "Lục Hiên vẫn còn sống.",
            [p for r in self.store.revisions(second) for p in r["raw_paragraphs"]],
        )

    def test_input_budget_split_or_review_never_silently_truncates(self):
        rid = self.create(settings=Settings(input_budget=1024))
        self.engine.run(rid)
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.store.run(rid)["state"], "completed_with_issues")
        self.assertFalse(self.store.revisions(rid))

    def test_qa_unknown_requires_explicit_partial(self):
        other = fixture(self.root / "unknown", qa=False)
        book = self.store.import_source(other)
        with self.assertRaises(Invalid):
            self.store.create_translation(
                book["id"], self.profile, Settings(), Glossary()
            )
        run = self.store.create_translation(
            book["id"], self.profile, Settings(), Glossary(), allow_partial=True
        )
        self.engine.run(run)
        with self.assertRaises(Invalid):
            export_run(self.store, run, self.root / "unknown.txt")

    def test_same_local_block_ids_in_two_books_do_not_collide(self):
        other = self.store.import_source(fixture(self.root / "books" / "other"))
        a = self.create()
        b = self.store.create_translation(
            other["id"], self.profile, Settings(), Glossary()
        )
        self.engine.run(a)
        self.engine.run(b)
        self.assertNotEqual(self.book["book_id"], other["book_id"])
        self.assertEqual(len(self.store.revisions(a)), len(self.store.revisions(b)))
        self.assertEqual(len(self.fake.calls), 4)

    def test_cancellation_during_request_does_not_commit_content(self):
        rid = self.create()
        self.fake.hook = lambda r: self.store.control(rid, "cancel")
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)["state"], "cancelled")
        self.assertEqual(self.store.revisions(rid), [])

    def test_audit_locked_parent_rejects_correction(self):
        rid = self.create()
        self.engine.run(rid)
        for rev in self.store.revisions(rid):
            self.store.lock(rev["id"])
        aid = self.store.create_audit(rid, self.profile)

        def corrections(request):
            t = request["input"]["target"][0]
            return [
                {
                    "unit_id": t["unit_id"],
                    "paragraph_index": 0,
                    "base_hash": t["base_hash"],
                    "before": t["paragraphs_vi"][0],
                    "after": "Thay đổi không được phép.",
                    "category": "style",
                    "reason": "test",
                    "evidence": {
                        "unit_id": t["unit_id"],
                        "quote": t["source_paragraphs"][0],
                    },
                }
            ]

        self.fake.audit_patch = corrections
        self.engine.run(aid)
        self.assertEqual(self.store.run(aid)["state"], "completed_with_issues")
        self.assertFalse(self.store.revisions(aid))

    def test_audit_stale_hash_rejected(self):
        rid = self.create()
        self.engine.run(rid)
        aid = self.store.create_audit(rid, self.profile)
        targets = self.store.run(aid)["targets"]
        t = targets[0]
        reply = Reply(
            {
                "checked_unit_ids": [u["id"] for u in targets],
                "corrections": [
                    {
                        "unit_id": t["id"],
                        "paragraph_index": 0,
                        "base_hash": "wrong",
                        "before": t["raw_vi"][0],
                        "after": "Sai phiên bản.",
                        "category": "test",
                        "reason": "test",
                        "evidence": {"unit_id": t["id"], "quote": t["paragraphs"][0]},
                    }
                ],
                "issues_unresolved": [],
                "context_delta": [],
            },
            "stop",
        )
        with self.assertRaisesRegex(Invalid, "STALE"):
            audit_results(reply, targets, Glossary(), Settings())

    def test_glossary_cannot_be_undone_by_audit(self):
        glossary = Glossary(
            [{"id": "name", "pattern": "Lục Hiên", "replacement": "Lục Huyên"}]
        )
        rid = self.create(glossary=glossary)
        self.engine.run(rid)
        aid = self.store.create_audit(rid, self.profile)
        targets = self.store.run(aid)["targets"]
        t = next(u for u in targets if u["kind"] == "body")
        reply = Reply(
            {
                "checked_unit_ids": [u["id"] for u in targets],
                "corrections": [
                    {
                        "unit_id": t["id"],
                        "paragraph_index": 0,
                        "base_hash": t["base_hash"],
                        "before": t["raw_vi"][0],
                        "after": "Lâm Thanh Hòa nhìn Lục Hiên.",
                        "category": "name",
                        "reason": "test",
                        "evidence": {"unit_id": t["id"], "quote": t["paragraphs"][0]},
                    }
                ],
                "issues_unresolved": [],
                "context_delta": [],
            },
            "stop",
        )
        with self.assertRaisesRegex(Invalid, "GLOSSARY"):
            audit_results(reply, targets, glossary, Settings())

    def test_result_and_context_commit_is_atomic(self):
        rid = self.create()
        owner = "worker"
        self.store.acquire(rid, owner)
        task = self.store.next_task(rid, owner)
        run = self.store.run(rid)
        request = request_for(self.store, run, task["payload"])
        reply = self.fake.generate(request)
        results, deltas = translate_results(
            reply, task["payload"], Glossary(), Settings()
        )
        results[1]["parent_revision"] = "nonexistent-parent"
        with self.assertRaises(Invalid):
            self.store.complete(rid, owner, task, results, deltas)
        self.assertEqual(self.store.revisions(rid), [])
        self.assertEqual(self.store.entries(rid), [])

    def test_poll_recovers_expired_lease_without_a_second_restart(self):
        rid = self.create()
        self.store.acquire(rid, "dead-process")
        with self.store.connection() as c:
            c.execute("UPDATE runs SET lease_until=0 WHERE id=?", (rid,))
        self.assertEqual(self.store.summary(rid)["state"], "interrupted")

    def test_retry_only_invalid_tasks_preserves_completed_work(self):
        rid = self.create(settings=Settings(max_attempts=1))

        def hook(request):
            if request["input"]["target"][0]["unit_id"] == "@title:1":
                return Reply({"translations": [], "context_delta": []}, "stop")

        self.fake.hook = hook
        self.engine.run(rid)
        self.assertEqual(len(self.store.revisions(rid)), 2)
        self.fake.hook = None
        self.store.control(rid, "retry_failed")
        self.engine.run(rid)
        self.assertEqual(self.store.run(rid)["state"], "completed")
        self.assertEqual(len(self.fake.calls), 3)
        self.assertEqual(len(self.store.revisions(rid)), 4)

    def test_retry_audit_retains_old_revision_history(self):
        rid = self.create()
        self.engine.run(rid)
        aid = self.store.create_audit(rid, self.profile)
        first = [True]

        def hook(request):
            if request["stage"] == "audit" and first[0]:
                first[0] = False
                return Reply(
                    {
                        "checked_unit_ids": [
                            t["unit_id"] for t in request["input"]["target"]
                        ],
                        "corrections": [],
                        "issues_unresolved": [
                            {
                                "unit_id": request["input"]["target"][0]["unit_id"],
                                "reason": "Cần kiểm tra",
                            }
                        ],
                        "context_delta": [],
                    },
                    "stop",
                    model="fake",
                )

        self.fake.hook = hook
        self.engine.run(aid)
        self.assertEqual(self.store.run(aid)["state"], "completed_with_issues")
        self.store.control(aid, "retry_failed")
        self.engine.run(aid)
        self.assertEqual(self.store.run(aid)["state"], "completed")
        self.assertEqual(len(self.store.revisions(aid)), 4)
        self.assertEqual(len(self.store.revisions(aid, history=True)), 5)

    def test_context_delta_checkpoint_is_provisional_and_reused(self):
        rid = self.create()
        first = [True]

        def hook(request):
            if first[0]:
                first[0] = False
                targets = request["input"]["target"]
                body = next(t for t in targets if t["kind"] == "body")
                return Reply(
                    {
                        "translations": [
                            {
                                "unit_id": t["unit_id"],
                                "paragraphs_vi": [
                                    VI[p] for p in t["source_paragraphs"]
                                ],
                            }
                            for t in targets
                        ],
                        "context_delta": [
                            {
                                "key": "lu",
                                "kind": "entity",
                                "aliases": ["陆轩"],
                                "value": "Lục Hiên",
                                "evidence": {
                                    "unit_id": body["unit_id"],
                                    "quote": "陆轩",
                                },
                            }
                        ],
                    },
                    "stop",
                    model="fake",
                )

        self.fake.hook = hook
        self.engine.run(rid)
        self.assertEqual(self.store.entries(rid)[0]["status"], "provisional")
        context = self.fake.calls[1]["input"]["context_only"]["entries"]
        self.assertEqual(context[0]["value"], "Lục Hiên")
        entry = self.store.entries(rid)[0]
        self.store.confirm_entry(rid, entry["id"], "confirmed")
        self.assertEqual(self.store.entries(rid)[0]["status"], "confirmed")

    def test_request_larger_than_token_cap_is_not_an_endless_quota_wait(self):
        self.profile = Profile(kind="local", model="fake", rpm=0, tpm=100)
        rid = self.create()
        self.engine.run(rid)
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.store.run(rid)["state"], "completed_with_issues")
        self.assertTrue(
            any(
                t["error"] == "REQUEST_EXCEEDS_CONFIGURED_TOKEN_CAP"
                for t in self.store.task_records(rid)
            )
        )

    def test_configured_daily_quota_is_shared_and_persisted(self):
        self.profile = Profile(kind="local", model="fake", rpm=0, rpd=1)
        rid = self.create()
        self.engine.run(rid)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.store.run(rid)["state"], "waiting_quota")
        fresh = Store(self.store.path)
        event, reset = fresh.reserve(self.profile, 1)
        self.assertIsNone(event)
        self.assertIsNotNone(reset)

    def test_excel_source_cannot_execute_formula(self):
        rid = self.create()
        self.engine.run(rid)
        # Check raw strings through the exporter without invoking Excel calculations.
        with self.store.connection() as c:
            row = c.execute(
                "SELECT id,data FROM revisions WHERE run_id=? LIMIT 1", (rid,)
            ).fetchone()
            data = json.loads(row["data"])
            data["paragraphs"] = ['=HYPERLINK("https://invalid")']
            c.execute(
                "UPDATE revisions SET data=? WHERE id=?", (canonical(data), row["id"])
            )
        path = self.root / "safe.xlsx"
        export_run(self.store, rid, path)
        w = load_workbook(path)
        self.assertEqual(w["review"]["F2"].data_type, "s")
        w.close()


class CoreTests(unittest.TestCase):
    def test_long_paragraph_split_offsets_are_lossless(self):
        text = ("甲说：“你好。”乙说：“再见。”" * 50) + "末尾"
        unit = {
            "id": "long",
            "base_id": "long",
            "chapter": 1,
            "kind": "body",
            "paragraphs": [text],
            "spans": [{"segment_id": "seg", "start": 0, "end": len(text)}],
        }
        out = work_units([unit], Settings(source_chars=120, unit_chars=80))
        self.assertEqual("".join(p for u in out for p in u["paragraphs"]), text)
        self.assertEqual(out[0]["spans"][0]["start"], 0)
        self.assertEqual(out[-1]["spans"][-1]["end"], len(text))
        for a, b in zip(out, out[1:]):
            self.assertEqual(a["spans"][-1]["end"], b["spans"][0]["start"])
        self.assertEqual(len({u["id"] for u in out}), len(out))

    def test_glossary_longest_match_and_no_cascade(self):
        g = Glossary(
            [
                {"id": "short", "pattern": "fan", "replacement": "người hâm mộ"},
                {"id": "long", "pattern": "fan meeting", "replacement": "buổi gặp mặt"},
            ]
        )
        result, changes = g.apply("fan meeting và fan")
        self.assertEqual(result, "buổi gặp mặt và người hâm mộ")
        self.assertEqual(len(changes), 2)
        broken = Glossary(
            [
                {"id": "a", "pattern": "a", "replacement": "b"},
                {"id": "b", "pattern": "b", "replacement": "c"},
            ]
        )
        with self.assertRaisesRegex(Invalid, "idempotent"):
            broken.apply("a")

    def test_glossary_regex_backrefs_and_export_stage(self):
        g = Glossary(
            [
                {
                    "id": "repeat",
                    "pattern": r"!{2,}",
                    "replacement": "!",
                    "regex": True,
                },
                {
                    "id": "tts",
                    "pattern": "B2B",
                    "replacement": "bi tu bi",
                    "stage": "export",
                },
            ]
        )
        self.assertEqual(g.apply("B2B!!!")[0], "B2B!")
        self.assertEqual(g.apply("B2B!", "export")[0], "bi tu bi!")
        with self.assertRaises(Invalid):
            Glossary(
                [{"id": "bad", "pattern": ".*", "replacement": "x", "regex": True}]
            )

    def test_future_context_filtered_and_provisional_not_confirmed(self):
        targets = [{"ordinal": 2, "paragraphs": ["林清和看着他。"]}]
        common = {
            "key": "entity:lin",
            "kind": "entity",
            "aliases": ["林清和"],
            "value": "Lâm Thanh Hòa",
            "status": "provisional",
        }
        entries = [
            dict(common, valid_from=1),
            dict(common, key="future", value="vợ", valid_from=10),
        ]
        result = select_context(entries, targets, "", 1500)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["status"], "provisional")
        self.assertEqual(select_context(entries, targets, "", 0), [])

    def test_delta_requires_current_source_evidence(self):
        target = {"id": "u", "ordinal": 4, "paragraphs": ["林清和看着他。"]}
        delta = {
            "key": "lin",
            "kind": "entity",
            "aliases": ["林清和"],
            "value": "Lâm Thanh Hòa",
            "evidence": {"unit_id": "u", "quote": "林清和"},
        }
        accepted, rejected = validate_deltas([delta], [target], 8)
        self.assertEqual(accepted[0]["status"], "provisional")
        self.assertEqual(rejected, [])
        delta["evidence"]["quote"] = "未来"
        accepted, rejected = validate_deltas([delta], [target], 8)
        self.assertFalse(accepted)
        self.assertEqual(len(rejected), 1)

    def test_reordered_source_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            path = fixture(Path(root))
            p = path / "segments.jsonl"
            rows = p.read_text().splitlines()
            p.write_text("\n".join(reversed(rows)) + "\n")
            with self.assertRaises(Invalid):
                source_snapshot(path)


class ProviderTests(unittest.TestCase):
    def test_free_only_requires_explicit_safe_configuration(self):
        with self.assertRaises(Invalid):
            Profile(kind="gemini", model="anything")
        with self.assertRaises(Invalid):
            Profile(kind="openrouter", model="paid-model")
        with self.assertRaises(Invalid):
            Profile(kind="local", model="m", base_url="http://external.invalid/v1")
        Profile(kind="openrouter", model="model:free")
        Profile(kind="gemini", model="configured-model", free_project_confirmed=True)

    def test_missing_key_never_makes_request(self):
        class Opener:
            def open(self, *a, **k):
                raise AssertionError("network called")

        profile = Profile(
            kind="gemini",
            model="configured",
            free_project_confirmed=True,
            key_env="NOVEL_TEST_MISSING",
        )
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ProviderError, "MISSING_API_KEY"):
                HTTPProvider(profile, opener=Opener()).preflight()

    def test_http_auth_error_does_not_log_secret(self):
        class Opener:
            def open(self, *a, **k):
                raise urllib.error.HTTPError(
                    "https://invalid", 401, "secret-token-123", {}, None
                )

        profile = Profile(
            kind="gemini", model="configured", free_project_confirmed=True
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "secret-token-123"}):
            with self.assertRaises(ProviderError) as error:
                HTTPProvider(profile, opener=Opener()).preflight()
            self.assertEqual(str(error.exception), "AUTH_FAILED")
            self.assertNotIn("secret", str(error.exception))

    def test_gemini_payload_and_usage_mapping(self):
        captured = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, *args):
                return json.dumps(
                    {
                        "candidates": [
                            {
                                "finishReason": "STOP",
                                "content": {"parts": [{"text": '{"x":1}'}]},
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 10,
                            "candidatesTokenCount": 5,
                            "totalTokenCount": 15,
                        },
                        "modelVersion": "actual-version",
                    }
                ).encode()

        class Opener:
            def open(self, request, **kwargs):
                captured.append(request)
                return Response()

        p = Profile(kind="gemini", model="configured", free_project_confirmed=True)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-secret"}):
            reply = HTTPProvider(p, opener=Opener()).generate(
                {
                    "instruction": "translate",
                    "input": {"target": []},
                    "schema": {"type": "object"},
                    "output_budget": 100,
                }
            )
        self.assertEqual(reply.content, {"x": 1})
        self.assertEqual(reply.usage["total_tokens"], 15)
        self.assertNotIn("test-secret", captured[0].full_url)
        body = json.loads(captured[0].data)
        self.assertEqual(
            body["generationConfig"]["responseMimeType"], "application/json"
        )


if __name__ == "__main__":
    unittest.main()
