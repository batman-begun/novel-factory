"""SQLite snapshots, jobs, leases and atomic result/context checkpoints."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .core import (
    Glossary,
    Invalid,
    Settings,
    canonical,
    chunk_units,
    digest,
    source_snapshot,
    work_units,
)
from .providers import Profile

DDL = """
CREATE TABLE IF NOT EXISTS books(id TEXT PRIMARY KEY, data TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS runs(
 id TEXT PRIMARY KEY, book_id TEXT NOT NULL, stage TEXT NOT NULL, parent_id TEXT,
 profile TEXT NOT NULL, settings TEXT NOT NULL, glossary TEXT NOT NULL, targets TEXT NOT NULL,
 state TEXT NOT NULL, error TEXT, retry_at REAL, partial INTEGER NOT NULL DEFAULT 0,
 owner TEXT, lease_until REAL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL, position TEXT NOT NULL, payload TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
 request TEXT, error TEXT, cache_epoch INTEGER NOT NULL DEFAULT 0, UNIQUE(run_id,position));
CREATE INDEX IF NOT EXISTS tasks_order ON tasks(run_id,position);
CREATE TABLE IF NOT EXISTS attempts(
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL, task_id TEXT NOT NULL,
 request_hash TEXT, response TEXT, error TEXT, created REAL NOT NULL, valid INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS revisions(
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL, task_id TEXT NOT NULL, unit_id TEXT NOT NULL,
 parent_id TEXT, data TEXT NOT NULL, locked INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS revision_identity ON revisions(run_id,unit_id);
CREATE TABLE IF NOT EXISTS context_entries(
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL, task_id TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rate_events(
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, at REAL NOT NULL, tokens INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS rate_scope ON rate_events(scope,at);
CREATE TABLE IF NOT EXISTS provider_cooldowns(scope TEXT PRIMARY KEY, until REAL NOT NULL, error TEXT);

"""
TERMINAL = {"completed", "completed_with_issues", "cancelled"}


class LeaseLost(RuntimeError):
    pass


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as c:
            c.executescript(DDL)

    @contextmanager
    def connection(self, immediate=False):
        c = sqlite3.connect(self.path, timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=15000")
        try:
            if immediate:
                c.execute("BEGIN IMMEDIATE")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def import_source(self, path):
        book = source_snapshot(path)
        with self.connection() as c:
            c.execute(
                "INSERT OR IGNORE INTO books VALUES(?,?,?)",
                (book["id"], canonical(book), time.time()),
            )
        return book

    def book(self, book_id):
        with self.connection() as c:
            row = c.execute("SELECT data FROM books WHERE id=?", (book_id,)).fetchone()
        if not row:
            raise Invalid("Book snapshot not found")
        return json.loads(row["data"])

    def books(self):
        with self.connection() as c:
            rows = c.execute(
                "SELECT json_remove(data,'$.units') AS data FROM books ORDER BY created DESC"
            ).fetchall()
        return [json.loads(r["data"]) for r in rows]

    @staticmethod
    def _decode_run(row):
        if not row:
            raise Invalid("Run not found")
        result = dict(row)
        for k in ["profile", "settings", "glossary", "targets"]:
            result[k] = json.loads(result[k])
        return result

    def run(self, run_id):
        with self.connection() as c:
            row = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return self._decode_run(row)

    def runs(self):
        with self.connection() as c:
            ids = [
                r[0]
                for r in c.execute(
                    "SELECT id FROM runs ORDER BY created DESC LIMIT 100"
                )
            ]
        return [self.summary(i) for i in ids]

    def create_translation(
        self,
        book_id,
        profile: Profile,
        settings: Settings,
        glossary: Glossary,
        *,
        allow_partial=False,
        start_chapter=None,
        end_chapter=None,
    ):
        book = self.book(book_id)
        if book["quality"]["status"] != "checked" and not allow_partial:
            raise Invalid(
                "Source quality unknown/failed: explicitly allow partial to continue"
            )
        units = work_units(book["units"], settings)
        selected = [
            u
            for u in units
            if (start_chapter is None or u["chapter"] >= start_chapter)
            and (end_chapter is None or u["chapter"] <= end_chapter)
        ]
        if not selected:
            raise Invalid("Selected chapter range is empty")
        partial = len(selected) != len(units) or book["quality"]["status"] != "checked"
        return self._create(
            book_id, "translate", profile, settings, glossary, selected, partial=partial
        )

    def create_audit(
        self, parent_id, profile: Profile, settings: Settings | None = None
    ):
        parent = self.run(parent_id)
        if parent["stage"] != "translate" or parent["state"] not in {
            "completed",
            "completed_with_issues",
        }:
            raise Invalid("Audit requires a completed translation run")
        settings = settings or Settings(**parent["settings"])
        revisions = {r["unit_id"]: r for r in self.revisions(parent_id)}
        if set(revisions) != {t["id"] for t in parent["targets"]}:
            raise Invalid(
                "Translation has missing targets; repair before starting full audit"
            )
        targets = []
        for t in parent["targets"]:
            rev = revisions[t["id"]]
            targets.append(
                {
                    **t,
                    "base_revision": rev["id"],
                    "base_hash": digest(rev["paragraphs"]),
                    "raw_vi": rev["paragraphs"],
                    "locked": bool(rev["locked"]),
                }
            )
        return self._create(
            parent["book_id"],
            "audit",
            profile,
            settings,
            Glossary(parent["glossary"]),
            targets,
            parent_id=parent_id,
            partial=bool(parent["partial"]),
        )

    def _create(
        self,
        book_id,
        stage,
        profile,
        settings,
        glossary,
        targets,
        *,
        parent_id=None,
        partial=False,
    ):
        rid = uuid.uuid4().hex[:16]
        now = time.time()
        with self.connection(immediate=True) as c:
            c.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    book_id,
                    stage,
                    parent_id,
                    canonical(profile.as_dict()),
                    canonical(settings.as_dict()),
                    canonical(glossary.rules),
                    canonical(targets),
                    "queued",
                    None,
                    None,
                    int(partial),
                    None,
                    None,
                    now,
                    now,
                ),
            )
            for n, group in enumerate(chunk_units(targets, settings)):
                c.execute(
                    "INSERT INTO tasks(id,run_id,position,payload) VALUES(?,?,?,?)",
                    (uuid.uuid4().hex, rid, f"{n:08d}", canonical(group)),
                )
        return rid

    def summary(self, run_id):
        self.recover()
        with self.connection() as c:
            row=c.execute("SELECT id,book_id,stage,parent_id,profile,settings,glossary,state,error,retry_at,partial,"
                          "owner,lease_until,created,updated,json_array_length(targets) AS target_count "
                          "FROM runs WHERE id=?",(run_id,)).fetchone()
            if not row:raise Invalid("Run not found")
            result=dict(row)
            for key in ('profile','settings','glossary'):result[key]=json.loads(result[key])
            result['tasks']={r[0]:r[1] for r in c.execute("SELECT state,count(*) FROM tasks WHERE run_id=? GROUP BY state",(run_id,))}
            result['result_count']=c.execute("SELECT count(DISTINCT unit_id) FROM revisions WHERE run_id=?",(run_id,)).fetchone()[0]
            usage=c.execute("SELECT "
                "coalesce(sum(CASE WHEN coalesce(json_extract(response,'$.cache_hit'),0)=0 THEN json_extract(response,'$.reply.usage.input_tokens') ELSE 0 END),0),"
                "coalesce(sum(CASE WHEN coalesce(json_extract(response,'$.cache_hit'),0)=0 THEN json_extract(response,'$.reply.usage.output_tokens') ELSE 0 END),0),"
                "coalesce(sum(CASE WHEN coalesce(json_extract(response,'$.cache_hit'),0)=0 THEN json_extract(response,'$.reply.usage.total_tokens') ELSE 0 END),0),"
                "coalesce(sum(CASE WHEN coalesce(json_extract(response,'$.cache_hit'),0)=0 THEN 1 ELSE 0 END),0),"
                "coalesce(sum(CASE WHEN json_extract(response,'$.cache_hit')=1 THEN 1 ELSE 0 END),0),"
                "coalesce(sum(CASE WHEN coalesce(json_extract(response,'$.cache_hit'),0)=0 AND coalesce(json_extract(response,'$.reply.usage.total_tokens'),0)=0 THEN 1 ELSE 0 END),0) "
                "FROM attempts WHERE run_id=?",(run_id,)).fetchone()
            result['usage']=dict(zip(('input_tokens','output_tokens','total_tokens','generation_attempts','cache_hits','unknown_usage_attempts'),usage))
            result['title']=c.execute("SELECT json_extract(data,'$.title') FROM books WHERE id=?",(result['book_id'],)).fetchone()[0]
            result['issues']=[dict(r) for r in c.execute("SELECT id,position,state,error FROM tasks WHERE run_id=? AND state IN ('failed','needs_review') ORDER BY position LIMIT 20",(run_id,))]
        result['live_worker']=bool(result.pop('owner') and (result['lease_until'] or 0)>time.time())
        result.pop('lease_until')
        return result

    def run_state(self, run_id):
        with self.connection() as c:
            row = c.execute("SELECT state FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise Invalid("Run not found")
        return row[0]

    @staticmethod
    def _owned(c, run_id, owner):
        r = c.execute("SELECT state,owner,lease_until FROM runs WHERE id=?", (run_id,)).fetchone()
        if not r or r["owner"] != owner or (r["lease_until"] or 0) < time.time():
            raise LeaseLost("Worker lease expired or superseded")
        return r

    def acquire(self, run_id, owner, ttl=150):
        now = time.time()
        with self.connection(immediate=True) as c:
            r = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not r:
                raise Invalid("Run not found")
            if (r["retry_at"] or 0) > now:
                return False
            if r["state"] not in {"queued", "running"} or (
                r["owner"] and (r["lease_until"] or 0) > now
            ):
                return False
            c.execute(
                "UPDATE runs SET owner=?,lease_until=?,state='running',updated=? WHERE id=?",
                (owner, now + ttl, now, run_id),
            )
            c.execute(
                "UPDATE tasks SET state='pending' WHERE run_id=? AND state='running'",
                (run_id,),
            )
        return True

    def touch(self, run_id, owner):
        with self.connection(immediate=True) as c:
            self._owned(c, run_id, owner)
            c.execute(
                "UPDATE runs SET lease_until=?,updated=? WHERE id=?",
                (time.time() + 150, time.time(), run_id),
            )

    def release(self, run_id, owner):
        with self.connection() as c:
            c.execute(
                "UPDATE runs SET owner=NULL,lease_until=NULL WHERE id=? AND owner=?",
                (run_id, owner),
            )

    def control(self, run_id, action):
        now=time.time()
        with self.connection(immediate=True) as c:
            row=c.execute("SELECT id,state,owner,lease_until,retry_at,error FROM runs WHERE id=?",(run_id,)).fetchone()
            if not row:raise Invalid("Run not found")
            r=dict(row);deadline=r['retry_at'];error=r['error']
            if action=='pause' and r['state'] in {'queued','running','waiting_quota'}:
                state='paused'
            elif action=='cancel' and r['state'] not in TERMINAL:
                state='cancelled'
            elif action in {'resume','retry_failed'}:
                if r['owner'] and (r['lease_until'] or 0)>now:
                    raise Invalid('Worker is still stopping; resume shortly')
                if deadline and deadline>now:
                    raise Invalid('Quota cooldown has not elapsed')
                if action=='resume':
                    if r['state'] not in {'paused','failed','interrupted','waiting_quota'}:raise Invalid('Run is not resumable')
                    c.execute("UPDATE tasks SET state='pending',attempts=0,error=NULL WHERE run_id=? AND state IN ('running','failed')",(run_id,))
                else:
                    if r['state'] not in {'completed_with_issues','failed','interrupted'}:raise Invalid('Retry requires a stopped job with issues')
                    tasks=c.execute("SELECT * FROM tasks WHERE run_id=? AND state IN ('needs_review','failed','running') ORDER BY position",(run_id,)).fetchall()
                    plans=[]
                    for task in tasks:
                        payload=json.loads(task['payload']);latest={}
                        for t in payload:
                            rev=c.execute("SELECT * FROM revisions WHERE run_id=? AND unit_id=? ORDER BY rowid DESC LIMIT 1",(run_id,t['id'])).fetchone()
                            if rev:latest[t['id']]=rev
                        retry=[]
                        for target in payload:
                            rev=latest.get(target['id']);data=json.loads(rev['data']) if rev else None
                            problem=task['state'] in {'failed','running'} or not rev or bool(data.get('unresolved')) or data.get('stage')=='stale'
                            if problem:
                                if rev and rev['locked']:raise Invalid('Unlock the problem revision before retrying it')
                                retry.append(target)
                        # A worker failed outside validation: unfinished payloads remain retryable.
                        if not retry and task['state'] in {'failed','running'}:
                            retry=[t for t in payload if not latest.get(t['id'])]
                        if retry:plans.append((task,retry))
                    if not plans:raise Invalid('No retryable problem targets; inspect the issue first')
                    for task,payload in plans:
                        retried_ids = {target['id'] for target in payload}
                        entries = c.execute(
                            "SELECT id,data FROM context_entries WHERE run_id=? AND task_id=?",
                            (run_id, task['id']),
                        ).fetchall()
                        for entry in entries:
                            data = json.loads(entry['data'])
                            if (data.get('status') in {'provisional', 'conflicted'}
                                    and data.get('evidence', {}).get('unit_id') in retried_ids):
                                data['superseded_status'] = data['status']
                                data['status'] = 'superseded'
                                c.execute("UPDATE context_entries SET data=? WHERE id=?",
                                          (canonical(data), entry['id']))
                        if len(payload)==len(json.loads(task['payload'])):
                            c.execute("UPDATE tasks SET state='pending',attempts=0,error=NULL,request=NULL,cache_epoch=cache_epoch+1 WHERE id=?",(task['id'],))
                        else:
                            epoch=task['cache_epoch']+1
                            c.execute("UPDATE tasks SET state='split',cache_epoch=? WHERE id=?",(epoch,task['id']))
                            c.execute("INSERT INTO tasks(id,run_id,position,payload,cache_epoch) VALUES(?,?,?,?,?)",
                                      (uuid.uuid4().hex,run_id,task['position']+f'.retry{epoch:04d}',canonical(payload),epoch))
                state='queued';deadline=None;error=None
            else:raise Invalid('Invalid action for current run state')
            c.execute("UPDATE runs SET state=?,error=?,retry_at=?,updated=? WHERE id=?",(state,error,deadline,now,run_id))

    def recover(self):
        now = time.time()
        with self.connection(immediate=True) as c:
            # Do not take leases away from another live process.
            c.execute(
                "UPDATE runs SET state='interrupted',owner=NULL,lease_until=NULL,updated=? "
                "WHERE state='running' AND (lease_until IS NULL OR lease_until<?)",
                (now, now),
            )

    def next_task(self, run_id, owner):
        with self.connection(immediate=True) as c:
            r = self._owned(c, run_id, owner)
            if r["state"] != "running":
                return None
            task = c.execute(
                "SELECT * FROM tasks WHERE run_id=? AND state='pending' ORDER BY position LIMIT 1",
                (run_id,),
            ).fetchone()
            if not task:
                return None
            c.execute("UPDATE tasks SET state='running' WHERE id=?", (task["id"],))
        task = dict(task)
        task["payload"] = json.loads(task["payload"])
        task["request"] = json.loads(task["request"]) if task["request"] else None
        return task

    def save_request(self, run_id, owner, task_id, request):
        with self.connection(immediate=True) as c:
            self._owned(c, run_id, owner)
            c.execute(
                "UPDATE tasks SET request=COALESCE(request,?) WHERE id=? AND run_id=?",
                (canonical(request), task_id, run_id),
            )

    def attempt(self, run_id, owner, task, reply=None, error=None, *, count=True):
        attempt_id = uuid.uuid4().hex
        with self.connection(immediate=True) as c:
            self._owned(c, run_id, owner)
            c.execute(
                "INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?)",
                (
                    attempt_id,
                    run_id,
                    task["id"],
                    digest(task.get("request")),
                    canonical(reply) if reply is not None else None,
                    error,
                    time.time(),
                    0,
                ),
            )
            c.execute(
                "UPDATE tasks SET attempts=attempts+?,error=? WHERE id=?",
                (int(count), error, task["id"]),
            )

        return attempt_id

    def cached(self, request):
        with self.connection() as c:
            row = c.execute(
                "SELECT response FROM attempts WHERE request_hash=? AND valid=1 ORDER BY created DESC LIMIT 1",
                (digest(request),),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def validation_error(self, run_id, owner, task_id, attempt_id, error, *, cacheable=False):
        with self.connection(immediate=True) as c:
            self._owned(c, run_id, owner)
            c.execute(
                "UPDATE attempts SET error=?,valid=? WHERE id=? AND run_id=?",
                (error, int(cacheable), attempt_id, run_id),
            )
            c.execute(
                "UPDATE tasks SET error=? WHERE id=? AND run_id=?", (error, task_id, run_id)
            )

    def task_count(self, task_id):
        with self.connection() as c:
            return c.execute(
                "SELECT attempts FROM tasks WHERE id=?", (task_id,)
            ).fetchone()[0]

    def mark_task(self, run_id, owner, task_id, state, error=None):
        with self.connection(immediate=True) as c:
            self._owned(c, run_id, owner)
            c.execute(
                "UPDATE tasks SET state=?,error=? WHERE id=? AND run_id=?",
                (state, error, task_id, run_id),
            )

    def set_run(self, run_id, owner, state, error=None, retry_at=None):
        with self.connection(immediate=True) as c:
            r = self._owned(c, run_id, owner)
            if r["state"] in {"paused", "cancelled"}:
                return
            c.execute(
                "UPDATE runs SET state=?,error=?,retry_at=?,updated=? WHERE id=?",
                (state, error, retry_at, time.time(), run_id),
            )

    def split(self, run_id, owner, task):
        targets = task["payload"]
        if len(targets) < 2 or task["position"].count(".") >= 12:
            return False
        mid = len(targets) // 2
        with self.connection(immediate=True) as c:
            self._owned(c, run_id, owner)
            c.execute(
                "UPDATE tasks SET state='split',error='OUTPUT_OR_INPUT_LIMIT' WHERE id=?",
                (task["id"],),
            )
            for n, group in enumerate([targets[:mid], targets[mid:]]):
                c.execute(
                    "INSERT INTO tasks(id,run_id,position,payload) VALUES(?,?,?,?)",
                    (
                        uuid.uuid4().hex,
                        run_id,
                        task["position"] + f".{n}",
                        canonical(group),
                    ),
                )
        return True

    def complete(self, run_id, owner, task, results, deltas, attempt_id=None):
        """Results and accepted context deltas commit together or neither does."""
        with self.connection(immediate=True) as c:
            run = self._owned(c, run_id, owner)
            if run["state"] == "cancelled":
                return
            for result in results:
                prior = c.execute(
                    "SELECT locked FROM revisions WHERE run_id=? AND unit_id=? ORDER BY rowid DESC LIMIT 1",
                    (run_id, result["unit_id"]),
                ).fetchone()
                if prior and prior[0]:
                    raise Invalid("RESULT_REVISION_LOCKED")
                parent = result.get("parent_revision")
                if parent:
                    locked = c.execute(
                        "SELECT locked FROM revisions WHERE id=?", (parent,)
                    ).fetchone()
                    if not locked or (
                        locked[0] and result["paragraphs"] != result["base_paragraphs"]
                    ):
                        raise Invalid("AUDIT_PARENT_LOCKED_OR_MISSING")
                revision_id = uuid.uuid4().hex
                c.execute(
                    "INSERT INTO revisions VALUES(?,?,?,?,?,?,?)",
                    (
                        revision_id,
                        run_id,
                        task["id"],
                        result["unit_id"],
                        parent,
                        canonical(result),
                        0,
                    ),
                )
            for delta in deltas:
                existing = [
                    json.loads(r[0])
                    for r in c.execute(
                        "SELECT data FROM context_entries WHERE run_id=?", (run_id,)
                    )
                ]
                related = [
                    e
                    for e in existing
                    if e["key"] == delta["key"]
                    and e.get("valid_from", 0) <= delta["valid_from"]
                    and e["status"] in {"provisional", "confirmed", "conflicted"}
                ]
                if any(e['key'] == delta['key'] and e['value'] == delta['value']
                       and e['status'] == 'rejected' for e in existing):
                    continue
                if any(e["value"] == delta["value"] for e in related):
                    continue
                if related and (
                    delta["kind"] in {"entity", "term"}
                    or any(e["status"] == "confirmed" for e in related)
                ):
                    delta = {**delta, "status": "conflicted"}
                c.execute(
                    "INSERT INTO context_entries VALUES(?,?,?,?)",
                    (uuid.uuid4().hex, run_id, task["id"], canonical(delta)),
                )
            if attempt_id:
                c.execute(
                    "UPDATE attempts SET valid=1 WHERE id=? AND run_id=?",
                    (attempt_id, run_id),
                )
            state = (
                "needs_review" if any(r.get("unresolved") for r in results) else "done"
            )
            c.execute(
                "UPDATE tasks SET state=?,error=NULL WHERE id=?", (state, task["id"])
            )

    def revisions(self, run_id, *, history=False):
        with self.connection() as c:
            query = "SELECT * FROM revisions WHERE run_id=?"
            if not history:
                query += " AND rowid IN (SELECT max(rowid) FROM revisions WHERE run_id=? GROUP BY unit_id)"
            rows = c.execute(
                query, (run_id,) if history else (run_id, run_id)
            ).fetchall()
        return [
            {**json.loads(r["data"]), "id": r["id"], "locked": bool(r["locked"])}
            for r in rows
        ]

    def revision(self, revision_id):
        with self.connection() as c:
            r = c.execute(
                "SELECT * FROM revisions WHERE id=?", (revision_id,)
            ).fetchone()
        if not r:
            raise Invalid("Revision not found")
        return {**json.loads(r["data"]), "id": r["id"], "locked": bool(r["locked"])}

    def lock(self, revision_id, locked=True):
        self.revision(revision_id)
        with self.connection() as c:
            c.execute(
                "UPDATE revisions SET locked=? WHERE id=?", (int(locked), revision_id)
            )

    def entries(self, run_id):
        with self.connection() as c:
            row=c.execute("SELECT parent_id FROM runs WHERE id=?",(run_id,)).fetchone()
        if not row:raise Invalid('Run not found')
        ids = [run_id] + ([row[0]] if row[0] else [])
        with self.connection() as c:
            rows = c.execute(
                "SELECT id,run_id,data FROM context_entries WHERE run_id IN ("
                + ",".join("?" for _ in ids)
                + ")",
                ids,
            ).fetchall()
        return [
            {**json.loads(r["data"]), "id": r["id"], "origin_run": r["run_id"]}
            for r in rows
        ]

    def confirm_entry(self, run_id, entry_id, status):
        if status not in {"confirmed", "rejected"}:
            raise Invalid("Entry status must be confirmed or rejected")
        with self.connection(immediate=True) as c:
            r = c.execute(
                "SELECT data FROM context_entries WHERE id=? AND run_id=?",
                (entry_id, run_id),
            ).fetchone()
            if not r:
                raise Invalid("Context entry not found in this run")
            data = json.loads(r[0])
            if data['status'] == 'superseded':
                raise Invalid('Context entry was superseded by a retry')
            data["status"] = status
            c.execute(
                "UPDATE context_entries SET data=? WHERE id=?",
                (canonical(data), entry_id),
            )

    def cooldown(self, profile, until, error):
        with self.connection(immediate=True) as c:
            c.execute(
                "INSERT INTO provider_cooldowns VALUES(?,?,?) ON CONFLICT(scope) "
                "DO UPDATE SET until=max(until,excluded.until),error=excluded.error",
                (profile.scope, until, error),
            )

    def reserve(self, profile: Profile, tokens: int):
        now = time.time()
        zone = ZoneInfo(profile.quota_timezone)
        local = datetime.fromtimestamp(now, zone)
        day_start = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        day_end = (
            local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        ).timestamp()
        with self.connection(immediate=True) as c:
            cool = c.execute(
                "SELECT until FROM provider_cooldowns WHERE scope=?", (profile.scope,)
            ).fetchone()
            if cool and cool[0] > now:
                return None, cool[0]
            rows = c.execute(
                "SELECT at,tokens FROM rate_events WHERE scope=? AND at>=?",
                (profile.scope, min(day_start, now - 60)),
            ).fetchall()
            minute = [r for r in rows if r[0] > now - 60]
            day = [r for r in rows if r[0] >= day_start]
            for cap, events, amount, reset in [
                (
                    profile.rpm,
                    minute,
                    len(minute) + 1,
                    min((r[0] for r in minute), default=now) + 61,
                ),
                (
                    profile.tpm,
                    minute,
                    sum(r[1] for r in minute) + tokens,
                    min((r[0] for r in minute), default=now) + 61,
                ),
                (profile.rpd, day, len(day) + 1, day_end),
                (profile.tpd, day, sum(r[1] for r in day) + tokens, day_end),
            ]:
                if cap and amount > cap:
                    return None, reset
            eid = uuid.uuid4().hex
            c.execute(
                "INSERT INTO rate_events VALUES(?,?,?,?)",
                (eid, profile.scope, now, tokens),
            )
        return eid, None

    def settle_usage(self, event_id, total_tokens):
        if type(total_tokens) is int and total_tokens > 0:
            with self.connection() as c:
                c.execute(
                    "UPDATE rate_events SET tokens=? WHERE id=?",
                    (total_tokens, event_id),
                )

    def review_page(self, run_id, offset=0, limit=30):
        with self.connection() as c:
            row = c.execute(
                "SELECT json_array_length(targets) FROM runs WHERE id=?", (run_id,)
            ).fetchone()
            if not row:
                raise Invalid("Run not found")
            targets = c.execute(
                "SELECT j.value FROM runs r,json_each(r.targets) j "
                "WHERE r.id=? AND CAST(j.key AS INTEGER)>=? "
                "ORDER BY CAST(j.key AS INTEGER) LIMIT ?", (run_id, offset, limit)
            ).fetchall()
            items = []
            for t in targets:
                target = json.loads(t[0])
                rev = c.execute(
                    "SELECT * FROM revisions WHERE run_id=? AND unit_id=? ORDER BY rowid DESC LIMIT 1",
                    (run_id, target['id']),
                ).fetchone()
                result = (
                    {**json.loads(rev['data']), 'id': rev['id'], 'locked': bool(rev['locked'])}
                    if rev else None
                )
                task = c.execute(
                    "SELECT t.id,t.state,t.error,t.attempts FROM tasks t,json_each(t.payload) u "
                    "WHERE t.run_id=? AND json_extract(u.value,'$.id')=? AND t.state!='split' "
                    "ORDER BY t.rowid DESC LIMIT 1", (run_id, target['id'])
                ).fetchone()
                items.append({'target': target, 'result': result, 'task': dict(task) if task else None})
        return {'total': row[0], 'items': items}

    def task_records(self, run_id):
        with self.connection() as c:
            rows = c.execute(
                "SELECT id,position,state,attempts,error,request,cache_epoch FROM tasks WHERE run_id=? ORDER BY position",
                (run_id,),
            ).fetchall()
        return [dict(r) for r in rows]
