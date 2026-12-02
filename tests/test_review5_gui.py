"""The rest of the fourth review, in the window."""

import json
import threading
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QLabel

from lpbibles import export_lp, export_pp, netutil
from lpbibles.catalog import Language
from lpbibles.library import Library
from lpbibles.model import Entry
from lpbibles.ui.helper_dialog import HelperDialog
from lpbibles.ui.main_window import BC_NOTE, BIBLECOM_FAIL

import test_gui as G
import test_helper_dialog as H
from test_gui import add, app, finished, make, pump, win            # noqa: F401  (app and win are fixtures)


# ---- the list file ---------------------------------------------------------------------------------------

def with_a_file_bible(app, tmp_path):
    """A first run of the app in which a Bible from a file and a downloaded one were put in the list."""
    path = tmp_path / "data" / "list.json"
    w = make(app, tmp_path, list_path=path)
    w.import_files([export_lp.write(G.bible("Church Bible", "CB"), tmp_path / "cb.json")])
    assert pump(app, lambda: bool(w.items))
    add(w, "getbible:kjv")
    w.close()
    assert len(json.loads(path.read_text(encoding="utf-8"))["items"]) == 2
    return path


def test_a_bible_from_a_file_comes_back_when_the_list_file_was_damaged(app, tmp_path):
    path = with_a_file_bible(app, tmp_path)
    path.write_text("", encoding="utf-8")                            # a power cut while it was written
    w = make(app, tmp_path, list_path=path)
    assert [(i.short, i.note, i.status) for i in w.items] == [("CB", "from a file", "saved")]
    assert (tmp_path / "data" / "list.json.bad").exists()            # what was there is kept, not written over
    w._go_clicked()
    assert finished(app, w) and (tmp_path / "out" / "CB.rvbible").exists()         # and it can be exported again
    w.close()


def test_a_list_file_that_could_not_be_opened_is_not_written_over(app, tmp_path, monkeypatch):
    path = with_a_file_bible(app, tmp_path)
    before = path.read_text(encoding="utf-8")
    real = Path.read_text

    def held(self, *a, **k):
        if self == path:
            raise PermissionError("held by a sync program")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", held)
    w = make(app, tmp_path, list_path=path)
    monkeypatch.setattr(Path, "read_text", real)
    assert [i.short for i in w.items] == ["CB"]                      # the Bible from a file is found in the saved copies
    w._refresh_panel()
    assert path.read_text(encoding="utf-8") == before                # the list with KJV in it is still on the disk
    w.close()
    assert path.read_text(encoding="utf-8") == before
    w2 = make(app, tmp_path, list_path=path)                         # next start, the file opens again: nothing was lost
    assert sorted(i.short for i in w2.items) == ["CB", "KJV"]
    add(w2, "getbible:web")                                          # and a real change is saved as always
    assert len(json.loads(path.read_text(encoding="utf-8"))["items"]) == 3
    w2.close()


def test_a_change_after_an_unreadable_list_is_saved(app, tmp_path, monkeypatch):
    path = with_a_file_bible(app, tmp_path)
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError()) if self == path else real(self, *a, **k))
    w = make(app, tmp_path, list_path=path)
    monkeypatch.setattr(Path, "read_text", real)
    add(w, "getbible:web")
    assert sorted(d["short"] for d in json.loads(path.read_text(encoding="utf-8"))["items"]) == ["CB", "WEB"]
    w.close()


# ---- from a file ---------------------------------------------------------------------------------------------

def test_two_bibles_chosen_together_give_a_plain_message_and_nothing_is_added(app, win, tmp_path):
    a = export_lp.write(G.bible("Alpha Bible", "AB"), tmp_path / "alpha.json")
    other = G.bible("Beta Bible", "BB")
    for b in other.verses.values():
        for c in b.values():
            for v in c:
                c[v] = "Other words."
    b = export_lp.write(other, tmp_path / "beta.json")
    win.tab_buttons["file"].click()
    win.import_files([a, b])
    assert pump(app, lambda: "different Bible" in win.file_message.text())
    assert win.items == [] and win.library.all() == []


# ---- messages and lists from Bible.com --------------------------------------------------------------------------

def test_a_late_list_answer_does_not_replace_the_message_of_another_tab(app, win, tmp_path):
    release = threading.Event()
    real = win.backend.bc_languages
    win.backend.bc_languages = lambda cancel: (release.wait(10), real(cancel))[1]
    win.tab_buttons["biblecom"].click()
    win.tab_buttons["file"].click()
    win.import_files([export_lp.write(G.bible("Church Bible", "CB"), tmp_path / "cb.json")])
    assert pump(app, lambda: "added to the list" in win.file_message.text())
    release.set()
    assert pump(app, lambda: win.bc_loaded)
    pump(app, timeout=0.6)                                           # (and the list of the one language, after its pause)
    assert win.file_message.text() == "✓ Church Bible added to the list"
    win.tab_buttons["biblecom"].click()                              # the lists are there when the tab is opened
    assert pump(app, lambda: "biblecom:1" in win.rows)


def test_a_failed_list_on_another_tab_is_not_shown_there_and_is_asked_again(app, tmp_path):
    w = make(app, tmp_path)
    w.backend.bc_fail = True
    w.tab_buttons["biblecom"].click()
    w.tab_buttons["free"].click()
    assert pump(app, lambda: "load-bc-langs" not in w.runner.events)
    pump(app, timeout=0.1)
    assert w.message.text() != BIBLECOM_FAIL
    w.backend.bc_fail = False
    w.tab_buttons["biblecom"].click()
    assert pump(app, lambda: w.bc_loaded)
    w.close()


def test_a_language_whose_list_failed_is_asked_again_by_clicking_it(app, win):
    calls = []

    def flaky(tag, english, cancel):
        calls.append(tag)
        if len(calls) == 1:
            raise netutil.NetworkError("The server answered 503.")
        return [Entry(key="biblecom:1", source="biblecom", name="Nieuwe Bijbelvertaling 2021", short="NBV21", language=english,
                      lang_code="nl", licensed=True, ref={"id": 1})], False
    win.backend.bc_versions = flaky
    win.tab_buttons["biblecom"].click()
    assert pump(app, lambda: win.message.text().startswith(BIBLECOM_FAIL))
    assert "Click the language to try again" in win.message.text() and not win.rows
    win.langs.itemClicked.emit(win.langs.item(0))                    # a click on the language that is chosen already
    assert pump(app, lambda: "biblecom:1" in win.rows) and calls == ["nld", "nld"]
    assert win.message.text() == BC_NOTE
    win.langs.itemClicked.emit(win.langs.item(0))                    # loaded: another click asks for nothing
    pump(app, timeout=0.5)
    assert calls == ["nld", "nld"]


def test_typing_in_the_language_search_does_not_change_the_chosen_language(app, win):
    asked = []
    real = win.backend.bc_versions
    win.backend.bc_versions = lambda tag, english, cancel: (asked.append(tag), real(tag, english, cancel))[1]
    win.backend.bc_languages = lambda cancel: ([Language(n, n, None, t) for n, t in (
        ("Danish", "dan"), ("Duala", "dua"), ("Dutch", "nld"), ("English", "eng"))], False)
    win.tab_buttons["biblecom"].click()
    assert pump(app, lambda: win.bc_loaded)
    assert pump(app, lambda: asked == ["eng"])                       # the first of the list is chosen at the start
    for text in ("d", "du", "dut"):                                  # Danish and Duala come first on the way to "dut"
        win.lang_search.setText(text)
        assert win.selected["biblecom"] == "English"
    pump(app, timeout=0.6)
    assert asked == ["eng"]
    win.langs.setCurrentRow(0)                                       # the person picks Dutch from what is left
    assert win.selected["biblecom"] == "Dutch" and pump(app, lambda: asked == ["eng", "nld"])
    win.lang_search.setText("")
    assert win.selected["biblecom"] == "Dutch" and win.langs.currentItem().data(0x0100).english == "Dutch"


# ---- Mac --------------------------------------------------------------------------------------------------------

def test_mac_folder_that_needs_an_administrator_is_a_plain_message(app, tmp_path, monkeypatch):
    w = make(app, tmp_path, platform="mac")
    target = tmp_path / "Library" / "RVBibles"
    target.mkdir(parents=True)
    monkeypatch.setattr(export_pp, "mac_bible_folder", lambda *a, **k: target)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))

    def refuse(src, folder):
        raise PermissionError("needs an administrator")
    monkeypatch.setattr(export_pp, "copy_without_overwriting", refuse)
    add(w, "getbible:kjv")
    w._go_clicked()
    assert finished(app, w)
    item = w._item("getbible:kjv")
    assert item.status == "failed" and "Save files" in item.note
    assert not (tmp_path / "home").exists()                          # no other folder was made without asking
    w.close()


# ---- Get ready for ProPresenter: the words --------------------------------------------------------------------------

def test_the_steps_name_the_copy_that_is_free_and_the_folder_that_is_used(app, tmp_path):
    folder = H.pp_folder(tmp_path)
    (folder / "BibleData.proPref.old").write_text("an earlier copy", encoding="utf-8")
    d = HelperDialog(None, [H.bible("King James Version", "KJV")], tmp_path / "My USB" / "Ready", folder, lambda: False)
    words = " ".join(l.text() for l in d.findChildren(QLabel))
    assert "Documents folder" not in words and str(tmp_path / "My USB" / "Ready") in words
    d.make_ready()
    words = " ".join(l.text() for l in d.findChildren(QLabel) if not l.isHidden())
    assert "BibleData.proPref.old-2" in words                        # renaming to .old would hit the earlier copy
    assert "BibleData.proPref.old&nbsp;" not in words
