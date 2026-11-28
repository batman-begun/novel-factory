"""CLI — dùng được không cần UI.

    python -m novelcrawl probe  <url>
    python -m novelcrawl crawl  <url> [--data data] [--delay 1.0]
    python -m novelcrawl resume <job_id>
    python -m novelcrawl jobs
    python -m novelcrawl pause  <job_id>

Ctrl-C giữa crawl = pause thật (state nằm trong SQLite, không mất tiến độ).
"""
from __future__ import annotations
import argparse
import json
import os
import sys

from . import db as D
from . import pipeline as P
from .fetch import Fetcher


def _open(args):
    d = D.DB(os.path.join(args.data, "crawl.db"))
    f = Fetcher(os.path.join(args.data, "raw"), delay=args.delay)
    return d, f


def cmd_probe(args):
    d, f = _open(args)
    r = P.probe(args.target, f)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r["chapters_found"] else 1


def _summary(d, jid):
    j = d.job(jid)
    if not j:
        print("không có job", jid)
        return 1
    print(f"\nstate    : {j['state']}")
    print(f"đầy đủ   : {j.get('completeness', 'unknown')}")
    print(f"chương   : {j['chapters']}")
    print(f"chữ Hán  : {j['chars']:,}" if j["chars"] else "chữ Hán  : 0")
    print(f"trang    : {j['pages_done']}/{j['pages_total']}")
    if j["error"]:
        print(f"lỗi      : {j['error']}")
    if j["xlsx_path"]:
        print(f"xlsx     : {j['xlsx_path']}")
    return 0 if j["state"] == D.DONE else 1


def cmd_crawl(args):
    d, f = _open(args)
    jid = d.create_job(args.target)
    print(f"job {jid} → {args.target}")
    print("Ctrl-C để pause (resume được sau)")
    try:
        P.run_job(jid, d, f, args.data)
    except KeyboardInterrupt:
        d.set_state(jid, D.PAUSED)
        print(f"\n^C → paused. Tiếp tục: python -m novelcrawl resume {jid} --data {args.data}")
        return 130
    return _summary(d, jid)


def cmd_resume(args):
    d, f = _open(args)
    j = d.job(args.target)
    if not j:
        print("không có job", args.target)
        return 1
    d.reset_failed(j["id"])
    d.set_state(j["id"], D.CRAWLING if j["pages_total"] else D.QUEUED)
    try:
        P.run_job(j["id"], d, f, args.data)
    except KeyboardInterrupt:
        d.set_state(j["id"], D.PAUSED)
        print("\n^C → paused")
        return 130
    return _summary(d, j["id"])


def cmd_pause(args):
    d, _ = _open(args)
    if not d.job(args.target):
        print("không có job", args.target)
        return 1
    d.set_state(args.target, D.PAUSED)
    print("paused", args.target)
    return 0


def cmd_jobs(args):
    d, _ = _open(args)
    jobs = d.jobs()
    if not jobs:
        print("chưa có job")
        return 0
    print(f"{'id':14s} {'state':12s} {'trang':>9s} {'chương':>7s}  title")
    for j in jobs:
        print(f"{j['id']:14s} {j['state']:12s} "
              f"{j['pages_done']:>4d}/{j['pages_total']:<4d} {j['chapters']:>7d}  "
              f"{(j['title'] or j['url'])[:46]}")
    return 0


def main(argv=None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", default="data", help="thư mục dữ liệu (default: data)")
    common.add_argument("--delay", type=float, default=1.0, help="giây giữa 2 request")

    ap = argparse.ArgumentParser(prog="novelcrawl")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", parents=[common], help="kiểm tra URL: template, số chương, mẫu text")
    p.add_argument("target")
    p.set_defaults(fn=cmd_probe)

    p = sub.add_parser("crawl", parents=[common], help="crawl và xuất xlsx")
    p.add_argument("target")
    p.set_defaults(fn=cmd_crawl)

    p = sub.add_parser("resume", parents=[common], help="chạy tiếp job đã pause/interrupted/failed")
    p.add_argument("target", help="job id")
    p.set_defaults(fn=cmd_resume)

    p = sub.add_parser("pause", parents=[common], help="pause job")
    p.add_argument("target", help="job id")
    p.set_defaults(fn=cmd_pause)

    p = sub.add_parser("jobs", parents=[common], help="liệt kê job")
    p.set_defaults(fn=cmd_jobs)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
