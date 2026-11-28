"""CLI: source import → plan → run → audit → export; no API call during plan."""

from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

from .core import Glossary, Invalid, Settings
from .engine import Engine
from .export import export_run
from .providers import HTTPProvider, Profile, ProviderError
from .store import Store


def load(path, default=None):
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else default


def main(argv=None):
    ap = argparse.ArgumentParser(prog="noveltranslate")
    ap.add_argument("--data", default="data", help="same data root as novelcrawl")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("import")
    p.add_argument("directory")
    sub.add_parser("books")
    sub.add_parser("jobs")
    p = sub.add_parser("create")
    p.add_argument("book")
    p.add_argument("--profile", required=True)
    p.add_argument("--settings")
    p.add_argument("--glossary")
    p.add_argument("--allow-partial", action="store_true")
    p.add_argument("--start", type=int)
    p.add_argument("--end", type=int)
    p = sub.add_parser("audit")
    p.add_argument("parent")
    p.add_argument("--profile", required=True)
    p.add_argument("--settings")
    for command in ["plan", "run", "resume", "pause", "cancel", "retry_failed", "show"]:
        p = sub.add_parser(command)
        p.add_argument("job")
    p = sub.add_parser("preflight")
    p.add_argument("--profile", required=True)
    p = sub.add_parser("export")
    p.add_argument("job")
    p.add_argument("path")
    p.add_argument("--allow-partial", action="store_true")
    p.add_argument("--tts", action="store_true")
    args = ap.parse_args(argv)
    store = Store(Path(args.data) / "translation" / "state.db")
    engine = Engine(store)
    try:
        command = args.command
        if command == "import":
            r = store.import_source(args.directory)
            r = {k: v for k, v in r.items() if k != "units"}
        elif command == "books":
            r = store.books()
        elif command == "jobs":
            r = store.runs()
        elif command == "preflight":
            HTTPProvider(Profile(**load(args.profile))).preflight()
            r = {"preflight": "ok", "generation_called": False}
        elif command == "create":
            jid = store.create_translation(
                args.book,
                Profile(**load(args.profile)),
                Settings(**load(args.settings, {})),
                Glossary(load(args.glossary, [])),
                allow_partial=args.allow_partial,
                start_chapter=args.start,
                end_chapter=args.end,
            )
            r = store.summary(jid)
        elif command == "audit":
            jid = store.create_audit(
                args.parent,
                Profile(**load(args.profile)),
                Settings(**load(args.settings)) if args.settings else None,
            )
            r = store.summary(jid)
        elif command == "plan":
            r = engine.preview(args.job)
        elif command == "show":
            r = store.summary(args.job)
        elif command in ["pause", "cancel"]:
            store.control(args.job, command)
            r = store.summary(args.job)
        elif command in ["run", "resume", "retry_failed"]:
            if command in ["resume", "retry_failed"]:
                store.control(args.job, command)
            try:
                engine.run(args.job)
            except KeyboardInterrupt:
                store.control(args.job, "pause")
                print("Paused; resume with the same data directory.", file=sys.stderr)
            r = store.summary(args.job)
        elif command == "export":
            r = export_run(
                store,
                args.job,
                args.path,
                allow_partial=args.allow_partial,
                tts=args.tts,
            )
        print(json.dumps(r, ensure_ascii=False, indent=2))
        if command in ["run", "resume", "retry_failed"] and r["state"] not in {
            "completed",
            "completed_with_issues",
        }:
            return 1
        return 0
    except (Invalid, ProviderError, OSError, ValueError, TypeError) as exc:
        # Validation messages contain no API credentials; provider exceptions are sanitized codes.
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
