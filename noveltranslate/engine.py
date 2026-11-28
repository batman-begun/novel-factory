"""Sequential per-story workers with strict, bounded, checkpointed LLM calls."""

from __future__ import annotations

import json
import difflib
import re
import threading
import time
import uuid
from dataclasses import asdict

from . import prompts
from .core import (
    Glossary,
    GlossaryError,
    Invalid,
    Settings,
    canonical,
    digest,
    estimated_tokens,
    select_context,
    validate_deltas,
)
from .providers import HTTPProvider, Profile, ProviderError, Reply
from .store import LeaseLost, Store


class OutputLimit(Invalid):
    pass


def signals(source: list[str], output: list[str]) -> list[str]:
    flags = []
    text = "\n".join(output)
    original = "\n".join(source)
    han = sum("\u4e00" <= c <= "\u9fff" for c in text)
    if han and han / max(1, len(text)) > 0.03:
        flags.append("CJK_LEFT")
    if len(original) > 100 and not 0.35 <= len(text) / max(1, len(original)) <= 6:
        flags.append("LENGTH_ANOMALY")
    if len(output) > 1 and any(
        a == b and len(a) > 25 for a, b in zip(output, output[1:])
    ):
        flags.append("REPEATED_PARAGRAPH")
    return flags


def request_for(store: Store, run: dict, targets: list[dict]) -> dict:
    settings = Settings(**run["settings"])
    all_targets = run["targets"]
    first = min(t["ordinal"] for t in targets)
    last = max(t["ordinal"] for t in targets)
    before = [
        t
        for t in all_targets
        if t["ordinal"] < first and t["chapter"] == targets[0]["chapter"]
    ]
    after = [
        t
        for t in all_targets
        if t["ordinal"] > last and t["chapter"] == targets[-1]["chapter"]
    ]
    left = (
        "\n".join(before[-1]["paragraphs"])[-settings.neighbor_chars :]
        if before and settings.neighbor_chars
        else ""
    )
    right = (
        "\n".join(after[0]["paragraphs"])[: settings.neighbor_chars]
        if after and settings.neighbor_chars
        else ""
    )
    entries = select_context(
        store.entries(run["id"]), targets, left + right, settings.context_budget
    )
    # Budget names/relations and context-only together; retain required evidence inside entries.
    while left or right:
        if (
            estimated_tokens(
                canonical({"entries": entries, "before": left, "after": right})
            )
            <= settings.context_budget
        ):
            break
        if len(left) >= len(right):
            left = left[len(left) // 2 + 1 :]
        else:
            right = right[: len(right) // 2]
    target_data = []
    for target in targets:
        item = {
            "unit_id": target["id"],
            "kind": target["kind"],
            "source_paragraphs": target["paragraphs"],
        }
        if run["stage"] == "audit":
            item.update(
                paragraphs_vi=target["raw_vi"],
                base_hash=target["base_hash"],
                locked=target.get("locked", False),
            )
        target_data.append(item)
    request = {
        "prompt_version": prompts.VERSION,
        "stage": run["stage"],
        "provider": {k: run["profile"][k] for k in ["kind", "model", "base_url"]},
        "instruction": (
            prompts.TRANSLATE if run["stage"] == "translate" else prompts.AUDIT
        ),
        "input": {
            "book_snapshot": run["book_id"],
            "target": target_data,
            "context_only": {
                "entries": entries,
                "source_before": left,
                "source_after": right,
            },
            "max_context_delta": settings.max_delta,
        },
        "schema": (
            prompts.TRANSLATE_SCHEMA
            if run["stage"] == "translate"
            else prompts.AUDIT_SCHEMA
        ),
        "output_budget": settings.output_budget,
    }
    # Include schema and wrapper allowance, not just source character count.
    if estimated_tokens(canonical(request)) + 256 > settings.input_budget:
        raise OutputLimit("INPUT_BUDGET_EXCEEDED")
    return request


def _accepted(reply: Reply):
    if not isinstance(reply.finish_reason, str):
        raise Invalid("INVALID_FINISH_REASON")
    if reply.finish_reason in {"MAX_TOKENS", "length", "max_tokens"}:
        raise OutputLimit("OUTPUT_TRUNCATED")
    if reply.finish_reason not in {"STOP", "stop"}:
        raise Invalid("PROVIDER_REFUSAL_OR_NONSTOP_FINISH")
    if not isinstance(reply.content, dict):
        raise Invalid("INVALID_RESPONSE_JSON")


def translate_results(
    reply: Reply, targets: list[dict], glossary: Glossary, settings: Settings
):
    _accepted(reply)
    data = reply.content
    if set(data) != {"translations", "context_delta"} or not isinstance(
        data["translations"], list
    ):
        raise Invalid("INVALID_TRANSLATION_SCHEMA")
    results = data["translations"]
    ids = [x.get("unit_id") if isinstance(x, dict) else None for x in results]
    if ids != [t["id"] for t in targets]:
        raise Invalid("TARGET_IDS_MISSING_DUPLICATED_OR_REORDERED")
    # Validate all alignment before any deterministic replacement can fail.
    for target, item in zip(targets, results):
        paras = item.get("paragraphs_vi")
        if (
            set(item) != {"unit_id", "paragraphs_vi"}
            or not isinstance(paras, list)
            or len(paras) != len(target["paragraphs"])
        ):
            raise Invalid("PARAGRAPH_ALIGNMENT_MISMATCH")
        if any(
            not isinstance(x, str) or not x.strip() or len(x) > 100000 for x in paras
        ):
            raise Invalid("EMPTY_OR_INVALID_TRANSLATION")
    output = []
    for target, item in zip(targets, results):
        paras = item["paragraphs_vi"]
        cleaned = []
        changes = []
        for i, paragraph in enumerate(paras):
            value, diff = glossary.apply(paragraph)
            if not value.strip():
                raise GlossaryError("GLOSSARY_REMOVED_WHOLE_PARAGRAPH")
            cleaned.append(value)
            changes.extend({**d, "paragraph_index": i} for d in diff)
        flags = signals(target["paragraphs"], cleaned)
        output.append(
            dict(
                unit_id=target["id"],
                base_id=target["base_id"],
                ordinal=target["ordinal"],
                source_hash=target["source_hash"],
                raw_paragraphs=paras,
                paragraphs=cleaned,
                glossary_version=glossary.version,
                glossary_changes=changes,
                flags=flags,
                unresolved=["POST_TRANSLATE_SIGNALS: " + ",".join(flags)] if flags else [],
                model=reply.model,
                stage="raw_validated",
            )
        )
    deltas, rejected = validate_deltas(
        data["context_delta"], targets, settings.max_delta
    )
    if rejected:
        for result in output:
            result["flags"].append("CONTEXT_DELTA_REJECTED")
    return output, deltas


def audit_results(
    reply: Reply, targets: list[dict], glossary: Glossary, settings: Settings
):
    _accepted(reply)
    data = reply.content
    if set(data) != {
        "checked_unit_ids",
        "corrections",
        "issues_unresolved",
        "context_delta",
    }:
        raise Invalid("INVALID_AUDIT_SCHEMA")
    ids = data["checked_unit_ids"]
    if (
        not isinstance(ids, list)
        or any(not isinstance(i, str) for i in ids)
        or len(ids) != len(set(ids))
        or set(ids) != {t["id"] for t in targets}
    ):
        raise Invalid("AUDIT_COVERAGE_MISMATCH")
    if not isinstance(data["corrections"], list) or not isinstance(
        data["issues_unresolved"], list
    ):
        raise Invalid("INVALID_AUDIT_LISTS")
    by_id = {t["id"]: t for t in targets}
    patches = {}
    issues = {i: [] for i in by_id}
    for issue in data["issues_unresolved"]:
        if (
            not isinstance(issue, dict)
            or not isinstance(issue.get("unit_id"), str)
            or issue.get("unit_id") not in by_id
            or not isinstance(issue.get("reason"), str)
            or not issue["reason"].strip()
        ):
            raise Invalid("UNANCHORED_AUDIT_ISSUE")
        issues[issue["unit_id"]].append(issue["reason"][:1000])
    for patch in data["corrections"]:
        if not isinstance(patch, dict) or not isinstance(patch.get("unit_id"), str) or patch["unit_id"] not in by_id:
            raise Invalid("UNANCHORED_CORRECTION")
        target = by_id[patch["unit_id"]]
        index = patch.get("paragraph_index")
        if type(index) is not int or not 0 <= index < len(target["raw_vi"]):
            raise Invalid("INVALID_PARAGRAPH_INDEX")
        key = (target["id"], index)
        if key in patches:
            raise Invalid("OVERLAPPING_CORRECTIONS")
        if (
            patch.get("base_hash") != target["base_hash"]
            or patch.get("before") != target["raw_vi"][index]
        ):
            raise Invalid("STALE_OR_AMBIGUOUS_CORRECTION")
        if target.get("locked"):
            raise Invalid("LOCKED_TRANSLATION")
        evidence = patch.get("evidence")
        if (
            not isinstance(evidence, dict)
            or evidence.get("unit_id") != target["id"]
            or not isinstance(evidence.get("quote"), str)
            or not evidence["quote"]
            or evidence["quote"] not in "\n".join(target["paragraphs"])
        ):
            raise Invalid("CORRECTION_EVIDENCE_NOT_IN_SOURCE")
        after = patch.get("after")
        if not isinstance(after, str) or not after.strip() or len(after) > 100000:
            raise Invalid("INVALID_CORRECTION_TEXT")
        if not isinstance(patch.get("reason"), str) or not isinstance(
            patch.get("category"), str
        ):
            raise Invalid("INVALID_CORRECTION_REASON")
        normalized, _ = glossary.apply(after)
        if normalized != after:
            raise Invalid("CORRECTION_CONFLICTS_WITH_GLOSSARY")
        patches[key] = patch
    output = []
    for target in targets:
        paras = list(target["raw_vi"])
        corrections = []
        for i in range(len(paras)):
            patch = patches.get((target["id"], i))
            if patch:
                paras[i] = patch["after"]
                corrections.append(patch)
        flags = signals(target["paragraphs"], paras)
        unresolved = issues[target["id"]] + (
            ["POST_AUDIT_SIGNALS: " + ",".join(flags)] if flags else []
        )
        # Large changes are reviewable, not silently certified by code.
        for correction in corrections:
            matching = sum(
                m.size
                for m in difflib.SequenceMatcher(
                    None, correction["before"], correction["after"]
                ).get_matching_blocks()
            )
            changed = 1 - 2 * matching / max(
                1, len(correction["before"]) + len(correction["after"])
            )
            if len(correction["before"]) > 100 and changed > 0.5:
                unresolved.append("LARGE_CORRECTION_REQUIRES_REVIEW")
        output.append(
            dict(
                unit_id=target["id"],
                base_id=target["base_id"],
                ordinal=target["ordinal"],
                source_hash=target["source_hash"],
                base_paragraphs=target["raw_vi"],
                paragraphs=paras,
                parent_revision=target["base_revision"],
                corrections=corrections,
                flags=flags,
                unresolved=unresolved,
                model=reply.model,
                stage=(
                    "needs_review"
                    if unresolved
                    else "audit_corrected" if corrections else "audit_checked"
                ),
            )
        )
    deltas, rejected = validate_deltas(
        data["context_delta"], targets, settings.max_delta
    )
    if rejected:
        for result in output:
            result["flags"].append("CONTEXT_DELTA_REJECTED")
    return output, deltas


class Engine:
    def __init__(self, store: Store, provider_factory=HTTPProvider):
        self.store = store
        self.provider_factory = provider_factory

    def preview(self, run_id):
        run = self.store.run(run_id)
        tasks = self.store.task_records(run_id)
        if not tasks:
            raise Invalid("No tasks")
        task = next((t for t in tasks if t["state"] in {"pending", "running"}), None)
        task = task or next((t for t in tasks if t["state"] != "split"), tasks[0])
        with self.store.connection() as c:
            row = c.execute(
                "SELECT payload FROM tasks WHERE id=?", (task["id"],)
            ).fetchone()
        frozen = json.loads(task["request"]) if task["request"] else None
        requests, problems = [], []

        def inspect(targets):
            try:
                requests.append(request_for(self.store, run, targets))
            except OutputLimit as exc:
                if len(targets) > 1:
                    middle = len(targets) // 2
                    inspect(targets[:middle])
                    inspect(targets[middle:])
                else:
                    problems.append({"unit_id": targets[0]["id"], "error": str(exc)})
        if frozen:
            requests.append(frozen)
        else:
            inspect(json.loads(row[0]))
        request = requests[0] if requests else None
        return {
            "request": request,
            "preview_requests": requests,
            "problems": problems,
            "request_is_frozen": bool(frozen),
            "preview_scope": "next_task_only",
            "task_position": task["position"],
            "will_split": len(requests) + len(problems) > 1,
            "estimated_input_tokens": estimated_tokens(canonical(request)) if request else 0,
            "token_estimate_note": "UTF-8 byte heuristic, not provider usage",
            "tasks": len(tasks),
        }

    def run(self, run_id):
        owner = uuid.uuid4().hex
        if not self.store.acquire(run_id, owner):
            return False
        current = None
        try:
            run = self.store.run(run_id)
            settings = Settings(**run["settings"])
            profile = Profile(**run["profile"])
            glossary = Glossary(run["glossary"])
            provider = self.provider_factory(profile)
            preflighted = False
            while True:
                self.store.touch(run_id, owner)
                current = self.store.next_task(run_id, owner)
                if current is None:
                    break
                if not current["request"]:
                    try:
                        current["request"] = request_for(
                            self.store, run, current["payload"]
                        )
                        current["request"]["cache_epoch"] = current["cache_epoch"]
                        self.store.save_request(
                            run_id, owner, current["id"], current["request"]
                        )
                    except OutputLimit:
                        if not self.store.split(run_id, owner, current):
                            self.store.mark_task(
                                run_id,
                                owner,
                                current["id"],
                                "needs_review",
                                "INPUT_BUDGET_EXCEEDED",
                            )
                        continue
                while self.store.task_count(current["id"]) < settings.max_attempts:
                    if self.store.run_state(run_id) != "running":
                        self.store.mark_task(run_id, owner, current["id"], "pending")
                        return True
                    effective = current["request"]
                    if current.get("error"):
                        feedback = {**effective, "input": {**effective["input"], "retry_feedback": {"error": current["error"][:300]}}}
                        if estimated_tokens(canonical(feedback)) + 256 <= settings.input_budget:
                            effective = feedback
                    attempt_task = {**current, "request": effective}
                    cached = self.store.cached(effective) if not current.get("error") else None
                    if cached:
                        reply = Reply(**cached["reply"])
                    else:
                        if not preflighted:
                            provider.preflight()
                            preflighted = True
                        reserved = (
                            estimated_tokens(canonical(effective))
                            + settings.output_budget
                        )
                        if any(
                            cap and reserved > cap for cap in [profile.tpm, profile.tpd]
                        ):
                            if not self.store.split(run_id, owner, current):
                                self.store.mark_task(
                                    run_id,
                                    owner,
                                    current["id"],
                                    "needs_review",
                                    "REQUEST_EXCEEDS_CONFIGURED_TOKEN_CAP",
                                )
                            break
                        event, retry_at = self.store.reserve(profile, reserved)
                        if not event:
                            self.store.mark_task(
                                run_id, owner, current["id"], "pending"
                            )
                            self.store.set_run(
                                run_id,
                                owner,
                                "waiting_quota",
                                "CONFIGURED_QUOTA_LIMIT",
                                retry_at,
                            )
                            return True
                        try:
                            reply = provider.generate(effective)
                            self.store.settle_usage(
                                event, reply.usage.get("total_tokens")
                            )
                        except ProviderError as exc:
                            self.store.attempt(
                                run_id,
                                owner,
                                attempt_task,
                                error=exc.code,
                                count=not exc.quota,
                            )
                            if exc.quota:
                                until = time.time() + (exc.retry_after or 60)
                                self.store.cooldown(profile, until, exc.code)
                                self.store.mark_task(
                                    run_id, owner, current["id"], "pending"
                                )
                                self.store.set_run(
                                    run_id,
                                    owner,
                                    "waiting_quota",
                                    exc.code,
                                    until,
                                )
                                return True
                            if (
                                not exc.retryable
                                or self.store.task_count(current["id"])
                                >= settings.max_attempts
                            ):
                                self.store.mark_task(
                                    run_id, owner, current["id"], "failed", exc.code
                                )
                                self.store.set_run(run_id, owner, "failed", exc.code)
                                return True
                            if exc.retry_after and exc.retry_after > 30:
                                self.store.cooldown(profile, time.time()+exc.retry_after, exc.code)
                                self.store.mark_task(
                                    run_id, owner, current["id"], "pending"
                                )
                                self.store.set_run(
                                    run_id,
                                    owner,
                                    "waiting_quota",
                                    exc.code,
                                    time.time() + exc.retry_after,
                                )
                                return True
                            deadline = time.time() + min(
                                exc.retry_after
                                or 2 ** self.store.task_count(current["id"]),
                                30,
                            )
                            while time.time() < deadline:
                                if self.store.run_state(run_id) != "running":
                                    self.store.mark_task(
                                        run_id, owner, current["id"], "pending"
                                    )
                                    return True
                                time.sleep(min(0.2, max(0, deadline - time.time())))
                            continue
                    attempt_id = self.store.attempt(
                        run_id,
                        owner,
                        attempt_task,
                        reply={"reply": asdict(reply), "cache_hit": bool(cached)},
                    )
                    try:
                        results, deltas = (
                            translate_results
                            if run["stage"] == "translate"
                            else audit_results
                        )(reply, current["payload"], glossary, settings)
                        self.store.complete(
                            run_id, owner, current, results, deltas, attempt_id
                        )
                        break
                    except OutputLimit as exc:
                        if not self.store.split(run_id, owner, current):
                            self.store.mark_task(
                                run_id, owner, current["id"], "needs_review", str(exc)
                            )
                        break
                    except GlossaryError:
                        code = "GLOSSARY_CONFIGURATION_ERROR"
                        self.store.validation_error(run_id, owner, current["id"], attempt_id, code,
                                                    cacheable=run["stage"]=="translate")
                        self.store.mark_task(run_id, owner, current["id"], "failed", code)
                        self.store.set_run(run_id, owner, "failed", code)
                        return True
                    except Invalid as exc:
                        current["error"] = str(exc)
                        self.store.validation_error(run_id, owner, current["id"], attempt_id, str(exc))
                        if (
                            self.store.task_count(current["id"])
                            >= settings.max_attempts
                        ):
                            self.store.mark_task(
                                run_id, owner, current["id"], "needs_review", str(exc)
                            )
                            break
                else:
                    self.store.mark_task(
                        run_id, owner, current["id"], "needs_review", "ATTEMPT_LIMIT"
                    )
            if self.store.run_state(run_id) == "running":
                tasks = self.store.task_records(run_id)
                issues = any(
                    t["state"] in {"failed", "needs_review", "pending", "running"}
                    for t in tasks
                )
                self.store.set_run(
                    run_id, owner, "completed_with_issues" if issues else "completed"
                )
            return True
        except ProviderError as exc:
            if exc.quota:
                self.store.cooldown(profile, time.time()+(exc.retry_after or 60), exc.code)
            self.store.set_run(
                run_id,
                owner,
                "waiting_quota" if exc.quota else "failed",
                exc.code,
                time.time() + (exc.retry_after or 60) if exc.quota else None,
            )
            return True
        except LeaseLost:
            return False
        except Exception:
            # Persist a safe stable code, not exception repr which may contain auth material.
            try:
                if current:
                    self.store.mark_task(
                        run_id, owner, current["id"], "failed", "WORKER_ERROR"
                    )
                self.store.set_run(run_id, owner, "failed", "WORKER_ERROR")
            except LeaseLost:
                pass
            raise
        finally:
            self.store.release(run_id, owner)


class Manager:
    """Local thread ownership; SQLite leases remain authoritative across processes."""

    def __init__(self, store: Store, provider_factory=HTTPProvider):
        self.store = store
        self.engine = Engine(store, provider_factory)
        self.lock = threading.Lock()
        self.threads = {}

    def start(self, run_id):
        return self.control(run_id, "start")

    def control(self, run_id, action):
        """Check thread ownership before changing a stopped job back to queued."""
        with self.lock:
            launches = action in {"start", "resume", "retry_failed"}
            previous = self.threads.get(run_id)
            if launches and previous and previous.is_alive():
                raise Invalid("Worker is still stopping; resume shortly")
            if action == "start":
                if self.store.run_state(run_id) != "queued":
                    raise Invalid("Start requires a queued job")
            else:
                self.store.control(run_id, action)
            if launches:
                thread = threading.Thread(target=self._run, args=(run_id,), daemon=True)
                self.threads[run_id] = thread
                thread.start()
        return True

    def _run(self, run_id):
        try:
            self.engine.run(run_id)
        except Exception:
            # Engine has checkpointed a sanitized failure. Do not print response/key contents.
            pass
