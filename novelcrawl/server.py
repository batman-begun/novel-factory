"""UI local: FastAPI + 1 trang HTML. Không build step, không JS framework."""
from __future__ import annotations
import asyncio
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, field_validator

from . import db as D
from . import pipeline as P
from .fetch import Fetcher

DATA = os.environ.get("NOVELCRAWL_DATA", "data")
DELAY = float(os.environ.get("NOVELCRAWL_DELAY", "1.0"))
STATIC = Path(__file__).parent / "static"

db = D.DB(os.path.join(DATA, "crawl.db"))
fetcher = Fetcher(os.path.join(DATA, "raw"), delay=DELAY)
app = FastAPI(title="novelcrawl")

# Translation/audit has its own database and leaves crawling state unchanged.
from noveltranslate.api import create_router
app.include_router(create_router(DATA))


def valid_url(value: str) -> str:
    value = value.strip()
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or re.search(r"\s", value) or parsed.username or parsed.password):
            raise ValueError()
        parsed.port  # validates malformed/out-of-range ports
    except ValueError:
        raise ValueError("URL phải là http(s) với hostname hợp lệ") from None
    return value


class NewJob(BaseModel):
    url: str
    autostart: bool = True

    @field_validator("url")
    @classmethod
    def check_url(cls, value):
        return valid_url(value)


class SiteConfig(BaseModel):
    host: str
    toc_url: str | None = None
    chapter_url: str | None = None
    toc_next: str | None = None
    toc: str | None = None
    content: str | None = None
    title: str | None = None
    author: str | None = None
    remove: list[str] = []
    follow_next: bool = True


CONFIG_DIR = "configs"


@app.on_event("startup")
def _startup():
    recovered = db.recover_on_start()
    if recovered:
        print(f"[recover] {len(recovered)} job interrupted → resume được: {recovered}")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/probe")
def api_probe(url: str):
    try:
        url = valid_url(url)
    except ValueError as e:
        raise HTTPException(422, str(e))
    try:
        return P.probe(url, fetcher)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, str(e))


@app.get("/api/candidates")
def api_candidates(url: str):
    """Gợi ý selector cho site lạ: lấy trang sách + trang chương đầu tiên."""
    from urllib.parse import urlparse

    from .sources import content_candidates, toc_candidates
    try:
        url = valid_url(url)
    except ValueError as e:
        raise HTTPException(422, str(e))
    try:
        pg = fetcher.get(url)
        host = urlparse(pg.final_url).netloc
        adapter, plan, _ = P.resolve_plan(pg, fetcher, url)
        target = plan.urls[0] if plan.urls else pg.final_url
        chapter = pg if target == pg.final_url else fetcher.get(target, referer=pg.final_url)
        return {"host": host, "chapter_url": target,
                "content": content_candidates(chapter.html),
                "toc": toc_candidates(pg.html)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, str(e))


@app.get("/api/configs")
def api_list_configs():
    if not os.path.isdir(CONFIG_DIR):
        return []
    out = []
    for name in sorted(os.listdir(CONFIG_DIR)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(CONFIG_DIR, name), encoding="utf-8") as f:
            try:
                cfg = json.load(f)
            except Exception:
                continue
        if not isinstance(cfg, dict) or name == "mirrors.json":
            continue
        cfg["host"] = cfg.get("host") or name[:-5]
        out.append(cfg)
    return out


@app.post("/api/configs")
def api_save_config(cfg: SiteConfig):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]+)?", cfg.host):
        raise HTTPException(422, "host không hợp lệ")
    os.makedirs(CONFIG_DIR, exist_ok=True)
    path = os.path.join(CONFIG_DIR, f"{cfg.host}.json")
    try:
        body = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        body = {}
    for k, v in cfg.model_dump(exclude_unset=True).items():
        if v in (None, "", []):
            body.pop(k, None)
        else:
            body[k] = v
    body.setdefault("follow_next", True)
    P._atomic_json(path, body)
    return {"saved": path, "config": body}


@app.delete("/api/configs/{host}")
def api_delete_config(host: str):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]+)?", host):
        raise HTTPException(422, "host không hợp lệ")
    path = os.path.join(CONFIG_DIR, f"{host}.json")
    if os.path.exists(path):
        os.remove(path)
        return {"deleted": path}
    raise HTTPException(404, "không có config")


@app.post("/api/jobs")
def api_create(job: NewJob):
    jid, created = db.create_or_reuse(job.url)
    if job.autostart and (created or db.state_of(jid) == D.QUEUED):
        P.start(jid, db, fetcher, DATA)
    return db.job(jid)


@app.get("/api/jobs")
def api_jobs(limit: int | None = Query(None, ge=1, le=500), offset: int = Query(0, ge=0)):
    out = []
    for j in db.jobs(limit=limit, offset=offset):
        stats = db.task_stats(j["id"])
        out.append({**j, "stats": stats})
    return out


@app.get("/api/jobs/{jid}")
def api_job(jid: str):
    j = db.job(jid)
    if not j:
        raise HTTPException(404)
    return {**j, "stats": db.task_stats(jid)}


@app.post("/api/jobs/{jid}/pause")
def api_pause(jid: str):
    j = db.job(jid)
    if not j:
        raise HTTPException(404)
    if j["state"] in D.ACTIVE:
        db.set_state(jid, D.PAUSED)
    return db.job(jid)


@app.post("/api/jobs/{jid}/resume")
def api_resume(jid: str):
    j = db.job(jid)
    if not j:
        raise HTTPException(404)
    if j["state"] in D.RESUMABLE | {D.QUEUED}:
        worker = P.RUNNING.get(jid)
        if worker and worker.is_alive():
            raise HTTPException(409, "worker đang dừng; thử resume sau một lát")
        db.update_meta(jid, error=None)
        db.reset_failed(jid)
        fetcher.reset_hosts([j["url"], *(task["url"] for task in db.tasks(jid))])
        db.set_state(jid, D.CRAWLING if j["pages_total"] else D.QUEUED)
        P.start(jid, db, fetcher, DATA)
    return db.job(jid)


@app.post("/api/jobs/{jid}/cancel")
def api_cancel(jid: str):
    if not db.job(jid):
        raise HTTPException(404)
    db.set_state(jid, D.CANCELLED)
    return db.job(jid)


@app.get("/api/jobs/{jid}/download")
def api_download(jid: str):
    j = db.job(jid)
    if not j or not j.get("xlsx_path") or not os.path.exists(j["xlsx_path"]):
        raise HTTPException(404, "chưa có file")
    return FileResponse(j["xlsx_path"], filename=os.path.basename(j["xlsx_path"]))


@app.get("/api/jobs/{jid}/events")
async def api_events(jid: str):
    async def gen():
        last = None
        while True:
            j = db.job(jid)
            if not j:
                break
            payload = {"id": j["id"], "state": j["state"], "pages_total": j["pages_total"],
                       "pages_done": j["pages_done"], "chapters": j["chapters"],
                       "error": j["error"], "completeness": j["completeness"],
                       "stats": db.task_stats(jid)}
            s = json.dumps(payload, ensure_ascii=False)
            if s != last:
                last = s
                yield f"data: {s}\n\n"
            if j["state"] in (D.DONE, D.PARTIAL, D.FAILED, D.CANCELLED):
                break
            await asyncio.sleep(0.6)
    return StreamingResponse(gen(), media_type="text/event-stream")


def main():
    import uvicorn
    port = int(os.environ.get("PORT", "8770"))
    print(f"→ http://127.0.0.1:{port}  (data={DATA}, delay={DELAY}s)")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    sys.exit(main())
