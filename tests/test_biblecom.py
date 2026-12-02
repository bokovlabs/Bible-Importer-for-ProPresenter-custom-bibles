import io
import json
import threading
import zipfile

import pytest

from lpbibles import biblecom, netutil
from lpbibles.biblecom_html import add_chapter, decode_yves_bytes
from lpbibles.model import BibleError, Entry, ParsedBible

# A chapter page in the shape Bible.com serves (class names as the original tool expects them).
CHAPTER_JHN_1 = """
<div class="ChapterContent_chapter__abc chapter ch1" data-usfm="JHN.1">
  <div class="ChapterContent_label__x label">1</div>
  <div class="ChapterContent_s1__y s1"><span class="ChapterContent_heading__z heading">The Word</span></div>
  <div class="p">
    <span class="verse v1" data-usfm="JHN.1.1"><span class="label">1</span><span class="content">In the beginning was the Word,</span></span>
    <span class="verse v2" data-usfm="JHN.1.2"><span class="label">2</span><span class="content"> and the Word  was with God. ¶</span></span>
  </div>
  <div class="q">
    <span class="verse v3 v4" data-usfm="JHN.1.3+JHN.1.4"><span class="label">3-4</span><span class="content">All things were made through him.</span></span>
  </div>
</div>
"""

CHAPTER_BAD_NUMBER = '<div class="chapter" data-usfm="JHN.intro"><div class="p"><span class="verse v1"><span class="label">1</span><span class="content">x</span></span></div></div>'


def test_chapter_page_is_read():
    pb = ParsedBible()
    assert add_chapter(CHAPTER_JHN_1, "JHN", pb)
    assert pb.verses[43][1][1] == "In the beginning was the Word,"
    assert pb.verses[43][1][2] == "and the Word was with God."          # spaces tidied, ¶ removed
    assert pb.verses[43][1][3] == "All things were made through him."   # range label "3-4" is kept at verse 3


def test_odd_pages_are_skipped_not_fatal():
    pb = ParsedBible()
    assert not add_chapter(CHAPTER_BAD_NUMBER, "JHN", pb)
    assert not add_chapter("<p>nothing here</p>", "JHN", pb)
    assert not add_chapter(CHAPTER_JHN_1, "XYZ", pb)      # a book outside the 66
    assert pb.verse_count == 0


def _scramble(plain: bytes) -> bytes:
    """The reverse of decode_yves_bytes (to make a test file)."""
    out = bytearray(plain)
    n = len(out)

    def inv(b):  # inverse of ((b >> 5) | (b << 3)) & 0xFF is a rotate right by 3 ... i.e. rotate left by 5
        return ((b << 5) | (b >> 3)) & 0xFF
    for i in range(0, n, 2):
        j = i + 1
        if n > j:
            a, b = out[i], out[j]
            out[i] = inv(b)
            out[j] = inv(a)
        else:
            out[i] = inv(out[i])
    return bytes(out)


def test_yves_roundtrip():
    text = CHAPTER_JHN_1.encode("utf-8")
    assert decode_yves_bytes(_scramble(text)) == CHAPTER_JHN_1


META = {
    "title": "New Bible", "local_title": "Nieuwe Bijbel", "abbreviation": "NB", "local_abbreviation": "NBV21",
    "language": {"name": "Dutch", "iso_639_3": "nld", "text_direction": "ltr", "language_tag": "nld"},
    "copyright_long": "© Test publisher", "offline": None,
    "books": [{"usfm": "JHN", "human": "Johannes", "human_long": "Evangelie volgens Johannes", "abbreviation": "Joh",
               "chapters": [{"usfm": "JHN.1"}, {"usfm": "JHN.2"}]},
              {"usfm": "TOB", "human": "Tobit", "human_long": "Tobit", "abbreviation": "Tob", "chapters": [{"usfm": "TOB.1"}]}],
}


class FakeResponse:
    def __init__(self, payload=None, text=""):
        self._p, self.text, self.status_code = payload, text, 200

    def json(self):
        return self._p


def fake_site(monkeypatch, pages):
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        if url == biblecom.METADATA_URL:
            return FakeResponse(META)
        if url == biblecom.SITE:
            return FakeResponse(text='<html><script id="__NEXT_DATA__" type="application/json">{"buildId": "B1"}</script></html>')
        for usfm, body in pages.items():
            if f"/{usfm}." in url:
                return FakeResponse(body)
        raise netutil.NetworkError("The server answered 404.")
    monkeypatch.setattr(biblecom, "_get", fake_get)
    return calls


def page(content, nxt):
    return {"pageProps": {"chapterInfo": {"content": content, "next": {"usfm": [nxt]} if nxt else None}}}


def test_download_page_by_page_with_progress(monkeypatch):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)   # the sample has one book
    fake_site(monkeypatch, {"JHN.1": page(CHAPTER_JHN_1, "JHN.2"),
                            "JHN.2": page(CHAPTER_JHN_1.replace("JHN.1", "JHN.2").replace('ch1', 'ch2'), None)})
    seen = []
    entry = Entry(key="biblecom:1", source="biblecom", name="x", short="x", language="", ref={"id": 1, "abbr": "NBV21"})
    pb = biblecom.download(entry, progress=lambda d, t, eta: seen.append((d, t)), pause=0)
    assert seen[0] == (0, 2) and seen[-1] == (2, 2)          # the book outside the 66 is not counted
    assert pb.name == "Nieuwe Bijbel" and pb.short == "NBV21" and pb.lang_code == "nld"
    assert pb.book_names[43][0] == "Evangelie volgens Johannes" and pb.copyright.startswith("©")
    assert pb.verses[43][1][1].startswith("In the beginning")


def test_download_can_be_cancelled(monkeypatch):
    fake_site(monkeypatch, {"JHN.1": page(CHAPTER_JHN_1, "JHN.2")})
    cancel = threading.Event()
    entry = Entry(key="biblecom:1", source="biblecom", name="x", short="x", language="", ref={"id": 1, "abbr": "NBV21"})

    def progress(d, t, eta):
        if d == 1:
            cancel.set()
    with pytest.raises(netutil.Cancelled):
        biblecom.download(entry, cancel=cancel, progress=progress, pause=0)


def test_site_change_gives_a_plain_message(monkeypatch):
    calls = fake_site(monkeypatch, {"JHN.1": {"pageProps": {"chapterInfo": None}}})
    entry = Entry(key="biblecom:1", source="biblecom", name="x", short="x", language="", ref={"id": 1, "abbr": "NBV21"})
    with pytest.raises((netutil.NetworkError, BibleError)):
        biblecom.download(entry, pause=0)


def _zip_of(chapters) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in chapters:
            z.writestr(f"JHN/{n}.yves", _scramble(_chapter(n).encode()))
    return buf.getvalue()


def _chapter(n: int) -> str:
    return CHAPTER_JHN_1.replace("JHN.1", f"JHN.{n}").replace("ch1", f"ch{n}")


def _meta(chapters: int, **more) -> dict:
    """The sample metadata with John listed as having this many chapters."""
    books = [dict(META["books"][0], chapters=[{"usfm": f"JHN.{n}"} for n in range(1, chapters + 1)]), META["books"][1]]
    return dict(META, books=books, **more)


ENTRY = Entry(key="biblecom:1", source="biblecom", name="x", short="x", language="", ref={"id": 1, "abbr": "NBV21"})


def test_offline_zip(monkeypatch):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    meta = dict(META, offline={"url": "//example.invalid/nbv.zip"})
    monkeypatch.setattr(biblecom, "fetch_metadata", lambda i, c=None: meta)
    monkeypatch.setattr(netutil, "download", lambda url, **kw: _zip_of([1, 2]))
    monkeypatch.setattr(biblecom, "_get", lambda url, **kw: pytest.fail("a complete zip needs no pages"))
    pb = biblecom.download(ENTRY, pause=0)
    assert sorted(pb.verses[43]) == [1, 2]


def test_offline_zip_too_few_books_is_refused(monkeypatch):
    meta = dict(META, offline={"url": "//example.invalid/nbv.zip"})
    monkeypatch.setattr(biblecom, "fetch_metadata", lambda i, c=None: meta)
    monkeypatch.setattr(netutil, "download", lambda url, **kw: _zip_of([1, 2]))
    with pytest.raises(BibleError):         # one book only: refused by the size check, after reading it
        biblecom.download(ENTRY, pause=0)


def test_short_offline_zip_falls_back_to_pages(monkeypatch):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    calls = fake_site(monkeypatch, {"JHN.1": page(_chapter(1), "JHN.2"), "JHN.2": page(_chapter(2), None)})
    monkeypatch.setattr(biblecom, "fetch_metadata", lambda i, c=None: dict(META, offline={"url": "//example.invalid/nbv.zip"}))
    monkeypatch.setattr(netutil, "download", lambda url, **kw: _zip_of([1]))       # chapter 2 is not in the zip
    seen = []
    pb = biblecom.download(ENTRY, progress=lambda d, t, eta: seen.append((d, t)), pause=0)
    assert sorted(pb.verses[43]) == [1, 2]
    assert any("/JHN.2." in u for u in calls)
    assert seen[-1] == (2, 2)                                                       # counted from the start again


def test_short_offline_zip_and_short_pages_is_refused(monkeypatch):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    fake_site(monkeypatch, {"JHN.1": page(_chapter(1), None)})
    monkeypatch.setattr(biblecom, "fetch_metadata", lambda i, c=None: dict(META, offline={"url": "//example.invalid/nbv.zip"}))
    monkeypatch.setattr(netutil, "download", lambda url, **kw: _zip_of([1]))
    with pytest.raises(netutil.NetworkError, match="1 of 2 chapters are missing.*JHN 2"):
        biblecom.download(ENTRY, pause=0)


@pytest.mark.parametrize("last_next", [None, "JHN.1"])        # the chain just ends, or loops back to a seen chapter
def test_download_that_ends_early_is_refused(monkeypatch, last_next):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    pages = {"JHN.1": page(_chapter(1), "JHN.2"), "JHN.2": page(_chapter(2), "JHN.3"), "JHN.3": page(_chapter(3), last_next)}
    fake_site(monkeypatch, pages)
    monkeypatch.setattr(biblecom, "fetch_metadata", lambda i, c=None: _meta(10))
    with pytest.raises(netutil.NetworkError, match="7 of 10 chapters are missing.*JHN 4"):
        biblecom.download(ENTRY, pause=0)


def _chain(count: int, unreadable=()) -> dict:
    return {f"JHN.{n}": page("" if n in unreadable else _chapter(n), f"JHN.{n + 1}" if n < count else None)
            for n in range(1, count + 1)}


def test_a_few_unreadable_chapters_are_allowed(monkeypatch):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    fake_site(monkeypatch, _chain(10, unreadable={2, 5, 9}))
    monkeypatch.setattr(biblecom, "fetch_metadata", lambda i, c=None: _meta(10))
    pb = biblecom.download(ENTRY, pause=0)
    assert sorted(pb.verses[43]) == [1, 3, 4, 6, 7, 8, 10]


def test_many_unreadable_chapters_are_refused(monkeypatch):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    fake_site(monkeypatch, _chain(10, unreadable={2, 4, 6, 8}))
    monkeypatch.setattr(biblecom, "fetch_metadata", lambda i, c=None: _meta(10))
    with pytest.raises(netutil.NetworkError, match="4 of 10 chapters from Bible.com could not be read.*JHN 2"):
        biblecom.download(ENTRY, pause=0)


def test_chapters_outside_the_66_books_and_intros_are_not_required(monkeypatch):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    meta = _meta(2)
    meta["books"][0]["chapters"].insert(0, {"usfm": "JHN.INTRO1"})
    assert biblecom._listed_chapters(meta) == [("JHN", 1), ("JHN", 2)]              # not TOB.1, not the intro
    fake_site(monkeypatch, {"JHN.INTRO1": page("<p>intro</p>", "JHN.1"), "JHN.1": page(_chapter(1), "JHN.2"),
                            "JHN.2": page(_chapter(2), None)})
    monkeypatch.setattr(biblecom, "fetch_metadata", lambda i, c=None: meta)
    assert sorted(biblecom.download(ENTRY, pause=0).verses[43]) == [1, 2]


def test_an_incomplete_download_is_not_saved(monkeypatch, tmp_path):
    """Through the same call the export uses: nothing reaches the saved copies when chapters are missing."""
    from lpbibles.backend import Backend
    from lpbibles.library import Library
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    fake_site(monkeypatch, {"JHN.1": page(_chapter(1), None)})
    library = Library(tmp_path / "lib")
    with pytest.raises(netutil.NetworkError):
        library.save(Backend(tmp_path / "cache").download(ENTRY, None, None), "biblecom", ENTRY.key)
    assert library.all() == []


def test_language_and_version_lists(monkeypatch):
    def fake_get(url, **kw):
        if url == biblecom.CONFIG_URL:
            return FakeResponse({"response": {"data": {"default_versions": [
                {"language_tag": "nld", "local_name": "Nederlands", "name": "Dutch"}]}}})
        return FakeResponse({"response": {"data": {"versions": [
            {"id": 75, "local_title": "Nieuwe Bijbelvertaling 2021", "local_abbreviation": "NBV21"}]}}})
    monkeypatch.setattr(biblecom, "_get", fake_get)
    assert biblecom.fetch_languages() == [{"tag": "nld", "native": "Nederlands", "english": "Dutch"}]
    v = biblecom.fetch_versions("nld")
    assert v[0].short == "NBV21" and v[0].licensed and v[0].ref["id"] == 75
