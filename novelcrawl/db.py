"""State machine cho job crawl.

Nguyên tắc: MỌI tiến độ nằm trong SQLite, không nằm trong RAM.
Nhờ vậy kill -9 giữa crawl vẫn resume được, và pause là state thật
(không phải cờ trong bộ nhớ sẽ mất khi restart).
"""
from __future__ import annotations
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager

DDL = """
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY,
  url TEXT NOT NULL,
  template TEXT,
  title TEXT, author TEXT, status_note TEXT,
  state TEXT NOT NULL,
  error TEXT,
  pages_total INTEGER DEFAULT 0,
  pages_done INTEGER DEFAULT 0,
  chapters INTEGER DEFAULT 0,
  chars INTEGER DEFAULT 0,
  xlsx_path TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks(
  job_id TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  url TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER DEFAULT 0,
  http_status INTEGER,
  bytes INTEGER,
  error TEXT,
  updated_at REAL,
  PRIMARY KEY(job_id, ordinal)
);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(job_id, state);
"""

# job.state
QUEUED, DISCOVERING, CRAWLING, PAUSED, ASSEMBLING, DONE, FAILED, CANCELLED, INTERRUPTED = (
    "queued", "discovering", "crawling", "paused", "assembling",
    "done", "failed", "cancelled", "interrupted")

PARTIAL = "partial"
ACTIVE = {QUEUED, DISCOVERING, CRAWLING, ASSEMBLING}
RESUMABLE = {PAUSED, INTERRUPTED, FAILED}


def now() -> float:
    return time.time()


class DB:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with self._c() as c:
            c.executescript(DDL)
            columns = {r[1] for r in c.execute("PRAGMA table_info(jobs)")}
            if "completeness" not in columns:
                c.execute("ALTER TABLE jobs ADD COLUMN completeness TEXT DEFAULT 'unknown'")

    @contextmanager
    def _c(self):
        c = sqlite3.connect(self.path, timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=15000")
        try:
            yield c
            c.commit()
        finally:
            c.close()

    # ---------- jobs ----------
    def create_job(self, url: str, template: str | None = None) -> str:
        jid = uuid.uuid4().hex[:12]
        with self._c() as c:
            c.execute("INSERT INTO jobs(id,url,template,state,created_at,updated_at) "
                      "VALUES(?,?,?,?,?,?)",
                      (jid, url, template, QUEUED, now(), now()))
        return jid

    def job(self, jid: str) -> dict | None:
        with self._c() as c:
            r = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        return dict(r) if r else None

    def jobs(self, limit: int | None = None, offset: int = 0) -> list[dict]:
        with self._c() as c:
            rs = c.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ? OFFSET ?",
                           (limit if limit is not None else -1, offset)).fetchall()
        return [dict(r) for r in rs]

    def create_or_reuse(self, url: str) -> tuple[str, bool]:
        """Serialize dedup and insert, independently of list pagination."""
        states = sorted(ACTIVE | {PAUSED, INTERRUPTED})
        with self._c() as c:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute("SELECT id FROM jobs WHERE url=? AND state IN ("
                          + ",".join("?" for _ in states) + ") LIMIT 1",
                          (url, *states)).fetchone()
            if r:
                return r["id"], False
            jid = uuid.uuid4().hex[:12]
            c.execute("INSERT INTO jobs(id,url,state,created_at,updated_at) VALUES(?,?,?,?,?)",
                      (jid, url, QUEUED, now(), now()))
            return jid, True

    def set_state(self, jid: str, state: str, error: str | None = None) -> None:
        with self._c() as c:
            c.execute("UPDATE jobs SET state=?, error=COALESCE(?,error), updated_at=? WHERE id=?",
                      (state, error, now(), jid))

    def activate(self, jid: str, state: str) -> bool:
        with self._c() as c:
            cur = c.execute("UPDATE jobs SET state=?, updated_at=? WHERE id=? "
                            "AND state NOT IN (?,?)",
                            (state, now(), jid, PAUSED, CANCELLED))
            return bool(cur.rowcount)

    def state_of(self, jid: str) -> str | None:
        with self._c() as c:
            r = c.execute("SELECT state FROM jobs WHERE id=?", (jid,)).fetchone()
        return r["state"] if r else None

    def update_meta(self, jid: str, **kw) -> None:
        if not kw:
            return
        cols = ", ".join(f"{k}=?" for k in kw)
        with self._c() as c:
            c.execute(f"UPDATE jobs SET {cols}, updated_at=? WHERE id=?",
                      (*kw.values(), now(), jid))

    # ---------- tasks ----------
    def tasks(self, jid: str) -> list[dict]:
        with self._c() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM tasks WHERE job_id=? ORDER BY ordinal", (jid,))]

    def set_tasks(self, jid: str, urls: list[str]) -> None:
        with self._c() as c:
            c.execute("DELETE FROM tasks WHERE job_id=?", (jid,))
            c.executemany(
                "INSERT INTO tasks(job_id,ordinal,url,state) VALUES(?,?,?,'pending')",
                [(jid, i, u) for i, u in enumerate(urls, 1)])
            c.execute("UPDATE jobs SET pages_total=?, updated_at=? WHERE id=?",
                      (len(urls), now(), jid))

    def next_pending(self, jid: str) -> dict | None:
        with self._c() as c:
            r = c.execute("SELECT * FROM tasks WHERE job_id=? AND state='pending' "
                          "ORDER BY ordinal LIMIT 1", (jid,)).fetchone()
        return dict(r) if r else None

    def mark_task(self, jid: str, ordinal: int, state: str, **kw) -> None:
        fields = {"state": state, "updated_at": now(), **kw}
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._c() as c:
            c.execute(f"UPDATE tasks SET {cols} WHERE job_id=? AND ordinal=?",
                      (*fields.values(), jid, ordinal))
            done = c.execute("SELECT COUNT(*) n FROM tasks WHERE job_id=? AND state='done'",
                             (jid,)).fetchone()["n"]
            c.execute("UPDATE jobs SET pages_done=?, updated_at=? WHERE id=?",
                      (done, now(), jid))

    def reset_failed(self, jid: str) -> int:
        with self._c() as c:
            cur = c.execute("UPDATE tasks SET state='pending', attempts=0 "
                            "WHERE job_id=? AND state='failed'", (jid,))
            return cur.rowcount

    def task_stats(self, jid: str) -> dict:
        with self._c() as c:
            rs = c.execute("SELECT state, COUNT(*) n FROM tasks WHERE job_id=? "
                           "GROUP BY state", (jid,)).fetchall()
        return {r["state"]: r["n"] for r in rs}

    # ---------- recovery ----------
    def recover_on_start(self) -> list[str]:
        """Job đang chạy dở khi process chết → interrupted (resume được)."""
        with self._c() as c:
            rs = c.execute("SELECT id FROM jobs WHERE state IN (?,?,?,?)",
                           (QUEUED, DISCOVERING, CRAWLING, ASSEMBLING)).fetchall()
            ids = [r["id"] for r in rs]
            for i in ids:
                c.execute("UPDATE jobs SET state=?, updated_at=? WHERE id=?",
                          (INTERRUPTED, now(), i))
        return ids
