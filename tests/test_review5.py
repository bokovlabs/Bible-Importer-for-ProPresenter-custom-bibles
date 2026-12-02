"""The rest of the fourth review: Bibles that were mixed or lost text, the list file, and smaller things."""

import json
import sys
from pathlib import Path

import pytest
import requests

from lpbibles import export_lp, export_pp, importers, netutil, usfm
from lpbibles import windows_helper as wh
from lpbibles.library import Library
from lpbibles.model import BibleError, ParsedBible, clean_text, safe_file_stem
from lpbibles.ui import listfile

ROOT = Path(__file__).resolve().parent.parent


def full(name="Test Bible", short="TB", word="Book"):
    pb = ParsedBible(name=name, short=short, language="English", lang_code="eng")
    for b in range(1, 67):
        pb.add(b, 1, 1, f"{word} {b}.")
    return pb


# ---- several files at once ---------------------------------------------------------------------------

def test_two_different_bibles_chosen_together_are_refused(tmp_path):
    a = export_lp.write(full("Alpha Bible", "AB", "Alpha"), tmp_path / "alpha.json")
    b = export_lp.write(full("Beta Bible", "BB", "Beta"), tmp_path / "beta.json")
    with pytest.raises(BibleError, match="beta.json looks like a different Bible than alpha.json"):
        importers.read_files([a, b])


def test_the_same_file_twice_does_not_double_the_text(tmp_path):
    a = export_lp.write(full("Alpha Bible", "AB", "Alpha"), tmp_path / "alpha.json")
    pb = importers.read_files([a, a])
    assert pb.verses[1][1][1] == "Alpha 1." and pb.verse_count == 66


def test_one_bible_in_a_file_for_each_book_is_put_together_and_named_after_its_folder(tmp_path):
    folder = tmp_path / "eng-web"
    folder.mkdir()
    from lpbibles.books import BOOKS
    files = []
    for n in range(1, 28):                                           # a New Testament, one USFM file per book
        code = BOOKS[39 + n - 1][0] if isinstance(BOOKS[39 + n - 1][0], str) else ""
        f = folder / f"{39 + n:02d}-{code}eng-web.usfm"
        f.write_text(f"\\id {code}\n\\c 1\n\\v 1 Verse of book {39 + n}.", encoding="utf-8")
        files.append(f)
    pb = importers.read_files(files)
    assert pb.book_count == 27 and pb.verses[40][1][1] == "Verse of book 40."
    assert pb.name == "eng-web" and pb.short == "ENGWEB"


# ---- verse text that was lost ---------------------------------------------------------------------------

def osis(inner: str) -> bytes:
    return (f'<osis><osisText><div type="book" osisID="Gen"><chapter osisID="Gen.1">{inner}</chapter>'
            f'<chapter osisID="Gen.2">Intro words<verse osisID="Gen.2.1">Two one.</verse></chapter></div></osisText></osis>').encode()


def test_text_after_a_comment_inside_a_verse_is_kept():
    v = importers.parse_osis(osis('<verse osisID="Gen.1.1">In the <!-- c -->beginning <?pi x?>God <note>n<!-- c -->ot</note>made</verse>'))
    assert v.verses[1][1][1] == "In the beginning God made"
    usfx = (b'<usfx><book id="GEN"><c id="1"/><p><v id="1"/>In the <!-- c -->beginning<ve/></p></book></usfx>')
    assert importers.parse_usfx(usfx).verses[1][1][1] == "In the beginning"
    usx = b'<usx><book code="GEN"/><chapter number="1"/><para style="p"><verse number="1"/>In the <!-- c -->beginning</para></usx>'
    assert importers.parse_usx(usx).verses[1][1][1] == "In the beginning"


def test_names_like_nbsp_and_mdash_become_their_characters():
    z = (b'<XMLBIBLE><BIBLEBOOK bnumber="1"><CHAPTER cnumber="1"><VERS vnumber="1">foo&nbsp;bar &mdash; baz &unknownname;x</VERS>'
         b'</CHAPTER></BIBLEBOOK></XMLBIBLE>')
    assert importers.parse_zefania(z).verses[1][1][1] == "foo bar — baz x"
    v = importers.parse_osis(osis('<verse osisID="Gen.1.1">beginning&nbsp;God &amp; man</verse>'))
    assert v.verses[1][1][1] == "beginning God & man"


def test_osis_parts_of_a_verse_and_verses_marked_only_at_their_start():
    v = importers.parse_osis(osis('<verse osisID="Gen.1.2!a">part a</verse> <verse osisID="Gen.1.2!b">part b</verse>'
                                  '<verse osisID="Gen.1.8"/>Eight.<verse osisID="Gen.1.9"/>Nine.')).verses
    assert v[1][1] == {2: "part a part b", 8: "Eight.", 9: "Nine."}
    assert v[1][2] == {1: "Two one."}                               # the words before a chapter's first verse join nothing


def test_zefania_verse_numbers_like_3_4_and_2a():
    z = (b'<XMLBIBLE><BIBLEBOOK bnumber="1"><CHAPTER cnumber="1"><VERS vnumber="3-4">three</VERS><VERS vnumber="7a">seven</VERS>'
         b'<VERS>by place</VERS></CHAPTER></BIBLEBOOK></XMLBIBLE>')
    # (they used to get the number of their place in the chapter: 1 and 2)
    assert importers.parse_zefania(z).verses[1][1] == {3: "three by place", 7: "seven"}


def test_usx_acrostic_headings_and_picture_captions_are_not_verse_text():
    usx = (b'<usx><book code="PSA"/><chapter number="119"/><para style="q1"><verse number="8"/>I will keep your statutes.</para>'
           b'<para style="qa">BETH</para><para style="q1"><verse number="9"/>How can a young man<figure file="x.jpg">A caption</figure>'
           b' keep his way pure?</para></usx>')
    assert importers.parse_usx(usx).verses[19][119] == {8: "I will keep your statutes.", 9: "How can a young man keep his way pure?"}


def test_usfm_keeps_the_words_of_a_verse():
    pb = ParsedBible()
    usfm.parse_book("\\id PSA\n\\c 119\n"
                    "\\v 1 Blessed are \\zcustom those\\zcustom* whose\n\\q2 ways \\ph are blameless\n"
                    "\\v 8 I will keep your statutes.\n\\qa BETH\n\\q1\n"
                    "\\v 9 How \\liv1 can\\liv1* a young~man // keep \\rq Ps 1:1\\rq* his way\n\\po pure?\n\\qd For the director.", pb)
    assert pb.verses[19][119] == {
        1: "Blessed are those whose ways are blameless",
        8: "I will keep your statutes.",                             # not "… statutes. BETH"
        9: "How can a young man keep his way pure? For the director."}


def test_words_in_angle_brackets_stay_and_tags_go():
    assert clean_text("darkness <was upon> the face") == "darkness <was upon> the face"
    assert clean_text("And God said, <Let there be> light") == "And God said, <Let there be> light"
    assert clean_text("<I> am, said <a> voice") == "<I> am, said <a> voice"
    assert clean_text("if a<b and c>d") == "if a<b and c>d"
    assert clean_text("The Lord <is> my shepherd") == "The Lord <is> my shepherd"
    # real markup still goes
    assert clean_text("x <i>it</i> <I>IT</I> y") == "x it IT y"
    assert clean_text('see <a href="x">here</a> and <font color="red">red</font>') == "see here and red"
    assert clean_text("one<br>two<br/>three<p>four") == "one two three four"
    assert clean_text("<WH430>God <add>was</add>") == "God was"


# ---- the list file ---------------------------------------------------------------------------------------

def test_a_damaged_list_file_is_set_aside_not_lost(tmp_path):
    lib = Library(tmp_path / "data")
    path = tmp_path / "list.json"
    for bad in ("", "{broken", '{"items": 5}', "[]"):
        path.write_text(bad, encoding="utf-8")
        problems = []
        assert listfile.load_list(path, lib, problems) == [] and problems == ["damaged"]
        assert not path.exists() and (tmp_path / "list.json.bad").read_text(encoding="utf-8") == bad
    assert listfile.load_list(path, lib, problems := []) == [] and problems == []          # no file: a first start


def test_a_list_file_that_cannot_be_opened_is_reported(tmp_path, monkeypatch):
    lib = Library(tmp_path / "data")
    path = tmp_path / "list.json"
    path.write_text('{"items": []}', encoding="utf-8")
    real = Path.read_text

    def held(self, *a, **k):
        if self == path:
            raise PermissionError("held by another program")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", held)
    problems = []
    assert listfile.load_list(path, lib, problems) == [] and problems == ["unreadable"]
    assert path.exists() and not (tmp_path / "list.json.bad").exists()


def test_saving_the_list_leaves_no_temporary_file(tmp_path):
    lib = Library(tmp_path / "data")
    saved = lib.save(full(), "file", "")
    path = tmp_path / "list.json"
    listfile.save_list(path, [listfile.from_file_item(saved)])
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["list.json"]
    (item,) = listfile.load_list(path, lib)
    assert item.key == f"file:{saved.code}" and item.note == "from a file" and item.entry is None


# ---- network -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("error, offline, text", [
    (requests.exceptions.ConnectionError("HTTPSConnectionPool: Max retries exceeded (Caused by NameResolutionError('Failed to resolve'))"),
     True, "No internet connection."),
    (requests.exceptions.ConnectionError("Failed to establish a new connection: [Errno 101] Network is unreachable"), True,
     "No internet connection."),
    (requests.exceptions.SSLError("certificate verify failed"), False, "A safe connection to the server could not be made."),
    (requests.exceptions.ProxyError("Cannot connect to proxy"), False, "A safe connection to the server could not be made."),
    (requests.exceptions.ConnectionError("('Connection aborted.', ConnectionResetError(104, 'Connection reset by peer'))"), False,
     "The connection to the server was lost."),
])
def test_only_a_missing_network_is_called_no_internet(monkeypatch, error, offline, text):
    def fail(url, **kw):
        raise error
    monkeypatch.setattr(requests, "get", fail)
    for call in (lambda: netutil.get("https://example.invalid/x", retries=1), lambda: netutil.download("https://example.invalid/x")):
        with pytest.raises(netutil.NetworkError) as e:
            call()
        assert e.value.offline is offline and str(e.value) == text


def test_bible_com_tries_page_by_page_when_the_zip_server_refuses_the_connection(monkeypatch):
    import test_biblecom as T
    from lpbibles import biblecom
    monkeypatch.setattr("lpbibles.model.MIN_BOOKS", 1)
    T.fake_site(monkeypatch, {"JHN.1": T.page(T._chapter(1), "JHN.2"), "JHN.2": T.page(T._chapter(2), None)})
    monkeypatch.setattr(biblecom, "fetch_metadata", lambda i, c=None: dict(T.META, offline={"url": "//cdn.invalid/nbv.zip"}))

    def refused(url, **kw):
        raise requests.exceptions.SSLError("certificate verify failed")
    monkeypatch.setattr(requests, "get", refused)                    # only the zip goes through requests here
    assert sorted(biblecom.download(T.ENTRY, pause=0).verses[43]) == [1, 2]


# ---- names, ProPresenter folders, the helper ------------------------------------------------------------------

def test_long_names_in_other_alphabets_fit_in_a_file_name(tmp_path):
    name = "聖經新譯本" * 20                                          # 100 letters, 300 bytes
    stem = safe_file_stem(name)
    assert 0 < len(stem.encode("utf-8")) <= 180 and name.startswith(stem)
    assert safe_file_stem("Короткое имя") == "Короткое имя"
    made = export_pp.write_rvbible(full(name, name), tmp_path / f"{stem}.rvbible")
    assert made.exists()
    assert export_pp.copy_without_overwriting(made, tmp_path / "out").exists()
    assert export_pp.copy_without_overwriting(made, tmp_path / "out").name.endswith("(2).rvbible")


def test_the_name_of_the_next_copy_of_propresenters_list(tmp_path):
    assert wh.next_backup_name(None) == "BibleData.proPref.old"
    assert wh.next_backup_name(tmp_path) == "BibleData.proPref.old"
    (tmp_path / "BibleData.proPref.old").write_text("x")
    assert wh.next_backup_name(tmp_path) == "BibleData.proPref.old-2"
    (tmp_path / "BibleData.proPref.old-2").write_text("x")
    assert wh.next_backup_name(tmp_path) == "BibleData.proPref.old-3"


def test_the_question_whether_propresenter_is_open_does_not_take_long(monkeypatch):
    import subprocess
    seen = {}

    def run(cmd, **kw):
        seen.update(kw)
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", run)
    assert wh.is_propresenter_running() is None and seen["timeout"] <= 5


# ---- the original command-line tool ------------------------------------------------------------------------------

@pytest.fixture
def tool(monkeypatch):
    for mod in ("click", "tqdm", "prompt_toolkit"):
        pytest.importorskip(mod)
    monkeypatch.syspath_prepend(str(ROOT))
    import bible_import
    return bible_import


def test_cli_requests_have_a_time_limit(tool, monkeypatch):
    seen = []
    monkeypatch.setattr(tool, "_requests_get", lambda url, **kw: seen.append(kw) or "answer")
    assert tool.get("https://example.invalid/x", headers={"a": "b"}) == "answer"
    assert seen[0]["timeout"] and seen[0]["headers"] == {"a": "b"}
    tool.get("https://example.invalid/x", timeout=3)
    assert seen[1]["timeout"] == 3


def test_cli_finds_its_data_files_from_any_folder(tool, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert Path(tool.resource_path("available_bibles.json")).is_file()
    assert Path(tool.resource_path("metadata.xml")).is_file()


def test_cli_ctrl_c_stops_the_download_at_once(tool, monkeypatch, tmp_path):
    calls = []

    def get(url, **kw):
        calls.append(url)
        if len(calls) > 1:
            raise KeyboardInterrupt
        return type("R", (), {"text": '<html><script id="__NEXT_DATA__">{"buildId": "B"}</script></html>'})()
    monkeypatch.setattr(tool, "get", get)
    monkeypatch.setattr(tool.time, "sleep", lambda s: pytest.fail("it waited to try again after Ctrl+C"))
    with pytest.raises(KeyboardInterrupt):
        tool.download_bible_chapters(str(tmp_path), 1, "X", {"books": [{"chapters": [{"usfm": "GEN.1"}]}]})
    assert len(calls) == 2


def test_cli_makes_the_mac_folder_when_there_is_none(tool, monkeypatch, tmp_path):
    monkeypatch.setattr(tool.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(tool.os.path, "expanduser", lambda p: str(tmp_path / "home") if p == "~" else p)
    real_exists = tool.os.path.exists
    monkeypatch.setattr(tool.os.path, "exists", lambda p: False if "RVBibles" in str(p) and "home" not in str(p) else real_exists(p))
    src = tmp_path / "KJV.rvbible"
    src.write_bytes(b"abc")
    tool.move_rvbible_propresenter_folder(str(src))
    assert (tmp_path / "home" / "Library" / "Application Support" / "RenewedVision" / "RVBibles" / "v2" / "KJV.rvbible").read_bytes() == b"abc"


# ---- the self-test of the app ----------------------------------------------------------------------------------

def test_the_self_test_finds_the_bundled_files_from_the_source(monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.syspath_prepend(str(ROOT))
    import bible_gui
    assert all(Path(bible_gui.bundled_path(f)).exists() for f in bible_gui.BUNDLED)
    backend = bible_gui.SelfTestBackend(Path("unused"))
    assert backend.load_free(None).entries == [] and backend.bc_languages(None) == ([], False)
