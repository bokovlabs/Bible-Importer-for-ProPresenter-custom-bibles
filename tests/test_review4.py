"""Problems found in the fourth review (lists, network, files, the command-line tool, the Windows helper).
Each one was shown with an input first; the window's part is in test_review4_gui.py."""

import io
import json
import shutil
import sys
import zipfile
from pathlib import Path

import pytest
import requests

from lpbibles import biblecom, catalog, ebible, export_lp, getbible, importers, netutil, usfm
from lpbibles import windows_helper as wh
from lpbibles.library import Library
from lpbibles.model import BibleError, Entry, ParsedBible

import test_biblecom as T
import test_windows_helper as W

ROOT = Path(__file__).resolve().parent.parent


def full(name="Test Bible", short="TB"):
    pb = ParsedBible(name=name, short=short, language="English", lang_code="eng")
    for b in range(1, 67):
        pb.add(b, 1, 1, f"Book {b}.")
    return pb


def entry(source, key, name, language="Russian"):
    return Entry(key=f"{source}:{key}", source=source, name=name, short=key.upper(), language=language)


# ---- the lists --------------------------------------------------------------------------------------

def test_bibles_with_names_in_other_alphabets_are_not_taken_for_the_same_bible(tmp_path, monkeypatch):
    monkeypatch.setattr(getbible, "fetch_catalog", lambda c=None: [entry("getbible", "syn", "Синодальный перевод")])
    monkeypatch.setattr(ebible, "fetch_catalog", lambda c=None: [
        entry("ebible", "nrt", "Новый Русский Перевод"), entry("ebible", "bti", "Библия под редакцией Кулаковых"),
        entry("ebible", "syn", "Синодальный  Перевод"),                     # the same Bible as getBible's: left out
        entry("ebible", "odd", "—", "Russian")])                            # a name without letters is never "the same"
    keys = [e.key for e in catalog.load_free(tmp_path).entries]
    assert keys == ["getbible:syn", "ebible:nrt", "ebible:bti", "ebible:odd"]


def test_a_saved_list_from_the_future_is_fetched_again(tmp_path, monkeypatch):
    calls = []

    def fetch(c=None):
        calls.append(1)
        return [entry("getbible", "kjv", "King James", "English")]
    monkeypatch.setattr(getbible, "fetch_catalog", fetch)
    monkeypatch.setattr(ebible, "fetch_catalog", lambda c=None: [entry("ebible", "web", "World English", "English")])
    catalog.load_free(tmp_path, now=2_000_000.0)                # saved with a clock that was a day ahead
    catalog.load_free(tmp_path, now=2_000_000.0 - 90_000)
    assert len(calls) == 2
    catalog.load_free(tmp_path, now=2_000_000.0 - 90_000 + 60)   # a minute later: the saved list is used
    assert len(calls) == 2
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob(".*.tmp"))


def test_an_empty_bible_com_language_list_is_not_saved_for_a_day(tmp_path, monkeypatch):
    answers = [[], [{"tag": "nld", "native": "Nederlands", "english": "Dutch"}]]
    monkeypatch.setattr(biblecom, "fetch_languages", lambda c=None: answers.pop(0))
    with pytest.raises(netutil.NetworkError):
        catalog.load_biblecom_languages(tmp_path, now=1000.0)
    assert not (tmp_path / "biblecom-languages.json").exists()
    langs, stale = catalog.load_biblecom_languages(tmp_path, now=1060.0)        # the site is fine again a minute later
    assert [l.tag for l in langs] == ["nld"] and not stale


def test_a_saved_bible_com_language_list_in_another_form_is_ignored(tmp_path, monkeypatch):
    (tmp_path / "biblecom-languages.json").write_text(json.dumps({"time": 1000.0, "languages": [{"nope": 1}, 5]}))
    monkeypatch.setattr(biblecom, "fetch_languages", lambda c=None: [{"tag": "nld", "native": "Nederlands", "english": "Dutch"}])
    langs, stale = catalog.load_biblecom_languages(tmp_path, now=1060.0)
    assert [l.tag for l in langs] == ["nld"]
    # and an empty answer later falls back to the saved list, marked as old
    monkeypatch.setattr(biblecom, "fetch_languages", lambda c=None: [])
    langs, stale = catalog.load_biblecom_languages(tmp_path, now=1060.0 + 2 * catalog.MAX_AGE)
    assert [l.tag for l in langs] == ["nld"] and stale


def test_ebible_short_names_have_no_leading_hyphen():
    csv = ("languageCode,translationId,languageName,languageNameInEnglish,title,shortTitle,Redistributable,downloadable,"
           "OTbooks,NTbooks,OTverses,NTverses\n"
           "eng,eng-web,English,English,World English Bible,WEB,True,True,39,27,100,100\n"
           "eng,engkjv,English,English,King James,KJV,True,True,39,27,100,100\n")
    assert [e.short for e in ebible.parse_catalog(csv)] == ["WEB", "KJV"]


# ---- the network -------------------------------------------------------------------------------------

class Answer:
    def __init__(self, status=200, chunks=(), headers=None):
        self.status_code, self._chunks, self.headers = status, chunks, headers or {}

    def iter_content(self, size):
        return iter(self._chunks)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_requests_have_a_short_time_to_connect_and_errors_carry_the_status(monkeypatch):
    seen = {}

    def fake_get(url, **kw):
        seen.update(kw)
        return Answer(404)
    monkeypatch.setattr(requests, "get", fake_get)
    with pytest.raises(netutil.NetworkError) as e:
        netutil.get("https://example.invalid/x")
    assert e.value.status == 404 and not e.value.offline
    assert seen["timeout"] == (netutil.CONNECT_TIMEOUT, 20)
    with pytest.raises(netutil.NetworkError) as e:
        netutil.download("https://example.invalid/x")
    assert e.value.status == 404 and seen["timeout"][0] == netutil.CONNECT_TIMEOUT and seen["stream"]


def test_download_progress_never_passes_the_total(monkeypatch):
    # the server gives the size of the packed data; the pieces we count are unpacked
    monkeypatch.setattr(requests, "get", lambda url, **kw: Answer(200, [b"x" * 500, b"y" * 500], {"Content-Length": "300"}))
    seen = []
    assert len(netutil.download("https://example.invalid/x", progress=lambda d, t: seen.append((d, t)))) == 1000
    assert seen and all(d <= t for d, t in seen)


# ---- Bible.com ---------------------------------------------------------------------------------------

def test_bible_com_progress_counts_only_the_66_books_and_stops_at_the_total(monkeypatch):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    T.fake_site(monkeypatch, {"JHN.1": T.page(T._chapter(1), "JHN.2"), "JHN.2": T.page(T._chapter(2), "TOB.1"),
                              "TOB.1": T.page(T._chapter(1).replace("JHN", "TOB"), None)})
    seen = []
    biblecom.download(T.ENTRY, progress=lambda d, t, eta: seen.append((d, t)), pause=0)
    assert seen == [(0, 2), (1, 2), (2, 2)]                        # Tobit is read but not counted: never "3 of 2"


def test_bible_com_goes_on_when_the_site_is_updated_during_a_download(monkeypatch):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    build = ["B1"]
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        if url == biblecom.METADATA_URL:
            return T.FakeResponse(T.META)
        if url == biblecom.SITE:
            return T.FakeResponse(text=f'<html><script id="__NEXT_DATA__" type="application/json">{{"buildId": "{build[0]}"}}</script></html>')
        if f"/{build[0]}/" not in url:
            raise netutil.NetworkError("The server answered 404.", status=404)
        if "/JHN.1." in url:
            build[0] = "B2"                                          # the site gets a new version after chapter 1
            return T.FakeResponse(T.page(T._chapter(1), "JHN.2"))
        return T.FakeResponse(T.page(T._chapter(2), None))
    monkeypatch.setattr(biblecom, "_get", fake_get)
    pb = biblecom.download(T.ENTRY, pause=0)
    assert sorted(pb.verses[43]) == [1, 2]
    assert calls.count(biblecom.SITE) == 2 and any("/B2/" in u and "/JHN.2." in u for u in calls)


def test_bible_com_404_with_the_same_site_version_is_still_an_error(monkeypatch):
    monkeypatch.setattr(biblecom, "_get", _always_404(T.META))
    with pytest.raises(netutil.NetworkError):
        biblecom.download(T.ENTRY, pause=0)


def _always_404(meta):
    def fake_get(url, **kw):
        if url == biblecom.METADATA_URL:
            return T.FakeResponse(meta)
        if url == biblecom.SITE:
            return T.FakeResponse(text='<html><script id="__NEXT_DATA__" type="application/json">{"buildId": "B1"}</script></html>')
        raise netutil.NetworkError("The server answered 404.", status=404)
    return fake_get


def test_bible_com_next_in_another_form_is_not_a_python_error(monkeypatch):
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    odd = {"pageProps": {"chapterInfo": {"content": T._chapter(1), "next": {"usfm": []}}}}
    T.fake_site(monkeypatch, {"JHN.1": odd})
    with pytest.raises(netutil.NetworkError, match="chapters are missing"):
        biblecom.download(T.ENTRY, pause=0)


# ---- files -------------------------------------------------------------------------------------------

ZEF = ('<?xml version="1.0" encoding="{enc}"?>{prolog}<XMLBIBLE biblename="Zef"><BIBLEBOOK bnumber="1"><CHAPTER cnumber="1">'
       '<VERS vnumber="1">Im Anfang schuf Gott.</VERS></CHAPTER></BIBLEBOOK></XMLBIBLE>')


def test_a_utf16_file_and_a_file_with_a_long_comment_first_are_read():
    pb = importers.parse_bytes(ZEF.format(enc="UTF-16", prolog="").encode("utf-16"), "bibel.xml")
    assert pb.verses[1][1][1] == "Im Anfang schuf Gott."
    long = "<!-- " + "licence text " * 600 + "-->"
    assert len(long) > 4096
    pb = importers.parse_bytes(ZEF.format(enc="UTF-8", prolog=long).encode("utf-8"), "bibel.xml")
    assert pb.verses[1][1][1] == "Im Anfang schuf Gott."
    with pytest.raises(BibleError):
        importers.parse_bytes(b"<html><body>no Bible</body></html>", "page.xml")
    with pytest.raises(BibleError):
        importers.parse_bytes(b"\x00\x01 not xml at all", "x.xml")


def test_a_single_usfm_file_in_an_old_encoding_keeps_its_letters():
    pb = importers.parse_bytes("\\id GEN\n\\c 1\n\\v 1 Au commencement Dieu créa".encode("latin-1"), "gen.usfm")
    assert pb.verses[1][1][1] == "Au commencement Dieu créa"


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_a_zip_with_other_xml_files_before_the_bible_is_read():
    z = ZEF.format(enc="UTF-8", prolog="").encode()
    for files in ({"copyright.xml": b"<copyright>free</copyright>", "zbible.xml": z},
                  {"a/metadata.xml": b"<meta/>", "a/zbible.xml": z},
                  {"readme.txt": b"hello", "bible.osis": (
                      b'<osis><osisText><div type="book" osisID="Gen"><chapter osisID="Gen.1"><verse osisID="Gen.1.1">'
                      b'Im Anfang schuf Gott.</verse></chapter></div></osisText></osis>')}):
        assert importers.parse_bytes(_zip(files), "b.zip").verses[1][1][1] == "Im Anfang schuf Gott."
    with pytest.raises(BibleError, match="no Bible text"):
        importers.parse_bytes(_zip({"copyright.xml": b"<copyright>free</copyright>", "readme.txt": b"x"}), "b.zip")


def test_a_zip_holding_a_json_bible_or_a_propresenter_file_is_read(tmp_path):
    from lpbibles import export_pp
    js = export_lp.write(full("Church Bible", "CB"), tmp_path / "cb.json").read_bytes()
    assert importers.parse_bytes(_zip({"cb.json": js}), "b.zip").verse_count == 66
    rv = export_pp.write_rvbible(full("Church Bible", "CB"), tmp_path / "CB.rvbible").read_bytes()
    pb = importers.parse_bytes(_zip({"send/CB.rvbible": rv}), "b.zip")
    assert pb.verse_count == 66 and pb.name == "Church Bible"
    # three zips deep is not followed
    with pytest.raises(BibleError):
        importers.parse_bytes(_zip({"a.zip": _zip({"b.zip": _zip({"cb.json": js})})}), "c.zip")


def test_a_propresenter_file_zipped_again_inside_a_folder_keeps_its_name(tmp_path):
    from lpbibles import export_pp
    made = export_pp.write_rvbible(full("Church Bible", "CB"), tmp_path / "CB.rvbible")
    files = {}
    with zipfile.ZipFile(made) as z:
        for n in z.namelist():
            files["CB/" + n] = z.read(n)
    pb = importers.parse_bytes(_zip(files), "again.zip")
    assert (pb.name, pb.short, pb.verse_count) == ("Church Bible", "CB", 66)


def test_a_zip_with_a_damaged_book_is_a_plain_message():
    raw = bytearray(_zip({"01GEN.usfm": b"\\id GEN\n\\c 1\n\\v 1 In the beginning God created the heaven and the earth."}))
    at = raw.index(b"In the beginning")
    raw[at:at + 4] = b"XXXX"                                         # the check number of the file no longer fits
    with pytest.raises(BibleError, match="damaged"):
        usfm.parse_zip(bytes(raw))


def test_a_saved_copy_in_another_form_is_a_plain_message(tmp_path):
    lib = Library(tmp_path)
    code = lib.save(full(), "file", "").code
    path = next(tmp_path.rglob(f"{code}.json"))
    for doc in ({"books": [1, 2]}, {"books": {"1": 5}}, {"books": {}, "book_names": [1]}, {"books": {}, "usx": {"GEN": 5}}):
        path.write_text(json.dumps(doc), encoding="utf-8")
        with pytest.raises(BibleError, match="could not be read"):
            lib.load(code)


def test_a_broken_character_in_a_book_name_does_not_stop_the_saving(tmp_path):
    pb = full()
    pb.book_names[1] = ("Genesis\ud83d", "Gen", "Gn")
    lib = Library(tmp_path)
    code = lib.save(pb, "file", "").code
    assert Library(tmp_path).load(code).book_names[1][0] == "Genesis"


def test_live_presenter_language_codes():
    assert [export_lp.lang2(c) for c in ("eng", "en", "RUS", "ger", "GER", "dut", "chi", "kaz", "jav", "bos")] == \
        ["en", "en", "ru", "de", "de", "nl", "zh", "kk", "jv", "bs"]
    assert export_lp.lang2("rum") == "ro"                            # was "ru": Romanian marked as Russian
    assert export_lp.lang2("xyz") == "" and export_lp.lang2("") == ""    # not known: left empty, never a wrong language


def test_library_has_no_numbering_setter_nobody_calls():
    assert not hasattr(Library, "set_numbering")


def test_the_command_to_build_the_original_tool_packs_both_data_files():
    cmd = (ROOT / "pyinstallercmd").read_text(encoding="utf-8")
    assert "Resources/metadata.xml" in cmd and "Resources/available_bibles.json" in cmd


# ---- the original command-line tool: ProPresenter's list -------------------------------------------------

@pytest.fixture
def cli(monkeypatch, tmp_path):
    for mod in ("click", "tqdm", "prompt_toolkit"):
        pytest.importorskip(mod)
    monkeypatch.chdir(ROOT)                                          # it looks for Resources/ in the current folder
    monkeypatch.syspath_prepend(str(ROOT))
    import bible_import
    folder = tmp_path / "PD" / "RenewedVision" / "ProPresenter" / "Bibles"
    folder.mkdir(parents=True)
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "PD"))
    # on a Mac or Linux the folder name is written with backslashes: point the tool at the test folder
    real_join = bible_import.os.path.join

    def join(a, *rest):
        if rest and "RenewedVision" in str(rest[0]):
            return str(folder)
        return real_join(a, *rest)
    monkeypatch.setattr(bible_import.os.path, "join", join)
    free = json.loads((ROOT / "Resources" / "available_bibles.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(bible_import, "prompt", lambda *a, **k: free[0]["displayAbbreviation"])
    made = tmp_path / "made"
    wh.export_pp.write_files(full("Mijn Bijbel", "MB"), made, abbreviation="MB")
    return bible_import, folder, made, free[0]["internalAbbreviation"]


@pytest.mark.parametrize("text", [
    'InstalledBiblesNew=["a|BB|Basis [2021] Bijbel|1","b|KJV|King James|1"];\n',        # a ] inside a name
    '﻿InstalledBiblesNew=["a|BB|BasisBijbel|1","b|KJV|King James|1"];\r\n',        # a mark at the start, Windows lines
    '\nInstalledBiblesNew= ["a|BB|BasisBijbel|1",\n "b|KJV|King James|1"];\n',          # blank line, spaces, two lines
])
def test_cli_keeps_every_bible_already_in_the_list(cli, text):
    bible_import, folder, made, code = cli
    pref = folder / "BibleData.proPref"
    pref.write_bytes(text.encode("utf-8"))
    bible_import.overwrite_free_bible(str(made))
    new = pref.read_bytes().decode("utf-8")
    values = [v for _l, v in wh.export_pp.parse_installed(new)[2]]
    assert [v.split("|")[1] for v in values] == ["BB", "KJV", code] and values[-1].split("|")[2] == "Mijn Bijbel"
    assert new.startswith(text[:text.index("[")])                                   # the start of the file is as it was
    assert (folder / "BibleData.proPref.old").read_bytes() == text.encode("utf-8")  # the old list is kept
    assert not list(folder.glob("*.part"))


def test_cli_leaves_a_list_it_cannot_read_alone(cli):
    bible_import, folder, made, _code = cli
    pref = folder / "BibleData.proPref"
    for bad in (b'SomethingElse=["a|BB|x|1"];', b'InstalledBiblesNew=["a|BB|x|1",', b"\xff\xfe not utf-8 \xff"):
        pref.write_bytes(bad)
        with pytest.raises(SystemExit, match="nothing was changed"):
            bible_import.overwrite_free_bible(str(made))
        assert pref.read_bytes() == bad and made.exists()            # the list and the made Bible are untouched
        assert sorted(p.name for p in folder.iterdir()) == ["BibleData.proPref"]


def test_cli_says_so_when_propresenters_list_is_not_there(cli):
    bible_import, folder, made, _code = cli
    with pytest.raises(SystemExit, match="was not found"):
        bible_import.overwrite_free_bible(str(made))
    assert made.exists() and list(folder.iterdir()) == []


# ---- the Windows helper ------------------------------------------------------------------------------

def test_undo_tells_which_folders_it_could_not_delete(tmp_path, monkeypatch):
    folder, p = W.make_ready(tmp_path, 2)
    done = wh.install(p, running=lambda: False)
    real = shutil.rmtree
    monkeypatch.setattr(shutil, "rmtree", lambda path, *a, **k: None if Path(path) == done.folders[0] else real(path, *a, **k))
    left = wh.undo(done, running=lambda: False)
    assert left == [done.folders[0]]
    assert (folder / "BibleData.proPref").read_text(encoding="utf-8") == W.LIST      # the list is clean either way
    monkeypatch.setattr(shutil, "rmtree", real)


def test_undo_without_a_list_file_says_so_plainly(tmp_path):
    folder, p = W.make_ready(tmp_path, 1)
    done = wh.install(p, running=lambda: False)
    (folder / "BibleData.proPref").unlink()
    with pytest.raises(BibleError, match="was not found"):
        wh.undo(done, running=lambda: False)


def test_a_folder_left_by_a_failed_try_does_not_block_the_next_try(tmp_path, monkeypatch):
    folder, p = W.make_ready(tmp_path, 2)
    real_copy, real_rm = shutil.copytree, shutil.rmtree
    state = {"fail": True}

    def copy(src, dst, *a, **k):
        if Path(dst).parent == folder and Path(dst).name == p.folders[1].name and state["fail"]:
            raise PermissionError("denied")
        return real_copy(src, dst, *a, **k)

    def rm(path, *a, **k):                       # a virus scanner holds the first folder: it cannot be removed now
        if Path(path).parent == folder and state["fail"]:
            return None
        return real_rm(path, *a, **k)
    monkeypatch.setattr(shutil, "copytree", copy)
    monkeypatch.setattr(shutil, "rmtree", rm)
    with pytest.raises(BibleError):
        wh.install(p, running=lambda: False)
    assert (folder / p.folders[0].name).exists() and p.tried == {p.folders[0].name}
    with pytest.raises(BibleError, match="earlier try"):          # still held: said plainly, with the folder's name
        wh.install(p, running=lambda: False)
    state["fail"] = False                                          # the scanner let go
    done = wh.install(p, running=lambda: False)
    assert len(done.ids) == 2 and all(f.exists() for f in done.folders)


def test_what_was_put_in_propresenter_is_remembered_for_undo(tmp_path):
    folder, p = W.make_ready(tmp_path, 2)
    record = tmp_path / "app" / "put-in-propresenter.json"
    assert wh.remembered(record, folder) == []
    done = wh.install(p, running=lambda: False)
    wh.remember(record, done, p.names)
    (again, names), = wh.remembered(record, folder)                 # as a new start of the app would read it
    assert again.ids == done.ids and names == p.names and again.backup.name == "BibleData.proPref.old"
    assert wh.remembered(record, tmp_path / "other") == []          # another ProPresenter folder: not ours to undo
    assert wh.names_in_list(folder) >= set(p.names)
    assert wh.undo(again, running=lambda: False) == []
    assert (folder / "BibleData.proPref").read_text(encoding="utf-8") == W.LIST
    assert wh.remembered(record, folder) == []                      # no longer in the list: nothing to undo
    wh.forget(record, done.ids)
    assert json.loads(record.read_text(encoding="utf-8")) == {"runs": []}


def test_a_damaged_note_of_what_was_put_in_is_ignored(tmp_path):
    folder, _p = W.make_ready(tmp_path, 1)
    record = tmp_path / "put-in-propresenter.json"
    for bad in ("", "[]", '{"runs": [5, {"ids": "x"}, {"ids": ["../../x"], "folder": "%s"}]}' % str(folder).replace("\\", "/")):
        record.write_text(bad, encoding="utf-8")
        assert wh.remembered(record, folder) == []
    assert wh.remembered(None, folder) == [] and wh.names_in_list(None) == set()
