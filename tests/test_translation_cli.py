"""Exercise the real CLI and HTTP adapter against a deterministic local stub."""

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from test_translate import Fake, fixture


class CLIJourneyTests(unittest.TestCase):
    def test_import_plan_translate_audit_and_exports_across_cli_processes(self):
        fake = Fake()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, value):
                body = json.dumps(value, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.reply({'data': [{'id': 'fake'}]})

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                value = json.loads(request['messages'][1]['content'])
                stage = 'audit' if 'paragraphs_vi' in value['target'][0] else 'translate'
                result = fake.generate({'stage': stage, 'input': value})
                self.reply({'choices': [{'message': {'content': json.dumps(result.content)},
                                         'finish_reason': result.finish_reason}],
                            'usage': {'prompt_tokens': 100, 'completion_tokens': 100, 'total_tokens': 200},
                            'model': 'fake'})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = fixture(root / 'books' / 'novel')
            originals = {p: p.read_bytes() for p in source.iterdir()}
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            profile = root / 'profile.json'
            profile.write_text(json.dumps({'kind': 'local', 'model': 'fake', 'rpm': 0,
                'base_url': f'http://127.0.0.1:{server.server_port}/v1'}))

            def cli(*arguments):
                result = subprocess.run([sys.executable, '-m', 'noveltranslate', '--data', str(root),
                    *map(str, arguments)], capture_output=True, text=True, timeout=15,
                    cwd=Path(__file__).resolve().parents[1])
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)

            try:
                book = cli('import', source)
                raw = cli('create', book['id'], '--profile', profile)
                plan = cli('plan', raw['id'])
                self.assertTrue(plan['request'])
                self.assertFalse(fake.calls)
                self.assertEqual(cli('run', raw['id'])['state'], 'completed')
                audit = cli('audit', raw['id'], '--profile', profile)
                result = cli('run', audit['id'])
                self.assertEqual(result['state'], 'completed')
                self.assertEqual(result['usage']['total_tokens'], 400)
                self.assertEqual(len(fake.calls), 4)
                for suffix in ('jsonl', 'xlsx', 'txt', 'docx'):
                    path = root / ('output.' + suffix)
                    manifest = cli('export', audit['id'], path)
                    self.assertFalse(manifest['draft'])
                    self.assertFalse(manifest['human_approved'])
                    self.assertTrue(path.stat().st_size)
                self.assertEqual(len(cli('jobs')), 2)
                self.assertEqual({p: p.read_bytes() for p in source.iterdir()}, originals)
            finally:
                server.shutdown()
                thread.join(2)
                server.server_close()
