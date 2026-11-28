"""L2 — adapter 52shuku (template: wp-linear).

Đặc điểm template:
  /<cat>/<shard>/<id>.html          → book page (metadata + 162 link "第N页")
  /<cat>/<shard>/<id>_2..N.html     → trang đọc, <article class="article-content">
  Chương = <p> bắt đầu bằng "第N章"; 1 chương có thể vắt qua nhiều trang.
"""
from __future__ import annotations
from dataclasses import dataclass, field

from .fetch import Fetcher
from .sources import LinearReader


@dataclass
class BookMeta:
    url: str
    title: str
    author: str
    status: str
    intro: str
    page_urls: list[str] = field(default_factory=list)
    para_sources: list[str] = field(default_factory=list)


def parse_book_page(html: str, url: str) -> BookMeta:
    plan = LinearReader().discover(html, url)
    return BookMeta(url, plan.title, plan.author, plan.status, plan.intro, plan.urls)


def parse_reading_page(html: str) -> list[str]:
    return LinearReader().extract(html, "")


def crawl_book(fetcher: Fetcher, url: str, log=print) -> tuple[BookMeta, list[str]]:
    log(f"[book] {url}")
    first = fetcher.get(url)
    if first.challenge:
        raise RuntimeError("CONTENT_BLOCKED: challenge trên trang sách")
    meta = parse_book_page(first.html, first.final_url)
    if not meta.page_urls:
        raise RuntimeError("NO_PAGES: không có trang đọc")
    log(f"[book] {meta.title!r} author={meta.author!r} status={meta.status} "
        f"pages={len(meta.page_urls)}")

    paras: list[str] = []
    for i, pu in enumerate(meta.page_urls, 1):
        pg = fetcher.get(pu, referer=url)
        got = parse_reading_page(pg.html)
        from .pipeline import _check_access
        if pg.challenge or not got:
            raise RuntimeError(f"EMPTY_OR_BLOCKED: page {i}: {pu}")
        _check_access(got)
        paras.extend(got)
        meta.para_sources.extend([pg.final_url] * len(got))
        if i % 20 == 0 or i == len(meta.page_urls):
            log(f"  [{i}/{len(meta.page_urls)}] paras={len(paras)} cache={fetcher.n_cache}")
    return meta, paras
