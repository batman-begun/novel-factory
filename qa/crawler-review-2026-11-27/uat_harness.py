"""Isolated UAT origin + unchanged crawler app. No production data/config writes."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = Path(__file__).resolve().parent / 'runtime'
RUNTIME.mkdir(exist_ok=True)
(RUNTIME / 'configs').mkdir(exist_ok=True)
CFG = {'host': '127.0.0.1:18871', 'toc': '#toc a', 'content': '#story',
       'title': 'h1', 'author': '#author', 'follow_next': True}
(RUNTIME / 'configs' / '127.0.0.1:18871.json').write_text(json.dumps(CFG))
FAIL = {'enabled': True}

class Origin(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        with (RUNTIME / 'origin.log').open('a') as f:
            f.write('%s %s\n' % (self.path, fmt % args))

    def do_POST(self):
        FAIL['enabled'] = self.path != '/control/recover'
        self.reply(json.dumps(FAIL), 'application/json')

    def reply(self, body, ctype='text/html; charset=utf-8', status=200):
        data = body.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        if status == 503:
            self.send_header('Retry-After', '0')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/health':
            return self.reply('ok')
        if path.startswith('/book/'):
            kind = path.split('/')[-1]
            n = 12 if kind == 'slow' else 6
            links = ''.join('<li><a href="/chapter/%s/%d.html">第%d章</a></li>' % (kind,i,i) for i in range(1,n+1))
            return self.reply('<html><title>测试小说%s</title><h1>测试作品%s</h1><span id="author">测试作者</span><p>状态：完结</p><ul id="toc">%s</ul></html>' % (kind,kind,links))
        if path == '/single':
            return self.reply('<title>单章入口</title><article id="story"><h1>第1章 开始</h1><p>'+'这是只代表第一章的正文内容。'*60+'</p></article><a href="/chapter/normal/2.html">下一章</a>')
        if path.startswith('/chapter/'):
            _,_,kind,num = path.split('/')
            i = int(num.split('.')[0])
            if kind == 'slow':
                time.sleep(.35)
            if kind == 'flaky' and i == 2 and FAIL['enabled']:
                return self.reply('temporary unavailable', status=503)
            prose = '这是第%s章的测试正文，人物和事件应当完整保留。' % i
            body = '<p>'+prose*35+'</p>'
            if kind == 'mixed':
                body = '不应丢失的直接正文。'*40 + '<p>段落甲。</p><p>段落乙。</p><p>段落丙。</p>'
            if kind == 'locked' and i == 3:
                body = '<p>'+'本章节为付费内容，请登录后购买阅读全文。'*30+'</p>'
            return self.reply('<html><h1>第%d章 测试</h1><div id="story">%s</div></html>' % (i,body))
        self.reply('not found', status=404)

server = ThreadingHTTPServer(('127.0.0.1',18871), Origin)
threading.Thread(target=server.serve_forever,daemon=True).start()
log = (RUNTIME / 'app.log').open('a')
env = {**os.environ, 'PYTHONPATH': str(ROOT), 'PORT': '18870',
       'NOVELCRAWL_DATA': str(RUNTIME / 'data'), 'NOVELCRAWL_DELAY': '0.05',
       'PYTHONUNBUFFERED': '1'}
child = subprocess.Popen([sys.executable,'-m','novelcrawl.server'],cwd=RUNTIME,env=env,stdout=log,stderr=log)
(RUNTIME/'process.json').write_text(json.dumps({'harness_pid':os.getpid(),'app_pid':child.pid,'app_port':18870,'origin_port':18871}))
def stop(*_):
    child.terminate()
    try: child.wait(timeout=5)
    except subprocess.TimeoutExpired: child.kill(); child.wait()
    server.shutdown()
    log.close()
    raise SystemExit(0)
signal.signal(signal.SIGTERM,stop)
signal.signal(signal.SIGINT,stop)
print('UAT: crawler=18870, fixture-origin=18871, isolated runtime='+str(RUNTIME),flush=True)
try:
    while child.poll() is None: time.sleep(.5)
finally:
    if child.poll() is None: child.terminate()
