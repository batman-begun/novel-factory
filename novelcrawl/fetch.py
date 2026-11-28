"""L1 — fetch: UA profile, encoding detect, retry/backoff, circuit breaker, cache.

Edge case xử lý ở đây:
  - desktop UA bị từ chối → leo sang mobile
  - charset GBK/GB18030/Big5, thiếu header
  - Cloudflare challenge trả 200 OK (phải nhận ra, không được coi là html thật)
  - 429/503 + Retry-After
  - domain chết → breaker mở, caller failover mirror
  - SSL lỗi ở site rác
"""
from __future__ import annotations
import gzip
import hashlib
import json
import os
import random
import re
import time
import threading
import tempfile
import zlib

from charset_normalizer import from_bytes
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse

PROFILES = {
    "desktop": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
    "mobile": ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"),
    "wechat": ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
               "(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.42"),
}

CHALLENGE_MARKERS = [
    "_cf_chl_opt", "/cdn-cgi/challenge-platform/", "cf-challenge",
    "Just a moment", "Enable JavaScript and cookies to continue",
    "请开启 JavaScript", "安全验证", "访问验证", "正在验证您是否是真人",
]


@dataclass
class Page:
    url: str
    final_url: str
    status: int
    html: str
    encoding: str
    from_cache: bool
    bytes: int
    challenge: bool = False


@dataclass
class Breaker:
    threshold: int = 5
    cooldown: float = 900.0
    fails: dict = field(default_factory=dict)   # host -> [count, opened_at]

    def ok(self, host: str) -> bool:
        n, at = self.fails.get(host, [0, 0.0])
        if n < self.threshold:
            return True
        return (time.time() - at) > self.cooldown

    def fail(self, host: str) -> None:
        n = self.fails.get(host, [0, 0.0])[0] + 1
        self.fails[host] = [n, time.time() if n >= self.threshold else 0.0]

    def success(self, host: str) -> None:
        self.fails.pop(host, None)

    def retry_after(self, host: str) -> float:
        n, at = self.fails.get(host, [0, 0.0])
        if n < self.threshold:
            return 0.0
        return max(0.0, self.cooldown - (time.time() - at))


def _decode(raw: bytes, content_type: str) -> tuple[str, str]:
    # UTF-8 is unambiguous when valid; legacy headers are often stale.
    try:
        enc = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
        return raw.decode(enc), enc
    except UnicodeDecodeError:
        pass
    declared = []
    for value in (raw[:4096].decode("ascii", "ignore"), content_type or ""):
        m = re.search(r"charset=[\"']?([\w-]+)", value, re.I)
        if m:
            declared.append(m.group(1).lower())
    for enc in declared:
        enc = {"gbk": "gb18030", "gb2312": "gb18030"}.get(enc, enc)
        if enc in ("iso-8859-1", "latin1", "ascii"):
            continue
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            pass
    # Both Big5 and GB18030 may decode successfully. Score language/coherence
    # instead of accepting whichever decoder happens to run first.
    match = from_bytes(raw, cp_isolation=["big5", "gb18030", "cp950"]).best()
    if match:
        return str(match), match.encoding
    return raw.decode("utf-8", "replace"), "utf-8"


class CircuitOpen(RuntimeError):
    """Pause the job's retry loop until explicit resume or cooldown."""


def is_challenge(html: str, status: int) -> bool:
    if status in (403, 503) and len(html) < 20000:
        if any(m in html for m in CHALLENGE_MARKERS):
            return True
    head = html[:6000]
    return any(m in head for m in CHALLENGE_MARKERS) and len(html) < 20000


class Fetcher:
    def __init__(self, cache_dir: str, delay: float = 1.0, jitter: float = 0.4,
                 retries: int = 3, timeout: int = 25):
        self.cache_dir = cache_dir
        self.delay = delay
        self.jitter = jitter
        self.retries = retries
        self.timeout = timeout
        self.breaker = Breaker()
        self.n_requests = 0
        self.n_cache = 0
        self._last_host: dict[str, float] = {}
        self._throttle_lock = threading.Lock()
        self._cache_locks = [threading.Lock() for _ in range(64)]
        self._mirrors: dict[str, list[str]] | None = None
        os.makedirs(cache_dir, exist_ok=True)

    def mirrors(self, host: str) -> list[str]:
        """Domain chết là chuyện thường ngày; mirror map nằm ở configs/mirrors.json."""
        if self._mirrors is None:
            self._mirrors = {}
            for path in ("configs/mirrors.json", "mirrors.json"):
                if os.path.exists(path):
                    try:
                        with open(path, encoding="utf-8") as f:
                            self._mirrors = json.load(f)
                        break
                    except Exception:
                        pass
        return [m for m in self._mirrors.get(host, []) if m != host]

    def _paths(self, url: str):
        h = hashlib.sha1(url.encode()).hexdigest()
        d = os.path.join(self.cache_dir, h[:2])
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, h + ".html.gz"), os.path.join(d, h + ".meta")

    def _throttle(self, host: str) -> None:
        with self._throttle_lock:
            prev = self._last_host.get(host, 0.0)
            wait = self.delay - (time.time() - prev)
            if wait > 0:
                time.sleep(wait + random.uniform(0, self.jitter))
            self._last_host[host] = time.time()

    def invalidate(self, url: str) -> None:
        with self._cache_lock(url):
            for path in self._paths(url):
                Path(path).unlink(missing_ok=True)

    def _cache_lock(self, url: str):
        return self._cache_locks[int(hashlib.sha1(url.encode()).hexdigest()[:8], 16) % 64]

    def reset_hosts(self, urls) -> None:
        for host in {urlparse(u).netloc for u in urls}:
            self.breaker.success(host)
            for mirror in self.mirrors(host):
                self.breaker.success(mirror)

    def get(self, url: str, referer: str | None = None, profile: str = "desktop",
            force: bool = False, allow_mirror: bool = True) -> Page:
        # Release origin lock before trying a mirror (avoids A -> B / B -> A deadlock).
        try:
            with self._cache_lock(url):
                return self._get_origin(url, referer, profile, force)
        except Exception as error:
            last_error = error
        if allow_mirror:
            host = urlparse(url).netloc
            for alt in self.mirrors(host):
                alt_url = url.replace(f"//{host}", f"//{alt}", 1)
                try:
                    pg = self.get(alt_url, referer=referer, profile=profile,
                                  force=force, allow_mirror=False)
                    pg.url = url
                    return pg
                except Exception:
                    continue
        raise last_error

    def _get_origin(self, url, referer, profile, force) -> Page:
        body_p, meta_p = self._paths(url)
        if not force and os.path.exists(body_p):
            try:
                with gzip.open(body_p, "rb") as stream:
                    raw = stream.read()
                with open(meta_p, encoding="utf-8") as stream:
                    meta = json.load(stream)
                if meta.get("sha256") and hashlib.sha256(raw).hexdigest() != meta["sha256"]:
                    raise ValueError("cache checksum mismatch")
                html = raw.decode(meta.get("encoding", "utf-8"))
                status = int(meta.get("status", 200))
                if status >= 400 or meta.get("challenge") or is_challenge(html, status):
                    raise ValueError("unsuccessful cached response")
                self.n_cache += 1
                return Page(url, meta.get("final_url", url), status, html,
                            meta.get("encoding", "utf-8"), True, len(raw), False)
            except (OSError, EOFError, ValueError, LookupError, TypeError, AttributeError, zlib.error):
                for path in (body_p, meta_p):
                    Path(path).unlink(missing_ok=True)

        host = urlparse(url).netloc
        if not self.breaker.ok(host):
            raise CircuitOpen(f"CIRCUIT_OPEN: {host}; retry in {self.breaker.retry_after(host):.0f}s; resume để thử lại")
        last_err = None
        for attempt in range(self.retries):
            if not self.breaker.ok(host):
                break
            self._throttle(host)
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": PROFILES.get(profile, PROFILES["desktop"]),
                    "Referer": referer or url,
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
                    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                })
                with urllib.request.urlopen(req, timeout=self.timeout) as response:
                    raw = response.read()
                    if response.headers.get("Content-Encoding", "").lower() == "gzip":
                        raw = gzip.decompress(raw)
                    status, final = response.status, response.geturl()
                    ctype = response.headers.get("Content-Type", "")
                    retry_after = response.headers.get("Retry-After")
                self.n_requests += 1
                html, enc = _decode(raw, ctype)
                chal = is_challenge(html, status)
                if status >= 400 or chal:
                    raise urllib.error.HTTPError(url, status, "challenge" if chal else "HTTP error",
                                                 {"Retry-After": retry_after or "0"}, None)
                self.breaker.success(host)
                meta = {"url": url, "final_url": final, "status": status,
                        "encoding": enc, "challenge": False, "at": time.time(),
                        "sha256": hashlib.sha256(raw).hexdigest()}
                self._write_cache(body_p, meta_p, raw, meta)
                return Page(url, final, status, html, enc, False, len(raw), False)
            except urllib.error.HTTPError as error:
                last_err = error
                if error.code in (404, 410):
                    break
                self.breaker.fail(host)
                if error.code == 403:
                    profile = "mobile" if profile == "desktop" else "wechat"
                wait = 1.5 * (attempt + 1)
                retry_after = error.headers.get("Retry-After") if error.headers else None
                if retry_after:
                    try:
                        wait = float(retry_after)
                    except ValueError:
                        try:
                            wait = parsedate_to_datetime(retry_after).timestamp() - time.time()
                        except (ValueError, TypeError, OverflowError):
                            pass
            except Exception as error:
                last_err = error
                self.breaker.fail(host)
                wait = 1.5 * (attempt + 1)
            if attempt < self.retries - 1 and self.breaker.ok(host):
                time.sleep(max(0, min(wait, 60)))
        if not self.breaker.ok(host):
            raise CircuitOpen(f"CIRCUIT_OPEN: {host}; {last_err}; resume để thử lại")
        raise RuntimeError(f"fetch failed: {url} ({last_err})")

    @staticmethod
    def _write_cache(body_path, meta_path, raw, meta):
        pending = []
        try:
            for target, data in ((body_path, gzip.compress(raw)),
                                 (meta_path, json.dumps(meta).encode())):
                with tempfile.NamedTemporaryFile(dir=os.path.dirname(target), delete=False) as stream:
                    pending.append((stream.name, target))
                    stream.write(data)
            for source, target in pending:
                os.replace(source, target)
        finally:
            for source, _ in pending:
                Path(source).unlink(missing_ok=True)
