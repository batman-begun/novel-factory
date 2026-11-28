"""HTTP adapters; credentials stay in process environment and never in run records."""

from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .core import Invalid, canonical


class ProviderError(Exception):
    def __init__(
        self,
        code: str,
        *,
        retryable=False,
        retry_after: float | None = None,
        quota=False,
    ):
        # Only stable error codes; never include request headers, API keys or raw error bodies.
        super().__init__(code)
        self.code, self.retryable, self.retry_after, self.quota = (
            code,
            retryable,
            retry_after,
            quota,
        )


@dataclass(frozen=True)
class Profile:
    kind: str
    model: str
    key_env: str = ""
    base_url: str = ""
    free_only: bool = True
    free_project_confirmed: bool = False
    quota_scope: str = "default"
    rpm: int = 5
    tpm: int = 0
    rpd: int = 0
    tpd: int = 0
    quota_timezone: str = "UTC"

    def __post_init__(self):
        if self.kind not in {"gemini", "openrouter", "local"}:
            raise Invalid("Provider must be gemini, openrouter or local")
        if not self.key_env:
            object.__setattr__(self, "key_env", "OPENROUTER_API_KEY" if self.kind == "openrouter" else "GEMINI_API_KEY")
        if (
            not isinstance(self.model, str)
            or not self.model.strip()
            or len(self.model) > 150
        ):
            raise Invalid("A model ID is required; no implicit model selection")
        if not re.fullmatch(r"[A-Za-z0-9_./:@+-]+", self.model):
            raise Invalid("Invalid model ID")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", self.key_env):
            raise Invalid("Invalid environment variable name")
        if (
            not isinstance(self.quota_scope, str)
            or not self.quota_scope
            or len(self.quota_scope) > 100
        ):
            raise Invalid("Invalid quota scope")
        for name in ["rpm", "tpm", "rpd", "tpd"]:
            if (
                type(getattr(self, name)) is not int
                or not 0 <= getattr(self, name) <= 100000000
            ):
                raise Invalid(f"Invalid {name}")
        for name in ["free_only", "free_project_confirmed"]:
            if type(getattr(self, name)) is not bool:
                raise Invalid(f"Invalid {name}")
        try:
            ZoneInfo(self.quota_timezone)
        except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
            raise Invalid("Invalid quota timezone") from exc
        if self.kind == "local":
            url = urllib.parse.urlparse(self.base_url or "http://127.0.0.1:11434/v1")
            if (
                url.scheme != "http"
                or url.hostname not in {"127.0.0.1", "localhost", "::1"}
                or url.username
                or url.password
                or url.query
                or url.fragment
            ):
                raise Invalid("Local adapter only accepts loopback HTTP endpoints")
        elif self.base_url:
            raise Invalid(
                "Cloud endpoint is fixed; base_url is only supported for local"
            )
        if (
            self.free_only
            and self.kind == "openrouter"
            and not self.model.endswith(":free")
        ):
            raise Invalid("free_only requires an explicit OpenRouter :free model")
        if self.free_only and self.kind == "gemini" and not self.free_project_confirmed:
            raise Invalid(
                "Confirm an unbilled/free Gemini project first; API cannot verify billing here"
            )

    def as_dict(self):
        return asdict(self)

    @property
    def scope(self):
        # Deliberately not per key: several keys can share one project/org quota.
        return f"{self.kind}:{self.quota_scope}"


@dataclass
class Reply:
    content: dict | None
    finish_reason: str
    usage: dict = field(default_factory=dict)
    model: str = ""
    raw: dict = field(default_factory=dict)


class Provider(Protocol):
    def preflight(self) -> None: ...
    def generate(self, request: dict) -> Reply: ...


def _retry_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
        return max(0, seconds) if math.isfinite(seconds) else None
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward auth credentials to a redirect target.
        return None


class HTTPProvider:
    def __init__(self, profile: Profile, *, opener=None):
        self.profile = profile
        self.opener = opener or urllib.request.build_opener(NoRedirect())

    def _call(self, url, body=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.profile.kind != "local":
            key = os.environ.get(self.profile.key_env)
            if not key:
                raise ProviderError("MISSING_API_KEY")
            headers[
                "x-goog-api-key" if self.profile.kind == "gemini" else "Authorization"
            ] = (key if self.profile.kind == "gemini" else "Bearer " + key)
        data = canonical(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with self.opener.open(req, timeout=45) as response:
                raw = response.read(8_000_001)
                if len(raw) > 8_000_000:
                    raise ProviderError("RESPONSE_TOO_LARGE")
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ProviderError("INVALID_PROVIDER_JSON", retryable=True)
                return value
        except urllib.error.HTTPError as exc:
            status = exc.code
            retry = _retry_seconds(exc.headers.get("Retry-After"))
            exc.close()
            code = {
                401: "AUTH_FAILED",
                403: "ACCESS_DENIED",
                404: "MODEL_NOT_FOUND",
                402: "CREDIT_REQUIRED",
            }.get(status, f"HTTP_{status}")
            raise ProviderError(
                code,
                retryable=status in {408, 429, 500, 502, 503, 504},
                quota=status == 429,
                retry_after=retry,
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ProviderError("NETWORK_ERROR", retryable=True) from None
        except (ValueError, UnicodeError):
            raise ProviderError("INVALID_PROVIDER_JSON", retryable=True) from None

    @property
    def base(self):
        if self.profile.kind == "gemini":
            return "https://generativelanguage.googleapis.com/v1beta"
        if self.profile.kind == "openrouter":
            return "https://openrouter.ai/api/v1"
        return (self.profile.base_url or "http://127.0.0.1:11434/v1").rstrip("/")

    def preflight(self):
        try:
            self._preflight()
        except (AttributeError, KeyError, TypeError, IndexError, ValueError):
            raise ProviderError("INVALID_PROVIDER_METADATA", retryable=True) from None

    def _preflight(self):
        if self.profile.kind == "gemini":
            model = urllib.parse.quote(
                self.profile.model.removeprefix("models/"), safe=""
            )
            metadata = self._call(f"{self.base}/models/{model}")
            methods = metadata.get("supportedGenerationMethods", [])
            if methods and "generateContent" not in methods:
                raise ProviderError("MODEL_CANNOT_GENERATE_CONTENT")
        else:
            models = self._call(f"{self.base}/models")
            if self.profile.model not in {m.get("id") for m in models.get("data", [])}:
                raise ProviderError("MODEL_NOT_FOUND")

    def generate(self, request: dict) -> Reply:
        try:
            return self._generate(request)
        except (AttributeError, KeyError, TypeError, IndexError, ValueError):
            raise ProviderError("INVALID_PROVIDER_RESPONSE", retryable=True) from None

    def _generate(self, request: dict) -> Reply:
        if self.profile.kind == "gemini":
            model = urllib.parse.quote(
                self.profile.model.removeprefix("models/"), safe=""
            )
            body = {
                "systemInstruction": {"parts": [{"text": request["instruction"]}]},
                "contents": [
                    {"role": "user", "parts": [{"text": canonical(request["input"])}]}
                ],
                "generationConfig": {
                    "temperature": 0.1,
                    "maxOutputTokens": request["output_budget"],
                    "responseMimeType": "application/json",
                    "responseJsonSchema": request["schema"],
                },
            }
            raw = self._call(f"{self.base}/models/{model}:generateContent", body)
            candidates = raw.get("candidates") or []
            candidate = candidates[0] if candidates else {}
            text = "".join(
                p.get("text", "")
                for p in candidate.get("content", {}).get("parts", [])
                if not p.get("thought")
            )
            finish = (
                candidate.get("finishReason")
                or raw.get("promptFeedback", {}).get("blockReason")
                or "NO_CANDIDATE"
            )
            usage = raw.get("usageMetadata", {})
            usage = {
                "input_tokens": usage.get("promptTokenCount", 0),
                "output_tokens": usage.get("candidatesTokenCount", 0),
                "thinking_tokens": usage.get("thoughtsTokenCount", 0),
                "total_tokens": usage.get("totalTokenCount", 0),
            }
            actual_model = raw.get("modelVersion", self.profile.model)
        else:
            body = {
                "model": self.profile.model,
                "messages": [
                    {"role": "system", "content": request["instruction"]},
                    {"role": "user", "content": canonical(request["input"])},
                ],
                "temperature": 0.1,
                "max_tokens": request["output_budget"],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "translation_result",
                        "strict": True,
                        "schema": request["schema"],
                    },
                },
            }
            if self.profile.kind == "openrouter" and self.profile.free_only:
                body["provider"] = {
                    "max_price": {"prompt": 0, "completion": 0},
                    "require_parameters": True,
                }
            raw = self._call(f"{self.base}/chat/completions", body)
            choices = raw.get("choices") or []
            candidate = choices[0] if choices else {}
            message = candidate.get("message", {})
            text = message.get("content") or ""
            finish = (
                "REFUSAL"
                if message.get("refusal")
                else candidate.get("finish_reason", "NO_CANDIDATE")
            )
            u = raw.get("usage", {})
            usage = {
                "input_tokens": u.get("prompt_tokens", 0),
                "output_tokens": u.get("completion_tokens", 0),
                "total_tokens": u.get("total_tokens", 0),
            }
            actual_model = raw.get("model", self.profile.model)
        try:
            parsed = json.loads(text) if isinstance(text, str) else None
            if not isinstance(parsed, dict):
                parsed = None
        except ValueError:
            parsed = None
        usage = {key: value if type(value) is int and value >= 0 else 0 for key, value in usage.items()}
        return Reply(parsed, finish, usage, actual_model, raw)
