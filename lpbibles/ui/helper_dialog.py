"""The "Get ready for ProPresenter (Windows)" window (layout from design/windows-helper/)."""

from __future__ import annotations

import html
import json
import time
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from .. import windows_helper as wh
from ..model import BibleError, ParsedBible
from . import theme

PP_PATH = r"C:\ProgramData\RenewedVision\ProPresenter\Bibles"


def _open(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def _label(text: str = "", name: str = "", rich: bool = False, wrap: bool = True) -> QLabel:
    lab = QLabel(text)
    if name:
        lab.setObjectName(name)
    lab.setTextFormat(Qt.RichText if rich else Qt.PlainText)
    lab.setWordWrap(wrap)
    return lab


def _code(text: str) -> str:
    return (f'<span style="font-family:Consolas,Menlo,monospace;color:{theme.LICENSED};background-color:{theme.FIELD}">'
            f'&nbsp;{html.escape(text)}&nbsp;</span>')


class HelperDialog(QDialog):
    """bibles: the Bibles to put in ProPresenter. ready_dir: where the ready folders are made (must not exist yet).
    record: a file of the app where "Do it for me" notes what it put in, so Undo is still offered next time."""

    def __init__(self, parent, bibles: list[ParsedBible], ready_dir: Path, bibles_folder: Optional[Path],
                 running: Callable[[], Optional[bool]] = wh.is_propresenter_running, record: Optional[Path] = None):
        super().__init__(parent)
        self.setWindowTitle("Get ready for ProPresenter (Windows)")
        self.setModal(True)
        self.resize(860, 640)
        self.bibles = bibles
        self.ready_dir = Path(ready_dir)
        self.bibles_folder = Path(bibles_folder) if bibles_folder else None
        self.running = running
        self.record = Path(record) if record else None
        self.prepared: Optional[wh.Prepared] = None
        self.installed: Optional[wh.Installed] = None
        self.problem = ""
        try:
            self.free = wh.free_bibles(self.bibles_folder)
        except (BibleError, OSError, ValueError) as e:
            # ProPresenter is here but its list cannot be read: do not touch it, make the lines to add by hand instead
            self.problem = str(e) if isinstance(e, BibleError) else "ProPresenter's Bible list could not be read."
            self.bibles_folder = None
            self.free = wh.free_bibles(None)
        self.combos: list[QComboBox] = []

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        head = QFrame()
        head.setObjectName("dlghead")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(20, 12, 16, 12)
        title = QLabel("Get ready for ProPresenter (Windows)")
        title.setObjectName("dlgtitle")
        hl.addWidget(title)
        hl.addStretch(1)
        x = QPushButton("✕")
        x.setObjectName("x")
        x.setFixedSize(26, 26)
        x.setAccessibleName("Close")
        x.clicked.connect(self.reject)
        hl.addWidget(x)
        v.addWidget(head)

        bar = QFrame()
        bar.setObjectName("stepbar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(20, 10, 20, 10)
        bl.setSpacing(8)
        self.pills: list[QLabel] = []
        for text in ("1  Choose", "2  Make ready", "3  Put in ProPresenter"):
            p = QLabel(text)
            p.setObjectName("steppill")
            p.setProperty("state", "idle")
            self.pills.append(p)
            bl.addWidget(p)
        bl.addStretch(1)
        v.addWidget(bar)

        self.body_host = QWidget()
        self.body = QVBoxLayout(self.body_host)
        self.body.setContentsMargins(20, 14, 20, 12)
        self.body.setSpacing(12)
        v.addWidget(self.body_host, 1)

        foot = QFrame()
        foot.setObjectName("dlgfoot")
        self.foot = QHBoxLayout(foot)
        self.foot.setContentsMargins(20, 12, 20, 14)
        self.foot.setSpacing(10)
        v.addWidget(foot)
        self._choose_page()

    # ---- helpers ----------------------------------------------------------------------------------

    def _pills(self, active: int) -> None:
        for i, p in enumerate(self.pills, 1):
            state = "on" if i == active else ("ok" if i < active else "idle")
            p.setProperty("state", state)
            p.setText(("✓  " if state == "ok" else f"{i}  ") + ["Choose", "Make ready", "Put in ProPresenter"][i - 1])
            p.style().unpolish(p)
            p.style().polish(p)

    def _clear(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
            elif item.layout():
                self._clear(item.layout())

    def _button(self, text: str, fn: Callable, name: str = "btn") -> QPushButton:
        b = QPushButton(text)
        b.setObjectName(name)
        b.setCursor(Qt.PointingHandCursor)
        b.setAutoDefault(False)
        b.clicked.connect(lambda _c=False: fn())
        return b

    def _set_footer(self, left: list[QPushButton], right: QPushButton) -> None:
        self._clear(self.foot)
        for b in left:
            self.foot.addWidget(b)
        self.foot.addStretch(1)
        self.foot.addWidget(right)

    def _status_line(self) -> QLabel:
        if self.problem:
            lab = _label(f'<span style="color:{theme.WARN};font-weight:600">● {html.escape(self.problem)} Nothing in ProPresenter will be '
                         f'changed: the app makes the lines to add by hand instead.</span>', rich=True)
        elif self.bibles_folder is not None:
            lab = _label(f'<span style="color:{theme.GREEN}">●</span> <span style="color:{theme.GREEN};font-weight:600">'
                         f'ProPresenter found on this PC:</span> {_code(str(self.bibles_folder))}', rich=True)
        else:
            lab = _label(f'<span style="color:{theme.WARN};font-weight:600">● ProPresenter was not found on this PC. '
                         f'That is fine if you will add the Bibles on another PC.</span>', rich=True)
        lab.setObjectName("helperstatus")
        return lab

    # ---- stage 1: choose -----------------------------------------------------------------------------

    def _choose_page(self) -> None:
        self._pills(1)
        self._clear(self.body)
        self.body.addWidget(self._status_line())
        extra = ("The list only shows free Bibles you have not installed." if self.bibles_folder is not None else
                 "This PC has no ProPresenter list, so every free Bible is shown. Make sure the ones you pick are ones nobody uses on the PC with ProPresenter.")
        intro = _label("ProPresenter for Windows only accepts Bibles it already knows. So each of your Bibles takes the place of one of "
                       f"ProPresenter's <b style='color:{theme.TEXT}'>own free Bibles</b>. Pick free Bibles you never use: the one you pick "
                       f"can no longer be used in ProPresenter. {html.escape(extra)}", "hint", rich=True)
        self.body.addWidget(intro)
        self._earlier_boxes()

        table = QFrame()
        table.setObjectName("items")
        g = QVBoxLayout(table)
        g.setContentsMargins(0, 0, 0, 0)
        g.setSpacing(0)
        self.combos = []
        already = wh.names_in_list(self.bibles_folder)
        used = 0
        for i, pb in enumerate(self.bibles):
            row = QFrame()
            row.setObjectName("irow")
            row.setProperty("last", i == len(self.bibles) - 1)
            h = QHBoxLayout(row)
            h.setContentsMargins(14, 8, 14, 8)
            h.setSpacing(12)
            chip = QLabel(pb.short or pb.name[:8])
            chip.setObjectName("chip")
            chip.setTextFormat(Qt.PlainText)
            name = QLabel(pb.name)
            name.setObjectName("iname")
            name.setTextFormat(Qt.PlainText)
            name.setMinimumWidth(190)
            name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            arrow = QLabel("takes the place of")
            arrow.setObjectName("isub")
            combo = QComboBox()
            combo.setAccessibleName(f"Free ProPresenter Bible replaced by {pb.name}")
            for f in self.free:
                combo.addItem(f'{f.get("language", "")} · {f.get("name", "")} ({f.get("displayAbbreviation", "")})',
                              f["internalAbbreviation"])
            # the last choice leaves this Bible out. It is the choice for a Bible that is in ProPresenter already
            # (putting it in again would make a second one and use up another free Bible), and when the free ones ran out
            combo.addItem("Leave this one out", None)
            if wh.clean_entry_name(pb.name or pb.short) in already or used >= len(self.free):
                combo.setCurrentIndex(combo.count() - 1)
            else:
                combo.setCurrentIndex(used)
                used += 1
            combo.setMaximumWidth(460)
            combo.setMinimumWidth(330)
            combo.currentIndexChanged.connect(lambda _i: self._check_choices())
            self.combos.append(combo)
            h.addWidget(chip)
            h.addWidget(name, 1)
            h.addWidget(arrow)
            h.addWidget(combo)
            g.addWidget(row)
        self.body.addWidget(table)
        self.choice_error = _label("", "helpererror")
        self.body.addWidget(self.choice_error)
        warn = QFrame()
        warn.setObjectName("warnbox")
        wl = QVBoxLayout(warn)
        wl.setContentsMargins(12, 9, 12, 9)
        wl.addWidget(_label("In ProPresenter your Bible shows under its own name. The free Bible's name is only used to make ProPresenter "
                            f"accept it. Nothing in ProPresenter is changed in this step: the app only makes files in "
                            f"a new folder, {self.ready_dir}."))
        self.body.addWidget(warn)
        self.body.addStretch(1)
        self.make_btn = self._button("Make them ready", self.make_ready, "go")
        self.make_btn.setMinimumWidth(170)
        self._set_footer([self._button("Cancel", self.reject)], self.make_btn)
        self._check_choices()

    def chosen_codes(self) -> list[str]:
        """The free Bible picked for each Bible that is not left out."""
        return [c.currentData() for c in self.combos if c.currentData() is not None]

    def chosen_bibles(self) -> list[ParsedBible]:
        return [pb for pb, c in zip(self.bibles, self.combos) if c.currentData() is not None]

    def _check_choices(self) -> None:
        codes = self.chosen_codes()
        if not codes:
            problem = "Every Bible is left out. Pick a free Bible for the ones you want in ProPresenter."
        elif len(set(codes)) != len(codes):
            problem = "Pick a different free Bible for each one of your Bibles."
        else:
            problem = ""
        self.choice_error.setText(problem)
        self.make_btn.setEnabled(not problem)

    # ---- what "Do it for me" put in ProPresenter earlier (it can still be undone) ---------------------------

    def _earlier_boxes(self) -> None:
        for inst, names in wh.remembered(self.record, self.bibles_folder):
            box = QFrame()
            box.setObjectName("autobox")
            bl = QVBoxLayout(box)
            bl.setContentsMargins(14, 10, 14, 10)
            bl.setSpacing(6)
            n = len(inst.ids)
            bl.addWidget(_label(f"Put in ProPresenter earlier by Bible Importer: {' and '.join(names)}", "autotitle"))
            bl.addWidget(_label(f"{'It is' if n == 1 else 'They are'} left out below, so {'it is' if n == 1 else 'they are'} not put in a "
                                "second time. Undo takes only these out of ProPresenter again.", "hint"))
            row = QHBoxLayout()
            msg = _label("", "helpererror")
            msg.setVisible(False)
            btn = self._button("Undo this…", lambda i=inst, m=msg: self._undo_earlier(i, m))
            row.addWidget(btn)
            row.addStretch(1)
            bl.addLayout(row)
            bl.addWidget(msg)
            self.body.addWidget(box)

    def _undo_earlier(self, inst: wh.Installed, msg: QLabel) -> None:
        left = self._run_undo(inst, msg)
        if left is None:
            return
        try:
            self.free = wh.free_bibles(self.bibles_folder)
        except (BibleError, OSError, ValueError):
            pass
        self._choose_page()
        if left:
            self.choice_error.setText(self._left_text(left))

    @staticmethod
    def _left_text(left: list) -> str:
        return ("Taken out of ProPresenter's list. " + ("This folder" if len(left) == 1 else "These folders") +
                " could not be deleted (ProPresenter ignores " + ("it" if len(left) == 1 else "them") +
                "; delete by hand if you like): " + ", ".join(f.name for f in left))

    def _run_undo(self, inst: wh.Installed, msg: QLabel) -> Optional[list]:
        """Asks, then takes the Bibles out. Returns the folders that could not be deleted, or None when nothing was undone."""
        if not self._confirm_undo():
            return None
        try:
            try:
                left = wh.undo(inst, running=self.running)
            except wh.CannotTell:
                if not self._confirm_closed():
                    return None
                left = wh.undo(inst, running=self.running, assume_closed=True)
        except BibleError as e:
            self._say(msg, str(e))
            return None
        except Exception:
            self._say(msg, "Something went wrong. Nothing more was changed.")
            return None
        wh.forget(self.record, inst.ids)
        return left

    def make_ready(self) -> None:
        try:
            self.prepared = wh.prepare(self.chosen_bibles(), self.chosen_codes(), self.ready_dir, self.bibles_folder)
        except BibleError as e:
            self.choice_error.setText(str(e))
            return
        except Exception:
            self.choice_error.setText("The files could not be made. Check that the folder is still there, then try again.")
            return
        self._ready_page()

    # ---- stage 3: put them in ProPresenter ---------------------------------------------------------------

    def _numbered(self, n: int, rich_text: str) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(11)
        num = QLabel(str(n))
        num.setObjectName("hstepnum")
        num.setFixedSize(22, 22)
        num.setAlignment(Qt.AlignCenter)
        h.addWidget(num, 0, Qt.AlignTop)
        h.addWidget(_label(rich_text, "todotext", rich=True), 1)
        return w

    def _ready_page(self) -> None:
        p = self.prepared
        assert p is not None
        self._pills(3)
        self._clear(self.body)
        self.body.addWidget(self._status_line())
        n = len(p.folders)
        old_name = wh.next_backup_name(p.bibles_folder)     # .old, or .old-2… when an earlier copy is there already
        ready_name = html.escape(str(p.ready_dir))
        ok = QFrame()
        ok.setObjectName("done")
        ol = QVBoxLayout(ok)
        ol.setContentsMargins(14, 10, 14, 10)
        ol.setSpacing(3)
        ol.addWidget(_label(f"✓ Ready: {n} {'Bible' if n == 1 else 'Bibles'}", "donehead"))
        if p.new_pref is not None:
            ol.addWidget(_label(f"Made in <b style='color:{theme.TEXT}'>{ready_name}</b>: one folder for each Bible, and a new "
                                f"{_code('BibleData.proPref')} that is your ProPresenter list plus your Bible{'s' if n != 1 else ''}.",
                                "donetext", rich=True))
        else:
            ol.addWidget(_label(f"Made in <b style='color:{theme.TEXT}'>{ready_name}</b>: one folder for each Bible, and a text file "
                                f"{_code('Lines for BibleData.proPref.txt')}. Copy the whole folder to the PC with ProPresenter.",
                                "donetext", rich=True))
        self.body.addWidget(ok)

        if p.new_pref is None:
            lines = ",\n".join(json.dumps(e) for e in p.entries)
            self.body.addWidget(_label(f"THE {'LINE' if n == 1 else 'LINES'} TO ADD (the app does not know which free Bibles that PC has "
                                       "installed: make sure these are ones nobody uses)", "lab"))
            box = QPlainTextEdit(lines)
            box.setObjectName("codebox")
            box.setReadOnly(True)
            box.setMaximumHeight(18 * (n + 2) + 12)
            self.body.addWidget(box)

        self.steps_host = QWidget()
        sl = QVBoxLayout(self.steps_host)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(9)
        if p.new_pref is not None:
            sl.addWidget(_label("NOW DO THIS, IN THIS ORDER", "lab"))
            sl.addWidget(self._numbered(1, "<b style='color:#fff'>Close ProPresenter.</b>"))
            sl.addWidget(self._numbered(2, f"Click <b style='color:#fff'>Open both folders</b>. In the ProPresenter Bibles folder, "
                                           f"<b style='color:#fff'>rename</b> {_code('BibleData.proPref')} to {_code(old_name)} "
                                           "(this keeps your old list safe)."))
            sl.addWidget(self._numbered(3, "From the <b style='color:#fff'>Ready for ProPresenter</b> folder, <b style='color:#fff'>drag everything</b> "
                                           f"(the Bible folder{'s' if n != 1 else ''} and {_code('BibleData.proPref')}) into the ProPresenter Bibles folder."))
            names = " and ".join(html.escape(x) for x in p.names)
            sl.addWidget(self._numbered(4, f"<b style='color:#fff'>Open ProPresenter.</b> {names} {'is' if n == 1 else 'are'} in the Bible list."))
            sl.addWidget(_label(f"<b style='color:{theme.TEXT2}'>To undo:</b> delete the added folder{'s' if n != 1 else ''} and rename "
                                f"{_code(old_name)} back to {_code('BibleData.proPref')}. Do these steps now: if you add a Bible in "
                                "ProPresenter first, this list is out of date (close this window and click Get ready for ProPresenter again).", "hint", rich=True))
        else:
            sl.addWidget(self._numbered(1, f"On the PC with ProPresenter: <b style='color:#fff'>close ProPresenter</b>, then open {_code(PP_PATH)}."))
            sl.addWidget(self._numbered(2, f"<b style='color:#fff'>Drag the {n} Bible folder{'s' if n != 1 else ''}</b> from the ready folder into it."))
            sl.addWidget(self._numbered(3, f"Open {_code('BibleData.proPref')} in Notepad and paste the line{'s' if n != 1 else ''} just before the final "
                                           f"{_code(']')}, after a comma. Save."))
            sl.addWidget(self._numbered(4, "<b style='color:#fff'>Open ProPresenter.</b>"))
        self.body.addWidget(self.steps_host)

        # the choice to let the app do steps 2 and 3 (nothing happens unless the person clicks it)
        self.auto_box = None
        if p.new_pref is not None:
            self.auto_box = QFrame()
            self.auto_box.setObjectName("autobox")
            al = QVBoxLayout(self.auto_box)
            al.setContentsMargins(14, 10, 14, 10)
            al.setSpacing(6)
            al.addWidget(_label("Or let Bible Importer do steps 2 and 3 for me", "autotitle"))
            al.addWidget(_label(f"It checks that ProPresenter is closed, keeps your old list as {old_name}, copies the Bible "
                                "folders in and puts the new list in place. You can undo it, also later: open this window again. "
                                "It only happens if you click the button and say yes.", "hint"))
            row = QHBoxLayout()
            self.auto_btn = self._button("Do it for me…", self.do_it)
            row.addWidget(self.auto_btn)
            row.addStretch(1)
            al.addLayout(row)
            self.auto_msg = _label("", "helpererror")
            self.auto_msg.setVisible(False)
            al.addWidget(self.auto_msg)
            self.body.addWidget(self.auto_box)
        self.body.addStretch(1)

        left = []
        if p.new_pref is not None:
            left.append(self._button("Open both folders", self.open_both))
        left.append(self._button("Open the ready folder", lambda: _open(p.ready_dir)))
        if p.new_pref is None:
            left.append(self._button("Copy the lines", self.copy_lines))
        self._ready_shown = time.monotonic()
        done = self._button("Done", self._done_clicked, "go")
        done.setMinimumWidth(110)
        self._set_footer(left, done)

    @staticmethod
    def _say(label: QLabel, text: str) -> None:
        label.setText(text)
        label.setVisible(bool(text))

    def _done_clicked(self) -> None:
        if time.monotonic() - self._ready_shown < 1.0:
            return                              # the second click of a double click on "Make them ready"
        self.accept()

    def open_both(self) -> None:
        if self.prepared:
            _open(self.prepared.ready_dir)
            if self.prepared.bibles_folder:
                _open(self.prepared.bibles_folder)

    def copy_lines(self) -> None:
        if self.prepared:
            QGuiApplication.clipboard().setText(",\n".join(json.dumps(e) for e in self.prepared.entries))

    # ---- "Do it for me" (only when the person asks) ---------------------------------------------------------

    def _confirm_install(self) -> bool:
        box = QMessageBox(QMessageBox.Question, "Put the Bibles in ProPresenter?",
                          "Close ProPresenter first. Then Bible Importer will:\n\n"
                          "• check that ProPresenter is closed\n"
                          f"• keep your old list as {wh.next_backup_name(self.bibles_folder)}\n"
                          "• copy the Bible folders into ProPresenter's Bibles folder\n"
                          "• put the new list in place\n\n"
                          "If anything goes wrong it puts everything back as it was. You can undo this afterwards.",
                          QMessageBox.NoButton, self)
        yes = box.addButton("Do it", QMessageBox.AcceptRole)
        no = box.addButton("No, I will do it myself", QMessageBox.RejectRole)
        box.setDefaultButton(no)
        self._widen(box)
        box.exec()
        return box.clickedButton() is yes

    @staticmethod
    def _widen(box: QMessageBox) -> None:
        box.setMinimumWidth(560)
        text = box.findChild(QLabel, "qt_msgbox_label")
        if text is not None:
            text.setMinimumWidth(400)

    def do_it(self) -> None:
        if self.prepared is None or self.prepared.new_pref is None:
            return
        self._say(self.auto_msg, "")
        if not self._confirm_install():
            return
        try:
            try:
                self.installed = wh.install(self.prepared, running=self.running)
            except wh.CannotTell:
                if not self._confirm_closed():
                    return
                self.installed = wh.install(self.prepared, running=self.running, assume_closed=True)
        except BibleError as e:
            self._say(self.auto_msg, str(e))
            return
        except Exception:                       # never a button that silently does nothing
            self._say(self.auto_msg, "Something went wrong, so nothing was changed. Use the steps above instead.")
            return
        wh.remember(self.record, self.installed, self.prepared.names)
        self._installed_page()

    def _confirm_closed(self) -> bool:
        """Windows could not tell us whether ProPresenter is open: the person has to say."""
        box = QMessageBox(QMessageBox.Question, "Is ProPresenter closed?",
                          "Bible Importer could not check whether ProPresenter is open.\n\n"
                          "ProPresenter must be closed, or it can undo this change when it closes.\n\nIs ProPresenter closed?",
                          QMessageBox.NoButton, self)
        yes = box.addButton("Yes, it is closed", QMessageBox.AcceptRole)
        no = box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(no)
        self._widen(box)
        box.exec()
        return box.clickedButton() is yes

    def _installed_page(self) -> None:
        inst = self.installed
        assert inst is not None
        n = len(inst.ids)
        self.steps_host.hide()
        if self.auto_box:
            self.auto_box.hide()
        ok = QFrame()
        ok.setObjectName("done")
        ol = QVBoxLayout(ok)
        ol.setContentsMargins(14, 10, 14, 10)
        ol.setSpacing(3)
        ol.addWidget(_label(f"✓ Done: {n} {'Bible' if n == 1 else 'Bibles'} put in ProPresenter", "donehead"))
        ol.addWidget(_label("Open ProPresenter: " + (" and ".join(self.prepared.names) if self.prepared else "your Bibles") +
                            f" {'is' if n == 1 else 'are'} in the Bible list. Your old list is kept as {inst.backup.name}.", "donetext"))
        row = QHBoxLayout()
        self.undo_btn = self._button("Undo this…", self.undo_it)
        row.addWidget(self.undo_btn)
        row.addStretch(1)
        ol.addLayout(row)
        self.undo_msg = _label("", "helpererror")
        self.undo_msg.setVisible(False)
        ol.addWidget(self.undo_msg)
        self.body.insertWidget(self.body.count() - 1, ok)
        self.done_box = ok

    def _confirm_undo(self) -> bool:
        box = QMessageBox(QMessageBox.Question, "Undo",
                          "Take these Bibles out of ProPresenter again?\n\nOnly the Bibles put there by this program are removed. "
                          "ProPresenter must be closed.", QMessageBox.NoButton, self)
        yes = box.addButton("Undo", QMessageBox.DestructiveRole)
        no = box.addButton("Keep them", QMessageBox.RejectRole)
        box.setDefaultButton(no)
        self._widen(box)
        box.exec()
        return box.clickedButton() is yes

    def undo_it(self) -> None:
        if self.installed is None:
            return
        left = self._run_undo(self.installed, self.undo_msg)
        if left is None:
            return
        self.installed = None
        self.done_box.hide()
        # the list was changed again by the undo: to put the Bibles back, start again from the main window
        # (the steps by hand would use a list that is out of date, so they stay hidden)
        if self.auto_box:
            self.auto_box.show()
            self.auto_btn.setEnabled(False)
            self._say(self.auto_msg, "Undone: the Bibles were taken out of ProPresenter. To put them back, close this window "
                                     "and click Get ready for ProPresenter again." + (" " + self._left_text(left) if left else ""))
            self.auto_msg.setStyleSheet(f"color: {theme.TEXT2};")
