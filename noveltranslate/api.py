"""Routes for the existing local app; credentials are never accepted in JSON."""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .core import Glossary, Invalid, Settings
from .engine import Engine, Manager
from .export import export_run
from .providers import HTTPProvider, Profile, ProviderError
from .store import Store


class ImportBody(BaseModel):
    path: str


class RunBody(BaseModel):
    book_id: str
    profile: dict
    settings: dict = Field(default_factory=dict)
    glossary: list[dict] = Field(default_factory=list)
    allow_partial: bool = False
    start_chapter: int | None = None
    end_chapter: int | None = None
    autostart: bool = False


class AuditBody(BaseModel):
    profile: dict
    settings: dict | None = None
    autostart: bool = False


class ProfileBody(BaseModel):
    profile: dict


class LockBody(BaseModel):
    locked: bool


class ContextBody(BaseModel):
    status: Literal["confirmed", "rejected"]


def create_router(data_root, *, provider_factory=HTTPProvider):
    root = Path(data_root).resolve()
    folder = root / "translation"
    folder.mkdir(parents=True, exist_ok=True)
    store = Store(folder / "state.db")
    manager = Manager(store, provider_factory)

    @asynccontextmanager
    async def lifespan(app):
        store.recover()
        yield

    router = APIRouter(lifespan=lifespan)

    def safe(call):
        try:
            return call()
        except Invalid as exc:
            raise HTTPException(422, str(exc)) from None
        except (ValueError, TypeError, KeyError):
            raise HTTPException(422, "Invalid configuration or source data") from None
        except OSError:
            raise HTTPException(
                422, "Source/export could not be read or written"
            ) from None
        except ProviderError as exc:
            raise HTTPException(503, exc.code) from None

    @router.get("/translate")
    def page():
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    @router.get("/api/translation/candidates")
    def candidates():
        base = root / "books"
        return (
            [
                {"path": str(p.parent), "name": p.parent.name}
                for p in sorted(base.glob("*/blocks.jsonl"))
            ]
            if base.exists()
            else []
        )

    @router.post("/api/translation/books")
    def import_book(body: ImportBody):
        def action():
            path = Path(body.path).resolve()
            if not path.is_relative_to(root / "books"):
                raise Invalid("Choose a source inside this data root/books")
            book = store.import_source(path)
            return {k: v for k, v in book.items() if k != "units"}

        return safe(action)

    @router.get("/api/translation/books")
    def books():
        return store.books()

    @router.get("/api/translation/credentials")
    def credentials():
        return {
            name: bool(os.getenv(name))
            for name in ["GEMINI_API_KEY", "OPENROUTER_API_KEY"]
        }

    @router.post("/api/translation/preflight")
    def preflight(body: ProfileBody):
        def action():
            provider_factory(Profile(**body.profile)).preflight()
            return {"ok": True, "generation_called": False, "billing_verified": False}

        return safe(action)

    @router.post("/api/translation/runs")
    def create(body: RunBody):
        def action():
            jid = store.create_translation(
                body.book_id,
                Profile(**body.profile),
                Settings(**body.settings),
                Glossary(body.glossary),
                allow_partial=body.allow_partial,
                start_chapter=body.start_chapter,
                end_chapter=body.end_chapter,
            )
            if body.autostart:
                manager.start(jid)
            return store.summary(jid)

        return safe(action)

    @router.get("/api/translation/runs")
    def runs():
        return store.runs()

    @router.get("/api/translation/runs/{jid}")
    def job(jid: str):
        return safe(lambda: store.summary(jid))

    @router.get("/api/translation/runs/{jid}/plan")
    def plan(jid: str):
        return safe(lambda: Engine(store).preview(jid))

    @router.post("/api/translation/runs/{jid}/audit")
    def audit(jid: str, body: AuditBody):
        def action():
            aid = store.create_audit(
                jid,
                Profile(**body.profile),
                Settings(**body.settings) if body.settings else None,
            )
            if body.autostart:
                manager.start(aid)
            return store.summary(aid)

        return safe(action)

    @router.post("/api/translation/runs/{jid}/{action}")
    def control(
        jid: str, action: Literal["start", "pause", "resume", "cancel", "retry_failed"]
    ):
        def call():
            manager.control(jid, action)
            return store.summary(jid)

        return safe(call)

    @router.get("/api/translation/runs/{jid}/review")
    def review(
        jid: str, offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)
    ):
        return safe(lambda: store.review_page(jid, offset, limit))

    @router.post("/api/translation/revisions/{rid}/lock")
    def lock(rid: str, body: LockBody):
        return safe(lambda: (store.lock(rid, body.locked), {"ok": True})[1])

    @router.get("/api/translation/runs/{jid}/context")
    def context(jid: str):
        return safe(lambda: store.entries(jid))

    @router.post("/api/translation/runs/{jid}/context/{eid}")
    def context_status(jid: str, eid: str, body: ContextBody):
        return safe(
            lambda: (store.confirm_entry(jid, eid, body.status), {"ok": True})[1]
        )

    @router.get("/api/translation/runs/{jid}/download")
    def download(
        jid: str,
        format: Literal["xlsx", "jsonl", "txt", "docx"] = "xlsx",
        allow_partial: bool = False,
        tts: bool = False,
    ):
        def action():
            store.run(jid)
            # Run identity resolved in SQLite; no caller-controlled path components.
            path = folder / "exports" / f'{jid}{"-tts" if tts else ""}.{format}'
            export_run(store, jid, path, allow_partial=allow_partial, tts=tts)
            return FileResponse(path, filename=path.name)

        return safe(action)

    # Test harnesses can exercise the same router with an in-process provider.
    router.translation_store = store
    router.translation_manager = manager
    return router
