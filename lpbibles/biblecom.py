"""Bible.com (YouVersion) source: licensed Bibles, for churches that have the right to use them.

Works as the original command-line tool did: the same requests, with the same headers (they make the
requests look like they come from a web browser), the same two ways to get a Bible
  1. the offline zip, when the Bible has one;
  2. otherwise chapter by chapter, with retries and a small pause between chapters,
and the same ProPresenter files at the end (headings, verse ranges and all books kept; see biblecom_pp.py).

Not verified against the live site from the build server (it refuses datacenter addresses), so every
failure is reported in plain words and never touches the Bibles that are already saved.
"""

from __future__ import annotations

import html
import io
import json
import re
import threading
import time
import zipfile
from pathlib import PurePosixPath
from typing import Callable, Optional

import requests

from . import netutil
from .biblecom_html import decode_yves_bytes, usx_verses
from .biblecom_pp import build_usx, chapter_key, slim_metadata
from .books import book_number
from .model import BibleError, Entry, ParsedBible

SITE = "https://www.bible.com"
CONFIG_URL = SITE + "/api/bible/configuration"
VERSIONS_URL = SITE + "/api/bible/versions"
METADATA_URL = "https://nodejs.bible.com/api/bible/version/3.3"
CHAPTER_URL = SITE + "/_next/data/{api_id}/en/bible/{bible_id}/{usfm}.{abbr}.json"

# The headers of the original tool (bible_import.py), sent with every request to Bible.com.
HEADERS = {
    "Referer": "https://bible.com/",
    "Origin": "https://bible.com",
    "Accept": "application/json",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36"
}

#: seconds to wait between chapters when a Bible is read page by page (be kind to the server)
CHAPTER_PAUSE = 0.4
MAX_EMPTY_CHAPTERS = 3      # chapters that arrived but have no readable verses; more is a failed download

Progress = Callable[[int, int, Optional[float]], None]  # done, total, seconds left or None


def _get(url: str, **kw) -> requests.Response:
    """One place for every request, so tests can replace it."""
    kw.setdefault("headers", HEADERS)
    return netutil.get(url, **kw)


def _json(r: requests.Response):
    try:
        return r.json()
    except ValueError:
        raise netutil.NetworkError("Bible.com sent something we could not read.")


def fetch_languages(cancel: Optional[threading.Event] = None) -> list[dict]:
    """[{"tag": "nld", "native": "Nederlands", "english": "Dutch"}, …]"""
    data = _json(_get(CONFIG_URL, cancel=cancel))
    try:
        versions = data["response"]["data"]["default_versions"]
    except (KeyError, TypeError):
        raise netutil.NetworkError("Bible.com sent something we could not read.")
    out = []
    for v in versions:
        tag = v.get("language_tag")
        if not tag:
            continue
        out.append({"tag": tag, "native": v.get("local_name") or v.get("name") or tag,
                    "english": v.get("name") or v.get("local_name") or tag})
    return out


def fetch_versions(tag: str, cancel: Optional[threading.Event] = None) -> list[Entry]:
    data = _json(_get(VERSIONS_URL, params={"language_tag": tag, "type": "all"}, cancel=cancel))
    try:
        items = data["response"]["data"]["versions"]
    except (KeyError, TypeError):
        raise netutil.NetworkError("Bible.com sent something we could not read.")
    out = []
    for v in items:
        vid = v.get("id")
        if vid is None:
            continue
        out.append(Entry(
            key=f"biblecom:{vid}", source="biblecom",
            name=str(v.get("local_title") or v.get("title") or vid).strip(),
            short=str(v.get("local_abbreviation") or v.get("abbreviation") or vid).strip(),
            language="", lang_code=tag, licensed=True, size_mb=None, note="",
            ref={"id": int(vid), "abbr": str(v.get("local_abbreviation") or v.get("abbreviation") or "")}))
    return out


def fetch_metadata(bible_id: int, cancel: Optional[threading.Event] = None) -> dict:
    return _json(_get(METADATA_URL, params={"id": bible_id}, cancel=cancel))


def _api_id(cancel) -> str:
    """The build id of the website, needed to ask for single chapters."""
    html = _get(SITE, cancel=cancel).text
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise netutil.NetworkError("Bible.com changed its pages. Import a file instead.")
    try:
        return json.loads(m.group(1))["buildId"]
    except (ValueError, KeyError):
        raise netutil.NetworkError("Bible.com changed its pages. Import a file instead.")


def _apply_metadata(pb: ParsedBible, meta: dict) -> None:
    pb.name = str(meta.get("local_title") or meta.get("title") or pb.name)
    pb.short = str(meta.get("local_abbreviation") or meta.get("abbreviation") or pb.short)
    lang = meta.get("language") or {}
    pb.language = str(lang.get("name") or pb.language)
    pb.lang_code = str(lang.get("iso_639_3") or lang.get("language_tag") or pb.lang_code)
    pb.direction = "rtl" if str(lang.get("text_direction") or "").lower() == "rtl" else "ltr"
    pb.copyright = str(meta.get("copyright_long") or meta.get("copyright_short") or "").strip()
    seen_short: set[str] = set()
    for b in meta.get("books") or []:
        num = book_number(str(b.get("usfm") or ""))
        if not num:
            continue
        long_ = str(b.get("human_long") or b.get("human") or "")
        short = str(b.get("human") or long_)
        if short in seen_short:      # two books with the same short name: use the long one
            short = long_
        seen_short.add(short)
        pb.book_names[num] = (long_, short, str(b.get("abbreviation") or short))


def _chapter_total(meta: dict) -> int:
    total = 0
    for b in meta.get("books") or []:
        if book_number(str(b.get("usfm") or "")):
            total += len(b.get("chapters") or [])
    return total


def _listed_chapters(meta: dict) -> list[tuple[str, int]]:
    """Every chapter of the usual 66 books that Bible.com says this Bible has, as ('GEN', 1)."""
    out: list[tuple[str, int]] = []
    for b in meta.get("books") or []:
        if not isinstance(b, dict) or not book_number(str(b.get("usfm") or "")):
            continue
        for ch in b.get("chapters") or []:
            key = chapter_key(str(ch.get("usfm") or "")) if isinstance(ch, dict) else None
            if key and book_number(key[0]) and key not in out:
                out.append(key)
    return out


def _missing_pages(meta: dict, pages: dict) -> list[tuple[str, int]]:
    """The listed chapters that were not received at all."""
    return [(code, n) for code, n in _listed_chapters(meta) if n not in pages.get(code, {})]


def _check_complete(pb: ParsedBible, meta: dict, pages: dict) -> None:
    """Refuses a download that stopped early or lost chapters, so half a Bible is never saved as a whole one.

    A chapter that was never received is always an error. A chapter that was received but has no verses
    we can read (an odd page) is allowed a few times; more than that means Bible.com changed its pages.
    """
    listed = _listed_chapters(meta)
    missing = _missing_pages(meta, pages)
    if missing:
        code, n = missing[0]
        raise netutil.NetworkError(
            f"Bible.com did not give the whole Bible ({len(missing)} of {len(listed)} chapters are missing, "
            f"the first is {code} {n}). Nothing was saved. Try again later.")
    empty = [(code, n) for code, n in listed if not pb.verses.get(book_number(code), {}).get(n)]
    if len(empty) > max(MAX_EMPTY_CHAPTERS, len(listed) // 100):
        code, n = empty[0]
        raise netutil.NetworkError(
            f"{len(empty)} of {len(listed)} chapters from Bible.com could not be read (the first is {code} {n}). "
            "Bible.com may have changed its pages. Nothing was saved. Import a file instead.")


class _Rate:
    """Estimates the time left from the speed so far."""

    def __init__(self):
        self.start = time.monotonic()

    def eta(self, done: int, total: int) -> Optional[float]:
        if done < 3 or total <= done:
            return None
        per = (time.monotonic() - self.start) / done
        return per * (total - done)


def download(entry: Entry, cancel: Optional[threading.Event] = None,
             progress: Optional[Progress] = None, pause: float = CHAPTER_PAUSE) -> ParsedBible:
    """Downloads one Bible. Raises NetworkError, Cancelled or BibleError."""
    meta = fetch_metadata(entry.ref["id"], cancel)
    pb = ParsedBible(name=entry.name, short=entry.short, language=entry.language, lang_code=entry.lang_code)
    _apply_metadata(pb, meta)
    total = max(_chapter_total(meta), 1)
    if progress:
        progress(0, total, None)
    rate = _Rate()
    done = 0
    pages: dict[str, dict[int, str]] = {}      # book code > chapter number > chapter page (HTML)

    def chapter_done(key=None) -> None:
        """Counts a chapter of the usual 66 books (the total has only those), and never past the total."""
        nonlocal done
        if not key or not book_number(key[0]):
            return
        done = min(done + 1, total)
        if progress:
            progress(done, total, rate.eta(done, total))

    offline = meta.get("offline")
    if isinstance(offline, dict) and offline.get("url"):
        try:
            raw = netutil.download("https:" + offline["url"], cancel=cancel, headers=HEADERS)
            _read_offline_zip(raw, pages, chapter_done, cancel)
            if _missing_pages(meta, pages):        # a zip without all the chapters: get them page by page
                raise zipfile.BadZipFile("incomplete")
        except (zipfile.BadZipFile, netutil.NetworkError) as e:
            if isinstance(e, netutil.NetworkError) and e.offline:
                raise
            pages.clear()          # start again page by page
            done = 0
            rate = _Rate()
            _read_pages(meta, entry, pb, pages, chapter_done, cancel, pause)
    else:
        _read_pages(meta, entry, pb, pages, chapter_done, cancel, pause)
    assemble(pb, pages, meta)
    pb.validate()
    _check_complete(pb, meta, pages)
    return pb


def assemble(pb: ParsedBible, pages: dict, meta: dict) -> None:
    """USX of every book as the original tool made it, and the verses of the usual 66 books read from it."""
    for code, (data, root) in build_usx(pages).items():
        pb.usx[code] = data
        num = book_number(code)
        if num:
            usx_verses(root, num, pb)
    pb.source_meta = slim_metadata(meta)


def _read_offline_zip(raw: bytes, pages: dict, chapter_done, cancel) -> None:
    zf = zipfile.ZipFile(io.BytesIO(raw))
    for name in sorted(zf.namelist()):
        if not name.lower().endswith(".yves"):
            continue
        netutil.check(cancel)
        p = PurePosixPath(name)
        page = decode_yves_bytes(zf.read(name))
        key = chapter_key(f"{p.parent.name}.{p.name.split('.')[0]}")
        if key:
            pages.setdefault(key[0], {})[key[1]] = page
        chapter_done(key)


def _read_pages(meta: dict, entry: Entry, pb: ParsedBible, pages: dict, chapter_done, cancel, pause: float) -> None:
    books = meta.get("books") or []
    if not books or not (books[0].get("chapters") or []):
        raise BibleError("Bible.com did not list the chapters of this Bible.")
    api_id = _api_id(cancel)
    abbr = str(entry.ref.get("abbr") or pb.short)
    usfm: Optional[str] = books[0]["chapters"][0]["usfm"]
    seen: set[str] = set()
    while usfm and usfm not in seen:
        seen.add(usfm)
        netutil.check(cancel)
        url = CHAPTER_URL.format(api_id=api_id, bible_id=entry.ref["id"], usfm=usfm, abbr=abbr)
        try:
            data = _json(_get(url, cancel=cancel, retries=5, backoff=3.0))
        except netutil.NetworkError as e:
            if e.status != 404:
                raise
            # Bible.com put a new version of its site online during the download: the address of the chapters
            # changed. Ask for the new one and go on from this chapter, instead of losing everything so far.
            fresh = _api_id(cancel)
            if fresh == api_id:
                raise
            api_id = fresh
            url = CHAPTER_URL.format(api_id=api_id, bible_id=entry.ref["id"], usfm=usfm, abbr=abbr)
            data = _json(_get(url, cancel=cancel, retries=5, backoff=3.0))
        props = data.get("pageProps") or {}
        info = props.get("chapterInfo")
        if "__N_REDIRECT" in props or info is None:
            data = _json(_get(url, params={"version": entry.ref["id"], "usfm": f"{usfm}.{abbr}"}, cancel=cancel))
            props = data.get("pageProps") or {}
            info = props.get("chapterInfo")
        if not info:
            raise netutil.NetworkError("Bible.com changed its pages. Import a file instead.")
        key = chapter_key(str((props.get("params") or {}).get("usfm") or usfm))
        if key:
            pages.setdefault(key[0], {})[key[1]] = html.unescape(str(info.get("content") or ""))
        chapter_done(key)
        nxt = info.get("next")
        try:
            usfm = str(nxt["usfm"][0]) if nxt else None
        except (KeyError, IndexError, TypeError):       # an answer in another form: the end, checked for missing chapters
            usfm = None
        if usfm:
            netutil.sleep(pause, cancel)
