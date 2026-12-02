"""The Bible Importer window: find Bibles, build a list, export it (layout from design/*.html)."""

from __future__ import annotations

import html
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QLocale, QSettings, QStandardPaths, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)

from .. import catalog, export_lp, export_pp, importers
from ..model import safe_file_stem
from ..backend import Backend
from ..catalog import Language
from ..library import Library, default_numbering
from ..model import BibleError, Entry, ParsedBible
from ..netutil import Cancelled, NetworkError
from . import theme
from .dialogs import ExplainDialog
from .helper_dialog import HelperDialog
from .. import windows_helper
from .listfile import from_file_item, load_list, save_list
from .widgets import (BibleRow, DropArea, LanguageList, ListItem, ListItemRow, Segmented, fmt_eta, plural,
                      step_header)
from .workers import Runner

BIBLECOM_FAIL = "Bible.com did not answer. Try again later, or import a file."
OFFLINE_STALE = "⚠ Could not reach the list. Showing the saved list."
BC_NOTE = "Bible.com can change without notice. If a download fails, import a file instead."


def system_language_name() -> str:
    return QLocale.languageToString(QLocale.system().language())


MAX_ROWS = 150          # more rows than this make the window freeze for seconds
CANCEL_GRACE = 2000     # ms Cancel waits for a download to stop before the window goes on without it
BC_CHOICE_DELAY = 300   # ms a Bible.com language must stay chosen before its list is asked for


def plain_error(e: Exception) -> str:
    """A problem in words a volunteer can read (a file error is never shown as Python prints it)."""
    if isinstance(e, OSError) and not isinstance(e, (NetworkError, BibleError)):
        if isinstance(e, PermissionError):
            return "The folder does not allow saving files here. Choose another folder."
        if getattr(e, "errno", None) == 28:
            return "The disk is full."
        return "The file could not be saved. Check that the folder is still there, then try again."
    return str(e)


def default_platform() -> str:
    return "mac" if sys.platform == "darwin" else "win"


def safe_name(text: str) -> str:
    """A name that is safe as a file name on Mac and Windows."""
    return safe_file_stem(text)


def human_size(n: int) -> str:
    if n >= 1_000_000:
        return f"{round(n / 1_000_000)} MB"
    return f"{max(1, round(n / 1000))} KB"


def delete_message(name: str, from_file: bool) -> str:
    """What the question before deleting a saved copy says (plain words: what goes, and what stays)."""
    again = ("It came from a file, so it can only come back by choosing the file again." if from_file
             else "You can download it again later.")
    return (f"Delete the saved copy of {name}?\n\n"
            "This only deletes the copy that Bible Importer keeps on this computer. "
            "Files you saved in a folder, and Bibles already added to ProPresenter, stay as they are.\n\n"
            + again)


def hint_html(text: str) -> str:
    return text.replace("<b>", f'<b style="color:{theme.TEXT}">')


class MainWindow(QMainWindow):
    # key, status, note, fraction (-1 = none), library code
    export_event = Signal(int, str, str, str, float, str)        # (first: which export it belongs to)

    def __init__(self, library: Library, backend: Backend, system_language: Optional[str] = None,
                 platform: Optional[str] = None, settings: Optional[QSettings] = None,
                 list_path: Optional[Path] = None):
        super().__init__()
        self.setWindowTitle("Bible Importer")
        self.resize(1200, 760)
        self.setMinimumSize(1000, 640)
        self.library = library
        self.backend = backend
        self.platform = platform or default_platform()          # "mac" or "win" (win: save the files only)
        self._export_started = 0.0
        self._cap_note = False
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._rebuild_rows)
        # Bible.com: the list of a language is asked for when the choice has settled, not for every language the
        # selection passes over (arrow keys, typing in the search)
        self._bc_timer = QTimer(self)
        self._bc_timer.setSingleShot(True)
        self._bc_timer.setInterval(BC_CHOICE_DELAY)
        self._bc_timer.timeout.connect(self._load_bc_choice)
        self._bc_choice: Optional[Language] = None
        self._cancelling = False
        self.settings = settings or QSettings("Bible Importer", "Bible Importer")
        self.system_language = system_language or system_language_name()
        self.runner = Runner()
        self.runner.done.connect(self._job_done)
        self.runner.failed.connect(self._job_failed)
        self.runner.cancelled.connect(self._job_cancelled)
        self.runner.progress.connect(self._job_progress)
        self.export_event.connect(self._on_run_event)
        self._run = 0                           # the number of the export that is shown (an older one is ignored)
        self._run_info: dict = {}

        self.fmt = self.settings.value("format", "pp") if self.settings.value("format", "pp") in ("pp", "lp") else "pp"
        docs = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or str(Path.home())
        self.folder = Path(str(self.settings.value("folder", str(Path(docs) / "Bible Importer"))))

        self.tab = "free"
        self.free_entries: list[Entry] = []
        self.free_langs: list[Language] = []
        self.free_loaded = False
        self.bc_langs: list[Language] = []
        self.bc_entries: dict[str, list[Entry]] = {}
        self.bc_loaded = False
        self.selected: dict[str, Optional[str]] = {"free": None, "biblecom": None}
        self.searches = {"free": "", "biblecom": "", "free_lang": "", "biblecom_lang": ""}
        self.rows: dict[str, BibleRow] = {}
        # "Your list" is remembered between launches when a file is given (the app always gives one)
        self.list_path = Path(list_path) if list_path else None
        problems: list[str] = []
        self.items: list[ListItem] = load_list(self.list_path, library, problems) if self.list_path else []
        if self.list_path:
            # A Bible that came from a file exists only as its saved copy and can only be reached from this list.
            # When the list was lost or damaged (or another window saved its own), it is put back in the list.
            listed = {i.code for i in self.items if i.code}
            self.items += [from_file_item(s) for s in library.all() if s.source == "file" and s.code not in listed]
        # the list file could not be opened just now: it is not written over until the list really changes
        self._list_as_loaded = [i.key for i in self.items] if "unreadable" in problems else None
        self.item_rows: dict[str, ListItemRow] = {}
        self.exporting = False
        self.export_seen: set[str] = set()
        self.export_total = 0
        self.export_mode = ""
        self.last_done: Optional[dict] = None

        self._build()
        self._switch_tab("free")                # (this asks for the list of free Bibles)
        self._refresh_panel()

    # ---- layout --------------------------------------------------------------------------------------

    def _build(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        col = QVBoxLayout(root)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        header = QFrame()
        header.setObjectName("header")
        header.setFixedHeight(54)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(18, 0, 18, 0)
        hl.setSpacing(12)
        title = QLabel("Bible Importer")
        title.setObjectName("title")
        sub = QLabel("Get Bibles and save them for ProPresenter or Live Presenter")
        sub.setObjectName("subtitle")
        hl.addWidget(title)
        hl.addWidget(sub)
        hl.addStretch(1)
        col.addWidget(header)

        main = QHBoxLayout()
        main.setSpacing(0)
        col.addLayout(main, 1)

        find = QWidget()
        fv = QVBoxLayout(find)
        fv.setContentsMargins(0, 0, 0, 0)
        fv.setSpacing(0)
        main.addWidget(find, 1)

        tabs = QFrame()
        tabs.setObjectName("tabs")
        tabs.setFixedHeight(44)
        tl = QHBoxLayout(tabs)
        tl.setContentsMargins(18, 0, 18, 0)
        tl.setSpacing(22)
        self.tab_buttons: dict[str, QPushButton] = {}
        for key, text in (("free", "Free Bibles"), ("biblecom", "Bible.com"), ("file", "From a file")):
            b = QPushButton(text)
            b.setObjectName("tab")
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=key: self._switch_tab(k))
            tl.addWidget(b, 0, Qt.AlignBottom)
            self.tab_buttons[key] = b
        tl.addStretch(1)
        s1, _ = step_header("1", "FIND BIBLES")
        s1.setFixedHeight(32)
        tl.addWidget(s1, 0, Qt.AlignVCenter)
        fv.addWidget(tabs)

        self.amber = QFrame()
        self.amber.setObjectName("amber")
        al = QHBoxLayout(self.amber)
        al.setContentsMargins(18, 7, 18, 7)
        al.addWidget(QLabel("⚠  These Bibles are copyrighted. Add one only if your church has the right to use it."))
        al.addStretch(1)
        fv.addWidget(self.amber)

        # --- browse (Free Bibles, Bible.com)
        self.browse = QWidget()
        bl = QHBoxLayout(self.browse)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        left = QFrame()
        left.setObjectName("lc")
        left.setFixedWidth(210)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 10, 0, 10)
        ll.setSpacing(8)
        self.lang_search = QLineEdit()
        self.lang_search.setObjectName("field")
        self.lang_search.setPlaceholderText("⌕  Search languages")
        self.lang_search.setClearButtonEnabled(True)
        self.lang_search.textChanged.connect(self._language_search_changed)
        sw = QHBoxLayout()
        sw.setContentsMargins(12, 0, 12, 0)
        sw.addWidget(self.lang_search)
        ll.addLayout(sw)
        self.langs = LanguageList()
        self.langs.chosen.connect(self._language_chosen)
        self.langs.clicked_again.connect(self._language_clicked)
        ll.addWidget(self.langs, 1)
        bl.addWidget(left)

        right = QFrame()
        right.setObjectName("rc")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 10, 14, 0)
        rl.setSpacing(8)
        self.bible_search = QLineEdit()
        self.bible_search.setObjectName("field")
        self.bible_search.setPlaceholderText("⌕  Search Bibles")
        self.bible_search.setClearButtonEnabled(True)
        self.bible_search.textChanged.connect(self._bible_search_changed)
        rl.addWidget(self.bible_search)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("scrollbody")
        sb = QVBoxLayout(body)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(0)
        self.list_frame = QFrame()
        self.list_frame.setObjectName("lst")
        self.list_layout = QVBoxLayout(self.list_frame)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(0)
        sb.addWidget(self.list_frame)
        self.message = QLabel("")
        self.message.setTextFormat(Qt.PlainText)
        self.message.setObjectName("message")
        self.message.setWordWrap(True)
        self.message.setContentsMargins(2, 8, 2, 0)
        sb.addWidget(self.message)
        sb.addStretch(1)
        self.scroll.setWidget(body)
        rl.addWidget(self.scroll, 1)
        bl.addWidget(right, 1)
        fv.addWidget(self.browse, 1)

        # --- from a file
        self.file_page = QWidget()
        fpl = QVBoxLayout(self.file_page)
        fpl.setContentsMargins(14, 14, 14, 14)
        self.drop = DropArea()
        self.drop.choose_clicked.connect(self._choose_file)
        self.drop.files_dropped.connect(self.import_files)
        fpl.addWidget(self.drop, 1)
        self.file_message = QLabel("")
        self.file_message.setTextFormat(Qt.PlainText)
        self.file_message.setObjectName("message")
        self.file_message.setWordWrap(True)
        fpl.addWidget(self.file_message)
        fv.addWidget(self.file_page, 1)

        # --- right panel: your list + export
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setFixedWidth(400)
        pv = QVBoxLayout(panel)
        pv.setContentsMargins(16, 14, 16, 14)
        pv.setSpacing(12)
        s2, self.count_label = step_header("2", "YOUR LIST")
        pv.addWidget(s2)
        self.items_scroll = QScrollArea()
        self.items_scroll.setWidgetResizable(True)
        self.items_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        ib = QWidget()
        ib.setObjectName("scrollbody")
        ibl = QVBoxLayout(ib)
        ibl.setContentsMargins(0, 0, 0, 0)
        ibl.setSpacing(12)
        self.items_frame = QFrame()
        self.items_frame.setObjectName("items")
        self.items_layout = QVBoxLayout(self.items_frame)
        self.items_layout.setContentsMargins(0, 0, 0, 0)
        self.items_layout.setSpacing(0)
        ibl.addWidget(self.items_frame)
        self.done_box = QFrame()
        self.done_box.setObjectName("done")
        dl = QVBoxLayout(self.done_box)
        dl.setContentsMargins(14, 12, 14, 12)
        dl.setSpacing(4)
        self.done_head = QLabel("")
        self.done_head.setTextFormat(Qt.PlainText)
        self.done_head.setObjectName("donehead")
        self.done_text = QLabel("")
        self.done_text.setObjectName("donetext")
        self.done_text.setWordWrap(True)
        self.done_text.setTextFormat(Qt.RichText)
        dl.addWidget(self.done_head)
        dl.addWidget(self.done_text)
        self.done_buttons = QHBoxLayout()
        self.done_buttons.setSpacing(8)
        self.done_buttons.setContentsMargins(0, 8, 0, 0)
        dl.addLayout(self.done_buttons)
        ibl.addWidget(self.done_box)
        ibl.addStretch(1)
        self.items_scroll.setWidget(ib)
        pv.addWidget(self.items_scroll, 1)
        self.cleanup_btn = QPushButton("")
        self.cleanup_btn.setObjectName("cleanup")
        self.cleanup_btn.setCursor(Qt.PointingHandCursor)
        self.cleanup_btn.setToolTip("Deletes every saved copy that Bible Importer keeps on this computer. "
                                    "Files you saved in a folder, and Bibles added to ProPresenter, are not touched.")
        self.cleanup_btn.clicked.connect(self.delete_all_saved)
        pv.addWidget(self.cleanup_btn, 0, Qt.AlignRight)

        s3, _ = step_header("3", "EXPORT FOR")
        pv.addWidget(s3)
        self.seg = Segmented([("pp", "ProPresenter"), ("lp", "Live Presenter")])
        self.seg.set_value(self.fmt)
        self.seg.changed.connect(self._format_changed)
        pv.addWidget(self.seg)
        self.hint1 = QLabel("")
        self.hint1.setObjectName("hint")
        self.hint1.setWordWrap(True)
        self.hint1.setTextFormat(Qt.RichText)
        self.hint2 = QLabel("")
        self.hint2.setObjectName("hint")
        self.hint2.setWordWrap(True)
        self.hint2.setTextFormat(Qt.RichText)
        pv.addWidget(self.hint1)
        pv.addWidget(self.hint2)
        self.dest_row = QWidget()
        dr = QHBoxLayout(self.dest_row)
        dr.setContentsMargins(0, 0, 0, 0)
        dr.setSpacing(8)
        self.path_label = QLabel("")
        self.path_label.setTextFormat(Qt.PlainText)
        self.path_label.setObjectName("pathbox")
        self.choose_btn = QPushButton("Choose…")
        self.choose_btn.setObjectName("btn")
        self.choose_btn.clicked.connect(self._choose_folder)
        dr.addWidget(self.path_label, 1)
        dr.addWidget(self.choose_btn)
        pv.addWidget(self.dest_row)
        self.help_row = QWidget()
        hv = QVBoxLayout(self.help_row)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(8)
        hr = QHBoxLayout()
        hr.setContentsMargins(0, 0, 0, 0)
        hr.setSpacing(8)
        self.qmark = QPushButton("?")
        self.qmark.setObjectName("qmark")
        self.qmark.setFixedSize(22, 22)
        self.qmark.setCursor(Qt.PointingHandCursor)
        self.qmark.setAccessibleName("How to add the files to ProPresenter on Windows")
        self.qmark.clicked.connect(self._explain)
        link = QPushButton("How do I add them to ProPresenter on Windows?")
        link.setObjectName("helplink")
        link.setCursor(Qt.PointingHandCursor)
        link.clicked.connect(self._explain)
        self.helper_btn = QPushButton("Get ready for ProPresenter…")
        self.helper_btn.setObjectName("btn")
        self.helper_btn.setCursor(Qt.PointingHandCursor)
        self.helper_btn.clicked.connect(self._open_helper)
        hr.addWidget(self.qmark)
        hr.addWidget(link, 1)
        hv.addLayout(hr)
        hv.addWidget(self.helper_btn)
        pv.addWidget(self.help_row)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.go = QPushButton("")
        self.go.setObjectName("go")
        self.go.setCursor(Qt.PointingHandCursor)
        self.go.clicked.connect(self._go_clicked)
        self.save_btn = QPushButton("Save files…")
        self.save_btn.setObjectName("go2")
        self.save_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.clicked.connect(self._save_files_clicked)
        buttons.addWidget(self.go, 1)
        buttons.addWidget(self.save_btn)
        pv.addLayout(buttons)
        main.addWidget(panel)

    # ---- small helpers -------------------------------------------------------------------------------

    def set_message(self, text: str, kind: str = "ok") -> None:
        for label in (self.message, self.file_message):
            label.setStyleSheet(f"color: {theme.MESSAGE_COLORS.get(kind, theme.DIM)};")
            label.setText(text)

    @staticmethod
    def _clear(layout) -> None:
        """Takes every widget out of a layout at once (deleteLater alone leaves them visible for a moment)."""
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _entries_by_key(self) -> dict[str, Entry]:
        out = {e.key: e for e in self.free_entries}
        for lst in self.bc_entries.values():
            out.update({e.key: e for e in lst})
        return out

    def _item(self, key: str) -> Optional[ListItem]:
        return next((i for i in self.items if i.key == key), None)

    # ---- tabs, languages, search ---------------------------------------------------------------------

    def _switch_tab(self, key: str) -> None:
        self.tab = key
        self.tab_buttons[key].setChecked(True)
        self.amber.setVisible(key == "biblecom")
        self.browse.setVisible(key != "file")
        self.file_page.setVisible(key == "file")
        if key == "file":
            self._search_timer.stop()           # a search typed just before: there is no list of Bibles on this tab
            return
        self.lang_search.blockSignals(True)
        self.bible_search.blockSignals(True)
        self.lang_search.setText(self.searches[key + "_lang"])
        self.bible_search.setText(self.searches[key])
        self.lang_search.blockSignals(False)
        self.bible_search.blockSignals(False)
        if key == "free" and not self.free_loaded and "load-free" not in self.runner.events:
            self.set_message("Loading the list…", "dim")
            self.runner.start("load-free", lambda cancel, progress: self.backend.load_free(cancel))
        if key == "biblecom" and not self.bc_loaded and "load-bc-langs" not in self.runner.events:
            self.set_message("Loading the list…", "dim")
            self.runner.start("load-bc-langs", lambda cancel, progress: self.backend.bc_languages(cancel))
        self._fill_languages()

    def _current_languages(self) -> list[Language]:
        langs = self.free_langs if self.tab == "free" else self.bc_langs
        t = self.searches[self.tab + "_lang"].strip().lower()
        if t:
            langs = [l for l in langs if t in l.native.lower() or t in l.english.lower()]
        return langs

    def _fill_languages(self) -> None:
        self.langs.set_languages(self._current_languages(), select=self.selected[self.tab])
        if not self._current_languages():
            self._rebuild_rows()

    def _language_search_changed(self, text: str) -> None:
        self.searches[self.tab + "_lang"] = text
        self._fill_languages()

    def _bible_search_changed(self, text: str) -> None:
        self.searches[self.tab] = text
        self._search_timer.start()              # rebuild when the typing pauses, not on every letter

    def _language_chosen(self, lang: Language) -> None:
        self.selected[self.tab] = lang.english
        if self.tab == "biblecom" and lang.tag not in self.bc_entries:
            self._bc_choice = lang
            self._bc_timer.start()
        self._rebuild_rows()

    def _language_clicked(self, lang: Language) -> None:
        """A click on the language that is chosen already: its list is asked for again when it did not arrive."""
        if self.tab == "biblecom" and lang.tag not in self.bc_entries and f"load-bc:{lang.tag}" not in self.runner.events:
            self.selected["biblecom"] = lang.english
            self._bc_choice = lang
            self._bc_timer.start()

    def _load_bc_choice(self) -> None:
        lang = self._bc_choice
        if lang is None or self.tab != "biblecom" or self.selected["biblecom"] != lang.english or lang.tag in self.bc_entries:
            return
        key = f"load-bc:{lang.tag}"
        self.runner.cancel_matching("load-bc:", keep=key)      # the lists of languages passed over are not needed
        if key not in self.runner.events:
            self.set_message("Loading the list…", "dim")
            self.runner.start(key, lambda cancel, progress, l=lang: self.backend.bc_versions(l.tag, l.english, cancel))

    # ---- the Bibles of the chosen language -----------------------------------------------------------

    def _visible_entries(self) -> list[Entry]:
        text = self.searches[self.tab]
        if self.tab == "free":
            if text.strip():
                return catalog.search_all(self.free_entries, text)
            return catalog.for_language(self.free_entries, self.selected["free"] or "", "")
        lang = next((l for l in self.bc_langs if l.english == self.selected["biblecom"]), None)
        if lang is None:
            return []
        t = text.strip().lower()
        # Bible.com's own order (the most used first) is kept
        return [e for e in self.bc_entries.get(lang.tag, []) if not t or t in e.name.lower() or t in e.short.lower()]

    def _rebuild_rows(self) -> None:
        if self.tab == "file":
            return
        self._clear(self.list_layout)
        self.rows.clear()
        entries = self._visible_entries()
        if len(entries) > MAX_ROWS:
            self.set_message(f"Showing the first {MAX_ROWS} of {len(entries)} Bibles. Type more letters to narrow it down.", "dim")
            self._cap_note = True
            entries = entries[:MAX_ROWS]
        elif self._cap_note:
            self._cap_note = False
            self.set_message("", "dim")
        for i, e in enumerate(entries):
            row = BibleRow(e, last=(i == len(entries) - 1), in_list=self._item(e.key) is not None,
                           saved=self.library.is_installed(e.key))
            row.add_clicked.connect(self.add_to_list)
            self.rows[e.key] = row
            self.list_layout.addWidget(row)
        self.list_frame.setVisible(bool(entries))

    # ---- your list -----------------------------------------------------------------------------------

    def add_to_list(self, entry: Entry) -> None:
        if self._item(entry.key) is not None:
            return
        self._reset_done(keep_finished=True)
        saved = self.library.is_installed(entry.key)
        item = ListItem(key=entry.key, entry=entry, short=entry.short, name=entry.name,
                        status="saved" if saved else "waiting", note="saved on this computer" if saved else "",
                        numbering=default_numbering(entry.language, entry.lang_code, entry.name),
                        code=next((i.code for i in self.library.all() if i.source_key == entry.key), ""))
        self.items.append(item)
        row = self.rows.get(entry.key)
        if row:
            row.set_in_list(True)
        self._refresh_panel()

    def remove_from_list(self, key: str) -> None:
        if self.exporting:
            return
        item = self._item(key)
        if item is None:
            return
        if item.entry is None and item.code and self.library.get(item.code) is not None:
            # a Bible from a file lives only as its saved copy: taking it out of the list deletes that copy (after asking)
            self.delete_saved(key)
            return
        self._reset_done(keep_finished=True)
        self.items.remove(item)
        row = self.rows.get(key)
        if row:
            row.set_in_list(False)
        self._refresh_panel()

    def _confirm_delete(self, item: ListItem, from_file: bool) -> bool:
        text = delete_message(item.name, from_file)
        box = QMessageBox(QMessageBox.Question, "Delete saved copy", text, QMessageBox.NoButton, self)
        yes = box.addButton("Delete", QMessageBox.DestructiveRole)
        box.setDefaultButton(box.addButton("Keep it", QMessageBox.RejectRole))
        box.exec()
        return box.clickedButton() is yes

    def delete_saved(self, key: str) -> None:
        """Deletes the saved copy of a Bible from this computer (the files already exported are not touched)."""
        if self.exporting:
            return
        item = self._item(key)
        if item is None or not item.code or self.library.get(item.code) is None:
            return
        from_file = item.entry is None
        if not self._confirm_delete(item, from_file):
            return
        try:
            self.library.remove(item.code)
        except OSError:
            self.set_message(f"{item.short} could not be deleted (the file is in use). Try again in a moment.", "error")
            return
        if from_file:
            self.items.remove(item)           # nothing left to download: it leaves the list
        else:
            item.code = ""
            item.status = "waiting"
            item.note = ""
            item.fraction = None
        self.last_done = None
        self.set_message(f"{item.short} deleted from this computer", "dim")
        self._refresh_panel()
        self._finish_rows()

    def _confirm_delete_all(self, count: int, size: str) -> bool:
        text = (f"Delete all saved Bibles?\n\n{count} {'Bible' if count == 1 else 'Bibles'} saved by Bible Importer ({size}) "
                "will be deleted from this computer. Files you saved in a folder, and Bibles already added to "
                "ProPresenter, stay as they are.\n\nBibles you downloaded can be downloaded again. Bibles that came "
                "from a file can only come back by choosing the file again.")
        box = QMessageBox(QMessageBox.Question, "Delete all saved Bibles", text, QMessageBox.NoButton, self)
        yes = box.addButton("Delete all", QMessageBox.DestructiveRole)
        box.setDefaultButton(box.addButton("Keep them", QMessageBox.RejectRole))
        box.exec()
        return box.clickedButton() is yes

    def delete_all_saved(self) -> None:
        """The cleanup: deletes every saved copy (also those of Bibles that are no longer in the list)."""
        if self.exporting:
            return
        n = len(self.library.all())
        if not n or not self._confirm_delete_all(n, human_size(self.library.disk_size())):
            return
        stuck = 0
        for saved in self.library.all():
            try:
                self.library.remove(saved.code)
            except OSError:
                stuck += 1                        # in use for a moment (a virus scanner): it stays, the others go
        for item in list(self.items):
            if item.code and self.library.get(item.code) is not None:
                continue                          # could not be deleted: it is still saved
            if item.entry is None:
                self.items.remove(item)           # from a file: nothing left to download
            else:
                item.code = ""
                item.status = "waiting"
                item.note = ""
                item.fraction = None
        self.last_done = None
        if stuck:
            self.set_message(f"{plural(stuck, 'saved Bible', 'saved Bibles')} could not be deleted (in use). Try again in a moment.", "error")
        else:
            self.set_message(f"{plural(n, 'saved Bible', 'saved Bibles')} deleted from this computer", "dim")
        self._refresh_panel()
        self._finish_rows()

    def _numbering_changed(self, key: str, value: str) -> None:
        item = self._item(key)
        if item:
            item.numbering = value
            self._save_list()

    def _rest(self, item: ListItem) -> None:
        """Puts a Bible back to how it looks when nothing is happening: saved on this computer, or waiting."""
        saved = bool(item.code and self.library.get(item.code)) or self.library.is_installed(item.key)
        item.status = "saved" if saved else "waiting"
        item.note = ("from a file" if item.entry is None else "saved on this computer") if saved else ""
        item.fraction = None

    def _reset_done(self, keep_finished: bool = False) -> None:
        """Something changed: the old 'done' marks and the done box no longer describe the list.
        keep_finished: a Bible was only added or removed, so the ones already exported stay marked as exported
        (exporting them again would put a second copy "(2)" in ProPresenter).
        (Not while an export is running: its marks are still being made.)"""
        if self.exporting:
            return
        for i in self.items:
            if i.status == "failed" or (i.status == "done" and not keep_finished):
                self._rest(i)
        self.last_done = None

    def _refresh_panel(self) -> None:
        existing = {i.key for i in self.items}
        for key in list(self.item_rows):
            if key not in existing:
                w = self.item_rows.pop(key)
                self.items_layout.removeWidget(w)
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for i, item in enumerate(self.items):
            row = self.item_rows.get(item.key)
            if row is None:
                row = ListItemRow(item)
                row.remove_clicked.connect(self.remove_from_list)
                row.delete_clicked.connect(self.delete_saved)
                row.numbering_changed.connect(self._numbering_changed)
                self.item_rows[item.key] = row
                self.items_layout.addWidget(row)
            row.setProperty("last", i == len(self.items) - 1)
            row.style().unpolish(row)
            row.style().polish(row)
            row.apply(item, show_picker=(self.fmt == "lp" and not self.exporting), can_remove=not self.exporting,
                      can_delete=not self.exporting)
        self.items_frame.setVisible(bool(self.items))
        pending = [i for i in self.items if i.status != "done"]
        if not self.exporting:
            self.count_label.setText(plural(len(self.items)) if self.items else "")
        self._refresh_export_block(len(pending))
        self._refresh_done_box()
        self._refresh_cleanup()
        if not self.exporting:
            self._save_list()

    def _refresh_cleanup(self) -> None:
        n = len(self.library.all())
        self.cleanup_btn.setVisible(n > 0)
        if n:
            self.cleanup_btn.setText(f"Delete all saved Bibles ({n} · {human_size(self.library.disk_size())})…")
        self.cleanup_btn.setEnabled(not self.exporting)

    def _save_list(self) -> None:
        if self.list_path is None:
            return
        if self._list_as_loaded is not None:
            if [i.key for i in self.items] == self._list_as_loaded:
                return
            self._list_as_loaded = None
        try:
            save_list(self.list_path, self.items)
        except OSError:
            pass          # the list is a convenience; never stop the app for it

    # ---- the export block ----------------------------------------------------------------------------

    def _format_changed(self, fmt: str) -> None:
        if self.exporting or fmt == self.fmt:
            self.seg.set_value(self.fmt)
            return
        self.fmt = fmt
        self.settings.setValue("format", fmt)
        self._reset_done()
        self._refresh_panel()

    def _refresh_export_block(self, pending: int) -> None:
        pp = self.fmt == "pp"
        mac_install = pp and self.platform == "mac"
        win_pp = pp and self.platform != "mac"
        self.seg.set_enabled(not self.exporting)
        if mac_install:
            self.hint1.setText(hint_html(
                "One <b>.rvbible</b> file for each Bible. <b>Add to ProPresenter</b> puts them where ProPresenter looks for "
                "Bibles, so you do not have to do anything by hand. ProPresenter usually shows them by itself; if not, "
                "close and reopen it."))
            self.hint2.setText(hint_html("Or use <b>Save files…</b> to keep the files in a folder you choose."))
        elif pp:
            self.hint1.setText(hint_html("One <b>.rvbible</b> file for each Bible, saved in a folder."))
            self.hint2.setText("")
        else:
            self.hint1.setText(hint_html("One <b>.json</b> file for each Bible. In Live Presenter use <b>Import a file</b>."))
            self.hint2.setText("")
        self.hint2.setVisible(bool(self.hint2.text()))
        self.dest_row.setVisible(not mac_install)
        self.path_label.setText("📁 " + str(self.folder))
        self.path_label.setToolTip(str(self.folder))
        self.choose_btn.setEnabled(not self.exporting)
        self.help_row.setVisible(win_pp)
        self.save_btn.setVisible(mac_install)
        total = len(self.items)
        n = pending if pending else total
        if self.exporting:
            self.go.setText("Cancelling…" if self._cancelling else "Cancel")
            self.go.setObjectName("go2")
            self.go.setEnabled(not self._cancelling)
            self.save_btn.setEnabled(False)
        else:
            if mac_install:
                label = f"Add {plural(n)} to ProPresenter" if total else "Add to ProPresenter"
            else:
                label = f"Export {plural(n)}" if total else "Export"
            self.go.setText(label)
            self.go.setObjectName("go")
            self.go.setEnabled(pending > 0)
            self.save_btn.setEnabled(total > 0)         # Save files… asks for a folder: also after adding to ProPresenter
        self.go.style().unpolish(self.go)
        self.go.style().polish(self.go)

    def _choose_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose a folder for the files", str(self.folder.parent if not self.folder.exists() else self.folder))
        if d:
            if Path(d) != self.folder:
                self._reset_done()              # another folder: everything in the list can be exported there
            self.folder = Path(d)
            self.settings.setValue("folder", d)
            self._refresh_panel()

    def _explain(self) -> None:
        ExplainDialog(self).exec()

    def _open_helper(self) -> None:
        """Windows: helps put the Bibles in the list into ProPresenter (see helper_dialog.py)."""
        bibles: list[ParsedBible] = []
        for it in self.items:
            if not it.code:
                continue
            try:
                bibles.append(self.library.load(it.code))
            except BibleError:
                pass
        if not bibles:
            self.set_message("Add the Bibles to the list and export them first: then they can be made ready.", "warn")
            return
        ready = export_pp.unique_path(self.folder, "Ready for ProPresenter", "")
        record = self.list_path.parent / "put-in-propresenter.json" if self.list_path else None
        HelperDialog(self, bibles, ready, windows_helper.find_bibles_folder(), record=record).exec()

    # ---- starting an export --------------------------------------------------------------------------

    def _go_clicked(self) -> None:
        if self.exporting:
            if time.monotonic() - self._export_started < 1.0:
                return                          # the second click of a double click: not meant as Cancel
            self.runner.cancel(f"export:{self._run}")
            self._cancelling = True
            self.go.setEnabled(False)
            self.go.setText("Cancelling…")
            # A download that waits for a server that does not answer cannot be stopped at once. The window does
            # not wait for it: after a moment the export counts as cancelled and what comes in later is ignored.
            QTimer.singleShot(CANCEL_GRACE, lambda run=self._run: self._give_up_waiting(run))
            return
        if self.fmt == "pp" and self.platform == "mac":
            self.start_export("install")
        else:
            self.start_export("files")

    def _give_up_waiting(self, run: int) -> None:
        if not self.exporting or run != self._run or not self._cancelling:
            return
        info = self._run_info
        self._run += 1                          # whatever the stopped export still sends is for an older number
        self._export_finished({"ok": dict(info.get("ok", {})), "failed": dict(info.get("failed", {})),
                               "mode": info.get("mode", "files"), "dest": info.get("dest", ""),
                               "fmt": info.get("fmt", self.fmt), "cancelled": True})

    def _retry_clicked(self) -> None:
        """Retry the failed ones the same way the first try went (a folder you chose stays that folder)."""
        d = self.last_done
        if self.exporting or not d:
            return
        if d["mode"] == "files":
            self.start_export("files", Path(d["dest"]))
        else:
            self.start_export("install")

    def _ask_to_create_mac_folder(self) -> bool:
        """Mac: ProPresenter's Bibles folder is not there. It may not be installed: ask before making a folder."""
        folder = export_pp.mac_bible_folder()
        if folder.exists():
            return True
        box = QMessageBox(QMessageBox.Question, "ProPresenter's Bibles folder not found",
                          "Is ProPresenter installed?\n\nNo Bibles folder was found. ProPresenter looks for it here:\n"
                          f"{folder}\n\nDo you want me to create one?", QMessageBox.NoButton, self)
        yes = box.addButton("Create the folder", QMessageBox.AcceptRole)
        no = box.addButton("No, cancel", QMessageBox.RejectRole)
        box.setDefaultButton(no)
        box.setMinimumWidth(520)
        box.exec()
        if box.clickedButton() is yes:
            return True
        self.set_message("Nothing was added. Use Save files… to keep the files in a folder instead.", "dim")
        return False

    def _save_files_clicked(self) -> None:
        """Mac, ProPresenter: save the files in a folder you choose instead of adding them."""
        if self.exporting:
            return
        d = QFileDialog.getExistingDirectory(self, "Choose a folder for the files", str(self.folder.parent if not self.folder.exists() else self.folder))
        if not d:
            return
        self.folder = Path(d)
        self.settings.setValue("folder", d)
        self._reset_done()                      # the folder was just chosen for these files: every Bible in the list goes there
        self.start_export("files")

    def start_export(self, mode: str, folder: Optional[Path] = None) -> None:
        """mode: "install" (Mac: into ProPresenter's folder) or "files" (into the chosen folder)."""
        if self.exporting:
            return
        todo = [i for i in self.items if i.status != "done"]
        if not todo:
            return
        if mode == "install" and not self._ask_to_create_mac_folder():
            return
        self._export_started = time.monotonic()
        dest = Path(folder or self.folder)
        if mode == "files":
            try:
                dest.mkdir(parents=True, exist_ok=True)
                probe = dest / ".bible-importer-test"
                probe.write_text("", encoding="utf-8")
                probe.unlink()
            except OSError as e:
                QMessageBox.warning(self, "Cannot save here", f"The files cannot be saved in\n{dest}\n\n{e}")
                return
        self.last_done = None
        self.exporting = True
        self._cancelling = False
        self._run += 1
        run = self._run
        self._run_info = {"ok": {}, "failed": {}, "mode": mode, "dest": str(dest), "fmt": self.fmt}
        self.export_mode = mode
        self.export_seen = set()
        self.export_total = len(todo)
        fmt = self.fmt
        for i in todo:
            i.status = "waiting" if not self.library.is_installed(i.key) else "saved"
            i.note = ""
            i.fraction = None
        self.count_label.setText(f"Exporting 0 of {self.export_total}…")
        self._refresh_panel()
        jobs = [{"key": i.key, "entry": i.entry, "short": i.short, "name": i.name, "numbering": i.numbering,
                 "code": i.code} for i in todo]
        self.runner.start(f"export:{run}", lambda cancel, progress: self._export_worker(cancel, jobs, mode, dest, fmt, run),
                          always_done=True)

    # ---- the export itself (runs in a background thread) -----------------------------------------------

    def _export_worker(self, cancel, jobs: list[dict], mode: str, dest: Path, fmt: str, run: int = 0) -> dict:
        def emit(key: str, status: str, note: str = "", fraction: Optional[float] = None, code: str = "") -> None:
            self.export_event.emit(run, key, status, note, -1.0 if fraction is None else float(fraction), code)
        ok: dict[str, str] = {}
        failed: dict[str, str] = {}
        stopped = False                 # True only when Cancel really stopped it before the end
        for job in jobs:
            key, entry = job["key"], job["entry"]
            code = job["code"]
            try:
                if cancel.is_set():
                    raise Cancelled()
                if not (code and self.library.get(code)) and entry is not None:
                    # saved meanwhile (by an export that was cancelled while it waited for the server): use that copy
                    code = next((i.code for i in self.library.all() if i.source_key == key), code)
                if code and self.library.get(code):
                    pb = self.library.load(code)
                    emit(key, "busy", "Packaging…", None, code)
                elif entry is None:
                    raise BibleError("The saved copy of this Bible is gone. Choose the file again (From a file).")
                else:
                    emit(key, "busy", "Downloading…", 0.0, "")

                    def progress(done: int, total: int, eta=None, e=entry, k=key) -> None:
                        frac = (done / total) if total > 0 else None
                        if e.source == "biblecom":
                            text = f"Downloading chapter by chapter… {done:,} of {total:,}"
                            if eta is not None:
                                text += f" · {fmt_eta(eta)}"
                        else:
                            text = f"Downloading… {int(frac * 100)}%" if frac is not None else "Downloading…"
                        emit(k, "busy", text, frac, "")
                    pb = self.backend.download(entry, cancel, progress)
                    saved = self.library.save(pb, entry.source, key)
                    code = saved.code
                    emit(key, "busy", "Packaging…", None, code)
                if cancel.is_set():
                    raise Cancelled()
                where = self._write_one(pb, job, mode, dest, fmt)
                ok[key] = where
                if mode == "files":
                    note = Path(where).name
                else:
                    plain = f"{safe_name(pb.short or pb.name)}.rvbible"
                    note = "added to ProPresenter" if Path(where).name == plain else f"added to ProPresenter as {Path(where).name}"
                emit(key, "done", note, None, code)
            except Cancelled:
                emit(key, "saved" if code and self.library.get(code) else "waiting", "", None, code)
                stopped = True
                break
            except (NetworkError, BibleError, OSError) as e:
                msg = BIBLECOM_FAIL if (entry is not None and entry.source == "biblecom" and isinstance(e, NetworkError)) else plain_error(e)
                failed[key] = msg
                emit(key, "failed", msg, None, code)
            except Exception as e:  # never let the export thread die silently
                msg = f"Something went wrong ({type(e).__name__}: {e})."
                failed[key] = msg
                emit(key, "failed", msg, None, code)
        return {"ok": ok, "failed": failed, "mode": mode, "dest": str(dest), "fmt": fmt, "cancelled": stopped}

    def _write_one(self, pb: ParsedBible, job: dict, mode: str, dest: Path, fmt: str) -> str:
        base = safe_name(pb.short or pb.name)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            if fmt == "lp":
                made = export_lp.write(pb, Path(tmp) / f"{base}.json", job["numbering"])
            else:
                made = export_pp.write_rvbible(pb, Path(tmp) / f"{base}.rvbible")
            # the file is complete before it reaches the real folder, and an existing file is never replaced
            if mode == "install":
                return str(export_pp.install_mac(made))
            return str(export_pp.copy_without_overwriting(made, dest))

    # ---- results coming back --------------------------------------------------------------------------

    def _on_run_event(self, run: int, key: str, status: str, note: str, fraction: float, code: str) -> None:
        if run != self._run or not self.exporting:
            return                              # from an export that was cancelled and is no longer waited for
        if status == "done":
            self._run_info["ok"][key] = note
        elif status == "failed":
            self._run_info["failed"][key] = note
        self._on_export_event(key, status, note, fraction, code)

    def _on_export_event(self, key: str, status: str, note: str, fraction: float, code: str) -> None:
        item = self._item(key)
        if item is None:
            return
        item.status = status
        item.note = note
        item.fraction = None if fraction < 0 else fraction
        if code:
            item.code = code
        if status == "done":
            item.done_text = "Added ✓" if self.export_mode == "install" else "Exported ✓"
        if status == "busy":
            self.export_seen.add(key)
            self.count_label.setText(f"Exporting {len(self.export_seen)} of {self.export_total}…")
        row = self.item_rows.get(key)
        if row:
            row.apply(item, show_picker=False, can_remove=False, can_delete=False)

    def _job_progress(self, key: str, done: int, total: int, eta) -> None:
        pass  # catalog downloads are shown through the export events

    def _job_done(self, key: str, result) -> None:
        self.runner.finished(key)
        if key == "load-free":
            self._free_loaded(result)
        elif key == "load-bc-langs":
            self._bc_langs_loaded(result)
        elif key.startswith("load-bc:"):
            self._bc_versions_loaded(key.split(":", 1)[1], result)
        elif key.startswith("import:"):
            self._imported(result)
        elif key.startswith("export:"):
            if self.exporting and key == f"export:{self._run}":
                self._export_finished(result)

    def _job_failed(self, key: str, message: str, network: bool = False) -> None:
        self.runner.finished(key)
        if key == "load-free":
            if self.tab == "free":              # (on another tab the message would be about the wrong thing;
                self.set_message(message, "error")      # coming back to the tab asks for the list again)
        elif key == "load-bc-langs":
            if self.tab == "biblecom":
                self.set_message(BIBLECOM_FAIL, "error")
        elif key.startswith("load-bc:"):
            if self._bc_showing(key.split(":", 1)[1]):
                self.set_message(BIBLECOM_FAIL + " Click the language to try again.", "error")
        elif key.startswith("import:"):
            self.set_message(message, "error")
        elif key.startswith("export:"):
            if not self.exporting or key != f"export:{self._run}":
                return
            self.exporting = False
            self._cancelling = False
            for i in self.items:
                if i.status == "busy":
                    self._rest(i)
            self.set_message(message, "error")
            self._refresh_panel()

    def _job_cancelled(self, key: str) -> None:
        self.runner.finished(key)
        if key.startswith("export:") and self.exporting and key == f"export:{self._run}":
            self._export_finished({"ok": {}, "failed": {}, "cancelled": True})

    def _export_finished(self, result: dict) -> None:
        """The export ended. After Cancel too: what was finished before it stopped is shown like any other result
        (with its folder and Retry buttons), and an export that had already finished is not called cancelled."""
        self.exporting = False
        self._cancelling = False
        for i in self.items:
            if i.status == "busy":
                self._rest(i)
        if result.get("cancelled") and not result["ok"] and not result["failed"]:
            result = {"cancelled": True}
        self.last_done = result
        self.count_label.setText(plural(len(self.items)) if self.items else "")
        self._finish_rows()
        self._refresh_panel()

    def _finish_rows(self) -> None:
        """Bibles that were downloaded are now saved on this computer: show it in the list of Bibles."""
        if self.tab != "file":
            self._rebuild_rows()

    # ---- the green box -------------------------------------------------------------------------------

    def _refresh_done_box(self) -> None:
        d = self.last_done
        if not d or "mode" not in d:
            self.done_box.setVisible(False)
            if d and d.get("cancelled"):
                self.done_box.setVisible(True)
                self.done_head.setText("Export cancelled")
                self.done_text.setText("The Bibles already finished are kept.")
                self._set_done_buttons([])
            return
        ok, failed = len(d["ok"]), len(d["failed"])
        total = ok + failed
        install = d["mode"] == "install"
        noun = "added to ProPresenter" if install else ("saved" if d["fmt"] == "pp" and self.platform != "mac" else "exported")
        if failed and ok:
            head = f"✓ {ok} of {total} Bibles {noun}"
        elif failed:
            head = f"{plural(failed)} could not be {('added' if install else 'saved')}"
        else:
            head = f"✓ {plural(ok)} {noun}"
        self.done_head.setText(head)
        buttons: list[tuple[str, callable]] = []
        if install:
            text = ("ProPresenter usually shows them by itself.<br>If you do not see them, close and reopen ProPresenter.")
            if ok:
                buttons.append(("Show the files in Finder", self._show_install_folder))
        else:
            folder = d["dest"]
            text = f'Saved in <b style="color:{theme.TEXT}">{html.escape(folder)}</b><br>'
            if d["fmt"] == "lp":
                text += "In Live Presenter, use Import a file and pick them."
            elif self.platform != "mac":
                text += "To use them in ProPresenter you still need to add them: click Get ready for ProPresenter."
            if ok:
                buttons.append(("Open the folder", lambda: self._open_folder(folder)))
            if d["fmt"] == "pp" and self.platform != "mac" and ok:
                buttons.append(("Get ready for ProPresenter…", self._open_helper))
        if failed:
            buttons.append(("Retry the failed one" if failed == 1 else "Retry the failed ones", self._retry_clicked))
        if d.get("cancelled"):
            text = "The export was cancelled before the end. The Bibles already finished are kept.<br>" + text
        self.done_text.setText(text)
        self._set_done_buttons(buttons)
        self.done_box.setVisible(True)

    def _set_done_buttons(self, buttons: list) -> None:
        self._clear(self.done_buttons)
        for text, fn in buttons:
            b = QPushButton(text)
            b.setObjectName("btn")
            b.clicked.connect(lambda _c=False, f=fn: f())
            self.done_buttons.addWidget(b)
        self.done_buttons.addStretch(1)

    def _open_folder(self, folder: str) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _show_install_folder(self) -> None:
        self._open_folder(str(export_pp.mac_bible_folder()))

    # ---- catalogs -------------------------------------------------------------------------------------

    def _free_loaded(self, cat: catalog.FreeCatalog) -> None:
        self.free_entries = cat.entries
        self.free_langs = catalog.languages(cat.entries, self.system_language)
        self.free_loaded = True
        if self.tab == "free":
            self.set_message(OFFLINE_STALE if cat.stale else "", "warn")
            self._fill_languages()

    def _bc_langs_loaded(self, result) -> None:
        langs, stale = result
        first = [self.system_language, "English", "Russian"]
        self.bc_langs = sorted(langs, key=lambda l: (first.index(l.english) if l.english in first else 99, l.english.lower()))
        self.bc_loaded = True
        if self.tab == "biblecom":
            self.set_message(OFFLINE_STALE if stale else BC_NOTE, "warn" if stale else "dim")
            self._fill_languages()

    def _bc_versions_loaded(self, tag: str, result) -> None:
        entries, stale = result
        self.bc_entries[tag] = entries
        for l in self.bc_langs:
            if l.tag == tag:
                l.count = len(entries)
        self.langs.refresh_counts()
        if self._bc_showing(tag):               # an answer for a language no longer shown changes no message
            self.set_message(OFFLINE_STALE if stale else BC_NOTE, "warn" if stale else "dim")
        if self.tab == "biblecom":
            self._rebuild_rows()

    def _bc_showing(self, tag: str) -> bool:
        """True when the Bible.com tab is open on the language with this tag."""
        return self.tab == "biblecom" and any(l.tag == tag and l.english == self.selected["biblecom"] for l in self.bc_langs)

    # ---- from a file ----------------------------------------------------------------------------------

    def _choose_file(self) -> None:
        names, _ = QFileDialog.getOpenFileNames(
            self, "Choose a Bible file", str(Path.home()),
            "Bible files (*.json *.xml *.zefania *.osis *.usx *.usfm *.sfm *.usf *.usfx *.rvbible *.zip);;All files (*)")
        if names:
            self.import_files([Path(n) for n in names])

    def import_files(self, paths: list[Path]) -> None:
        paths = [Path(p) for p in paths]
        if not paths:
            return
        key = f"import:{paths[0].name}"
        if key in self.runner.events:
            return
        self.set_message(f"Reading {paths[0].name}…", "dim")
        self.runner.start(key, lambda cancel, progress, p=paths: importers.read_files(p))

    def _imported(self, pb: ParsedBible) -> None:
        try:
            saved = self.library.save(pb, "file", "")
        except (BibleError, OSError) as e:
            self.set_message(f"Could not read this Bible: {e}", "error")
            return
        key = f"file:{saved.code}"
        if self._item(key) is None:
            self._reset_done(keep_finished=True)
            self.items.append(ListItem(key=key, entry=None, short=saved.short, name=saved.name, status="saved",
                                       note="from a file", numbering=saved.numbering, code=saved.code))
        self.set_message(f"✓ {saved.name} added to the list", "ok")
        self._refresh_panel()

    # ---- closing --------------------------------------------------------------------------------------

    def closeEvent(self, e: QCloseEvent) -> None:
        self._save_list()                       # also when an export was running (the list is not saved during one)
        self.runner.cancel_all()
        # only an export or a file being read is given time to stop tidily; a list still being fetched from a slow
        # server is not waited for (the window would freeze for seconds)
        self.runner.wait(4000)
        super().closeEvent(e)
