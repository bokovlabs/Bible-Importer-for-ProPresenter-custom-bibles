"""Problems found in the fourth review, in the window and in the "Get ready for ProPresenter" window."""

import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QFileDialog, QLabel

from lpbibles import export_lp, export_pp
from lpbibles import windows_helper as wh
from lpbibles.catalog import Language
from lpbibles.model import Entry
from lpbibles.ui.helper_dialog import HelperDialog

import test_gui as G
import test_helper_dialog as H
from test_gui import add, app, finished, make, pump, win            # noqa: F401  (app and win are fixtures)


# ---- lists from the internet ---------------------------------------------------------------------------

def test_the_free_list_is_asked_for_once_at_the_start(app, tmp_path, monkeypatch):
    calls = []
    real = G.Fake.load_free
    monkeypatch.setattr(G.Fake, "load_free", lambda self, cancel: (calls.append(1), real(self, cancel))[1])
    w = make(app, tmp_path)
    pump(app, timeout=0.3)
    assert calls == [1]
    w.close()


def test_only_the_bible_com_language_that_stays_chosen_is_asked_for(app, win):
    asked = []
    real = win.backend.bc_versions
    win.backend.bc_versions = lambda tag, english, cancel: (asked.append(tag), real(tag, english, cancel))[1]
    win.tab_buttons["biblecom"].click()
    assert pump(app, lambda: win.bc_loaded)
    assert pump(app, lambda: asked == ["nld"])                      # the one language of the list, once it settled
    asked.clear()
    win.bc_entries.clear()
    langs = [Language(n, n, None, t) for n, t in (("Danish", "dan"), ("Duala", "dua"), ("Dutch", "nld"), ("German", "deu"))]
    win.bc_langs = langs
    for lang in langs:                                               # the arrow key held down: four languages passed
        win._language_chosen(lang)
    assert asked == []                                               # nothing is asked for while the choice moves
    assert pump(app, lambda: bool(asked))
    pump(app, timeout=0.5)
    assert asked == ["deu"]


def test_a_newer_bible_com_choice_cancels_the_older_one(app, win):
    win.tab_buttons["biblecom"].click()
    assert pump(app, lambda: win.bc_loaded and "nld" in win.bc_entries)
    started, cancelled, release = [], [], threading.Event()

    def slow(tag, english, cancel):
        started.append(tag)
        while not release.is_set() and not cancel.is_set():
            time.sleep(0.005)
        if cancel.is_set():
            cancelled.append(tag)
        return [], False
    win.backend.bc_versions = slow
    a, b = Language("Danish", "Dansk", None, "dan"), Language("German", "Deutsch", None, "deu")
    win.bc_langs = [a, b]
    win._language_chosen(a)
    assert pump(app, lambda: started == ["dan"])
    win._language_chosen(b)
    assert pump(app, lambda: cancelled == ["dan"] and "deu" in started)
    release.set()
    assert pump(app, lambda: "deu" in win.bc_entries and "dan" not in win.bc_entries)


def test_lists_that_do_not_answer_never_keep_an_export_or_a_file_waiting(app, win, tmp_path):
    release = threading.Event()
    for n in range(8):                                               # more list requests than there are threads, all hanging
        win.runner.start(f"load-bc:x{n}", lambda cancel, progress: (release.wait(20), ([], False))[1])
    src = export_lp.write(G.bible("Church Bible", "CB"), tmp_path / "cb.json")
    win.import_files([src])
    assert pump(app, lambda: bool(win.items), timeout=4)             # the file is read at once
    add(win, "getbible:kjv")
    win._go_clicked()
    assert finished(app, win) and (tmp_path / "out" / "KJV.rvbible").exists()
    assert win.runner.active() > 0                                   # the lists are still hanging
    release.set()
    assert pump(app, lambda: win.runner.active() == 0)


def test_closing_does_not_wait_for_a_list_that_does_not_answer(app, tmp_path):
    w = make(app, tmp_path)
    release = threading.Event()
    w.runner.start("load-bc:x", lambda cancel, progress: (release.wait(20), ([], False))[1])
    pump(app, lambda: w.runner.active() > 0)
    t = time.monotonic()
    w.close()
    assert time.monotonic() - t < 1.5
    release.set()
    w.runner.lists.waitForDone(5000)


def test_typing_a_search_and_going_to_from_a_file_is_no_error(app, win):
    win._bible_search_changed("king")
    assert win._search_timer.isActive()
    win.tab_buttons["file"].click()
    assert not win._search_timer.isActive()
    win._rebuild_rows()                                              # (what the timer did 250 ms later: a KeyError)
    win.tab_buttons["free"].click()
    assert pump(app, lambda: bool(win.rows))


# ---- exporting again, cancelling -------------------------------------------------------------------------

def test_after_an_export_another_folder_can_be_exported_to(app, win, tmp_path, monkeypatch):
    add(win, "getbible:kjv")
    win._go_clicked()
    assert finished(app, win) and not win.go.isEnabled()
    other = tmp_path / "usb stick"
    other.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(other))
    win._choose_folder()
    assert win.go.isEnabled() and win.go.text() == "Export 1 Bible"
    win._go_clicked()
    assert finished(app, win) and (other / "KJV.rvbible").exists()
    assert win.backend.downloads == ["getbible:kjv"]                 # from the saved copy: not downloaded again
    # choosing the same folder again changes nothing: the Bible stays marked as exported there
    win._choose_folder()
    assert not win.go.isEnabled() and win.items[0].status == "done"


def test_mac_save_files_still_works_after_adding_to_propresenter(app, tmp_path, monkeypatch):
    w = make(app, tmp_path, platform="mac")
    target = tmp_path / "pp"
    target.mkdir()
    monkeypatch.setattr(export_pp, "mac_bible_folder", lambda *a, **k: target)
    add(w, "getbible:kjv")
    w._go_clicked()
    assert finished(app, w) and (target / "KJV.rvbible").exists()
    assert not w.go.isEnabled()                                      # adding again would make "KJV (2)" in ProPresenter
    assert w.save_btn.isEnabled()                                    # but the hint's "Or use Save files…" must work
    keep = tmp_path / "keep"
    keep.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(keep))
    w._save_files_clicked()
    assert finished(app, w) and (keep / "KJV.rvbible").exists()
    assert sorted(p.name for p in target.iterdir()) == ["KJV.rvbible"]
    w.close()


def test_save_files_is_off_with_an_empty_list(app, tmp_path):
    w = make(app, tmp_path, platform="mac")
    assert not w.save_btn.isEnabled()
    w.close()


def test_an_export_that_had_finished_is_not_called_cancelled(app, win, tmp_path):
    add(win, "getbible:kjv")
    real = win._write_one

    def write_then_cancel(*a, **k):
        where = real(*a, **k)
        win.runner.cancel(f"export:{win._run}")                       # Cancel lands after the last Bible was written
        return where
    win._write_one = write_then_cancel
    win._go_clicked()
    assert finished(app, win)
    assert win.done_head.text() == "✓ 1 Bible saved" and "cancelled" not in win.done_text.text().lower()
    assert win.items[0].status == "done" and (tmp_path / "out" / "KJV.rvbible").exists()
    assert [b.text() for b in win.done_box.findChildren(type(win.go)) if b.text()][:1] == ["Open the folder"]


def test_cancel_keeps_what_was_finished_with_its_buttons(app, win, tmp_path):
    win.backend.slow.add("getbible:slow")
    win.backend.errors["getbible:web"] = G.netutil.NetworkError("No internet connection.", offline=True)
    add(win, "getbible:kjv")
    add(win, "getbible:web")
    add(win, "getbible:slow")
    win._go_clicked()
    assert pump(app, lambda: win._item("getbible:slow").status == "busy")
    win._export_started = 0.0
    win._go_clicked()
    assert pump(app, lambda: not win.exporting)
    assert {i.short: i.status for i in win.items} == {"KJV": "done", "WEB": "failed", "SLOW": "waiting"}
    assert win.done_head.text() == "✓ 1 of 2 Bibles saved" and "cancelled before the end" in win.done_text.text()
    texts = [b.text() for b in win.done_box.findChildren(type(win.go))]
    assert "Open the folder" in texts and "Retry the failed one" in texts
    assert win.go.isEnabled() and win.go.text() == "Export 2 Bibles"


def test_cancelling_stays_shown_and_the_window_does_not_wait_for_a_server(app, win, tmp_path, monkeypatch):
    monkeypatch.setattr("lpbibles.ui.main_window.CANCEL_GRACE", 300)
    release = threading.Event()

    def stuck(entry, cancel, progress):         # a server that does not answer: Cancel is not noticed
        progress(1, 4)
        release.wait(20)
        return G.bible(entry.name, entry.short)
    win.backend.download = stuck
    add(win, "getbible:slow")
    win._go_clicked()
    assert pump(app, lambda: win._item("getbible:slow").status == "busy")
    win._export_started = 0.0
    win._go_clicked()
    assert win.go.text() == "Cancelling…" and not win.go.isEnabled()
    add(win, "getbible:kjv")                                         # the list changes meanwhile: the panel is drawn again
    assert win.go.text() == "Cancelling…" and not win.go.isEnabled()
    assert pump(app, lambda: not win.exporting, timeout=3)           # the window goes on without the download
    assert "cancelled" in win.done_head.text().lower() and win._item("getbible:slow").status == "waiting"
    assert win.go.text() == "Export 2 Bibles" and win.go.isEnabled()
    # the next export works while the old download is still stuck, and what the old one sends later changes nothing
    win.remove_from_list("getbible:slow")
    win.backend.download = lambda entry, cancel, progress: G.bible(entry.name, entry.short)
    win._go_clicked()
    assert finished(app, win) and (tmp_path / "out" / "KJV.rvbible").exists()
    head = win.done_head.text()
    release.set()
    assert pump(app, lambda: win.runner.active() == 0)
    pump(app, timeout=0.2)
    assert win.done_head.text() == head and not win.exporting and [i.status for i in win.items] == ["done"]


# ---- Get ready for ProPresenter ----------------------------------------------------------------------------

def helper(tmp_path, folder, bibles, record=None, name="Ready"):
    return HelperDialog(None, bibles, tmp_path / name, folder, lambda: False, record=record)


def test_a_bible_can_be_left_out(app, tmp_path):
    folder = H.pp_folder(tmp_path)
    d = helper(tmp_path, folder, [H.bible("King James Version", "KJV"), H.bible("Two", "TW")])
    out = d.combos[0].count() - 1
    assert d.combos[0].itemText(out) == "Leave this one out" and d.combos[0].itemData(out) is None
    d.combos[0].setCurrentIndex(out)
    assert d.make_btn.isEnabled() and len(d.chosen_codes()) == 1 and [b.short for b in d.chosen_bibles()] == ["TW"]
    d.combos[1].setCurrentIndex(out)
    assert not d.make_btn.isEnabled() and "left out" in d.choice_error.text()
    d.combos[1].setCurrentIndex(0)
    d.make_ready()
    assert d.prepared.names == ["Two"] and len(d.prepared.folders) == 1


def test_a_bible_already_in_propresenter_is_left_out_and_can_be_undone_later(app, tmp_path, monkeypatch):
    folder = H.pp_folder(tmp_path)
    record = tmp_path / "app" / "put-in-propresenter.json"
    kjv = H.bible("King James Version", "KJV")
    d = helper(tmp_path, folder, [kjv], record)
    d.make_ready()
    H.answer(monkeypatch, "Do it")
    d.do_it()
    assert d.installed is not None and record.exists()
    d.accept()                                                       # Done; ProPresenter is opened, time passes

    # later: another Bible was added to the list and the helper is opened again (as a new start of the app would)
    d2 = helper(tmp_path, folder, [kjv, H.bible("Nieuwe Bijbel", "NB")], record, name="Ready 2")
    assert d2.combos[0].currentData() is None                        # KJV is in ProPresenter already: left out
    assert d2.combos[1].currentData() is not None and d2.make_btn.isEnabled()
    labels = " ".join(l.text() for l in d2.findChildren(QLabel))
    assert "Put in ProPresenter earlier by Bible Importer: King James Version" in labels
    d2.make_ready()
    d2.do_it()
    text = (folder / "BibleData.proPref").read_text(encoding="utf-8")
    assert text.count("King James Version") == 1 and "Nieuwe Bijbel" in text         # not a second King James
    assert len([p for p in folder.iterdir() if p.is_dir()]) == 2
    d2.accept()

    # later again: both can still be taken out, one run at a time, and only ours
    d3 = helper(tmp_path, folder, [kjv], record, name="Ready 3")
    runs = wh.remembered(record, folder)
    assert [names for _i, names in runs] == [["King James Version"], ["Nieuwe Bijbel"]]
    H.answer(monkeypatch, "Undo")
    d3._undo_earlier(runs[0][0], QLabel())
    text = (folder / "BibleData.proPref").read_text(encoding="utf-8")
    assert "King James Version" not in text and "Nieuwe Bijbel" in text and "BasisBijbel" in text
    assert d3.combos[0].currentData() is not None                    # it is out again, so it is offered again
    d3._undo_earlier(wh.remembered(record, folder)[0][0], QLabel())
    assert (folder / "BibleData.proPref").read_text(encoding="utf-8") == H.LIST
    assert [p for p in folder.iterdir() if p.is_dir()] == [] and wh.remembered(record, folder) == []


def test_keep_them_changes_nothing(app, tmp_path, monkeypatch):
    folder = H.pp_folder(tmp_path)
    record = tmp_path / "put-in-propresenter.json"
    d = helper(tmp_path, folder, [H.bible("King James Version", "KJV")], record)
    d.make_ready()
    H.answer(monkeypatch, "Do it")
    d.do_it()
    before = (folder / "BibleData.proPref").read_bytes()
    d2 = helper(tmp_path, folder, [H.bible("King James Version", "KJV")], record, name="Ready 2")
    H.answer(monkeypatch, "Keep them")
    d2._undo_earlier(wh.remembered(record, folder)[0][0], QLabel())
    assert (folder / "BibleData.proPref").read_bytes() == before and len(wh.remembered(record, folder)) == 1


def test_more_bibles_than_free_ones_leaves_the_rest_out(app, tmp_path):
    folder = H.pp_folder(tmp_path)
    d = helper(tmp_path, folder, [H.bible(f"Bible {i}", f"B{i}") for i in range(3)])
    d.free = d.free[:2]
    d._choose_page()
    assert [c.currentData() is None for c in d.combos] == [False, False, True] and d.make_btn.isEnabled()


def test_undo_in_the_same_window_says_which_folder_stayed(app, tmp_path, monkeypatch):
    import shutil
    folder = H.pp_folder(tmp_path)
    d = helper(tmp_path, folder, [H.bible("King James Version", "KJV")])
    d.make_ready()
    H.answer(monkeypatch, "Do it")
    d.do_it()
    stuck = d.installed.folders[0]
    real = shutil.rmtree
    monkeypatch.setattr(shutil, "rmtree", lambda path, *a, **k: None if Path(path) == stuck else real(path, *a, **k))
    H.answer(monkeypatch, "Undo")
    d.undo_it()
    assert d.installed is None and stuck.name in d.auto_msg.text() and "could not be deleted" in d.auto_msg.text()
    assert (folder / "BibleData.proPref").read_text(encoding="utf-8") == H.LIST


def test_the_window_gives_the_helper_its_note_file(app, tmp_path, monkeypatch):
    w = make(app, tmp_path, list_path=tmp_path / "data" / "list.json")
    add(w, "getbible:kjv")
    w._go_clicked()
    assert finished(app, w)
    seen = {}

    class Spy:
        def __init__(self, parent, bibles, ready, folder, record=None):
            seen.update(record=record, names=[b.name for b in bibles])

        def exec(self):
            return 0
    monkeypatch.setattr("lpbibles.ui.main_window.HelperDialog", Spy)
    w._open_helper()
    assert seen["record"] == tmp_path / "data" / "put-in-propresenter.json" and seen["names"] == ["King James Version"]
    w.close()
