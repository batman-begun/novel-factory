"""HTTP tests exercise the shipped UI/API with an explicit test-only provider."""

import json
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from noveltranslate.api import create_router
from test_translate import Fake, fixture


class APITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.source = fixture(cls.root / "books" / "novel")
        cls.fake = Fake()
        cls.router = create_router(cls.root, provider_factory=lambda p: cls.fake)
        app = FastAPI()
        app.include_router(cls.router)
        cls.sock = socket.socket()
        cls.sock.bind(("127.0.0.1", 0))
        cls.sock.listen(128)
        cls.base = "http://127.0.0.1:" + str(cls.sock.getsockname()[1])
        cls.server = uvicorn.Server(
            uvicorn.Config(app, log_level="error", lifespan="on")
        )
        cls.thread = threading.Thread(
            target=lambda: cls.server.run(sockets=[cls.sock]), daemon=True
        )
        cls.thread.start()
        end = time.monotonic() + 5
        while not cls.server.started and time.monotonic() < end:
            time.sleep(0.01)
        if not cls.server.started:
            raise RuntimeError("Test server failed to start")

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=5)
        cls.sock.close()
        cls.tmp.cleanup()

    def request(self, path, body=None, *, raw=False):
        req = urllib.request.Request(
            self.base + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"content-type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as response:
            data = response.read()
            return data if raw else json.loads(data)

    def wait_done(self, jid):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            job = self.request("/api/translation/runs/" + jid)
            if job["state"] in {"completed", "completed_with_issues", "failed"}:
                return job
            time.sleep(0.02)
        self.fail("worker did not finish")

    def test_end_to_end_ui_api_translation_audit_review_download(self):
        page = self.request("/translate", raw=True)
        self.assertIn(b"Import snapshot", page)
        self.assertIn(b"free_only", page)
        candidates = self.request("/api/translation/candidates")
        self.assertEqual(len(candidates), 1)
        book = self.request("/api/translation/books", {"path": str(self.source)})
        profile = {"kind": "local", "model": "fake", "rpm": 0}
        created = self.request(
            "/api/translation/runs", {"book_id": book["id"], "profile": profile}
        )
        rid = created["id"]
        self.assertEqual(created["state"], "queued")
        plan = self.request("/api/translation/runs/" + rid + "/plan")
        self.assertGreater(plan["estimated_input_tokens"], 0)
        self.request("/api/translation/runs/" + rid + "/start", {})
        self.assertEqual(self.wait_done(rid)["state"], "completed")
        audit = self.request(
            "/api/translation/runs/" + rid + "/audit",
            {"profile": profile, "autostart": True},
        )
        aid = audit["id"]
        self.assertEqual(self.wait_done(aid)["state"], "completed")
        review = self.request(
            "/api/translation/runs/" + aid + "/review?offset=0&limit=10"
        )
        self.assertEqual(review["total"], 4)
        revision = review["items"][0]["result"]["id"]
        self.request(
            "/api/translation/revisions/" + revision + "/lock", {"locked": True}
        )
        self.assertTrue(
            self.request("/api/translation/runs/" + aid + "/review")["items"][0][
                "result"
            ]["locked"]
        )
        self.assertTrue(
            self.request(
                "/api/translation/runs/" + aid + "/download?format=xlsx", raw=True
            ).startswith(b"PK")
        )
        self.assertIn(
            "Lục Hiên",
            self.request(
                "/api/translation/runs/" + aid + "/download?format=txt", raw=True
            ).decode(),
        )

    def test_invalid_source_path_and_free_profile_fail_closed(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.request("/api/translation/books", {"path": "/tmp"})
        self.assertEqual(e.exception.code, 422)
        e.exception.close()
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.request(
                "/api/translation/preflight",
                {"profile": {"kind": "gemini", "model": "anything"}},
            )
        self.assertEqual(e.exception.code, 422)
        e.exception.close()
        credentials = self.request("/api/translation/credentials")
        self.assertTrue(all(isinstance(v, bool) for v in credentials.values()))

    def test_plan_and_review_explain_budget_failure_and_export_is_a_draft(self):
        book = self.request('/api/translation/books', {'path': str(self.source)})
        count = len(self.fake.calls)
        run = self.request('/api/translation/runs', {
            'book_id': book['id'], 'profile': {'kind': 'local', 'model': 'fake', 'rpm': 0},
            'settings': {'input_budget': 1024}})
        rid = run['id']
        plan = self.request('/api/translation/runs/' + rid + '/plan')
        self.assertTrue(plan['problems'])
        self.request('/api/translation/runs/' + rid + '/start', {})
        self.assertEqual(self.wait_done(rid)['state'], 'completed_with_issues')
        self.assertEqual(len(self.fake.calls), count)
        store = self.router.translation_store
        with patch.object(store, 'run', side_effect=AssertionError('full run loaded')), \
             patch.object(store, 'revisions', side_effect=AssertionError('all revisions loaded')):
            page = self.request('/api/translation/runs/' + rid + '/review?offset=1&limit=1')
        self.assertEqual(len(page['items']), 1)
        self.assertEqual(page['items'][0]['task']['error'], 'INPUT_BUDGET_EXCEEDED')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.request('/api/translation/runs/' + rid + '/download?format=jsonl')
        self.assertEqual(error.exception.code, 422)
        error.exception.close()
        data = self.request('/api/translation/runs/' + rid + '/download?format=jsonl&allow_partial=true', raw=True)
        self.assertTrue(json.loads(data.splitlines()[0])['manifest']['draft'])

    def test_resume_while_previous_thread_is_exiting_does_not_strand_job(self):
        book = self.request('/api/translation/books', {'path': str(self.source)})
        run = self.request('/api/translation/runs', {
            'book_id': book['id'], 'profile': {'kind': 'local', 'model': 'fake', 'rpm': 0}})
        rid = run['id']
        self.request('/api/translation/runs/' + rid + '/pause', {})
        stopping = threading.Event()
        old = threading.Thread(target=lambda: stopping.wait(5), daemon=True)
        old.start()
        self.router.translation_manager.threads[rid] = old
        try:
            with self.assertRaises(urllib.error.HTTPError) as error:
                self.request('/api/translation/runs/' + rid + '/resume', {})
            self.assertEqual(error.exception.code, 422)
            error.exception.close()
            self.assertEqual(self.request('/api/translation/runs/' + rid)['state'], 'paused')
        finally:
            stopping.set()
            old.join(1)
        self.request('/api/translation/runs/' + rid + '/resume', {})
        self.assertEqual(self.wait_done(rid)['state'], 'completed')


if __name__ == "__main__":
    unittest.main()
