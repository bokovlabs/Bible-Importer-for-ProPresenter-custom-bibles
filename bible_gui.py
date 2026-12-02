"""Bible Importer: a window to add Bibles (Mac and Windows). Start with:  python bible_gui.py

    python bible_gui.py --self-test     opens the window for a moment and quits (used by the build check)
"""

import os
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from lpbibles import paths
from lpbibles.backend import Backend
from lpbibles.library import Library
from lpbibles.ui import theme
from lpbibles.ui.main_window import MainWindow

BUNDLED = ("metadata.xml", "available_bibles.json", os.path.join("ui", "chevron-down.svg"), os.path.join("icon", "icon.png"),
           "LICENSE", "NOTICE", os.path.join("licenses", "LGPL-3.0.txt"))


def pipeline_check() -> None:
    """Writes a small Bible for both programs and reads it back (checks lxml and the bundled files)."""
    import tempfile
    from pathlib import Path

    from lpbibles import export_lp, export_pp, importers
    from lpbibles.model import ParsedBible

    pb = ParsedBible(name="Check Bible", short="CHK", language="English", lang_code="eng")
    for b in range(1, 67):
        pb.add(b, 1, 1, f"Book {b}.")
    with tempfile.TemporaryDirectory() as tmp:
        for out in (export_lp.write(pb, Path(tmp) / "c.json"), export_pp.write_rvbible(pb, Path(tmp) / "c.rvbible")):
            back = importers.read_files([out])
            assert back.verse_count == 66 and back.name == "Check Bible", out.name


def bundled_path(name: str) -> str:
    """Where a bundled file is: inside the app, or (run from the source) in Resources/ or the project folder."""
    p = paths.resource_path(name)
    if not os.path.exists(p) and getattr(sys, "_MEIPASS", None) is None:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    return p


class SelfTestBackend(Backend):
    """The self-test opens the window without the internet (a build check must not depend on other people's servers)."""

    def load_free(self, cancel):
        from lpbibles.catalog import FreeCatalog
        return FreeCatalog([])

    def bc_languages(self, cancel):
        return [], False

    def bc_versions(self, tag, english, cancel):
        return [], False

    def download(self, entry, cancel, progress):
        from lpbibles.model import BibleError
        raise BibleError("The self-test does not download.")


def main() -> int:
    self_test = "--self-test" in sys.argv
    if self_test:
        missing = [f for f in BUNDLED if not os.path.exists(bundled_path(f))]
        if missing:
            print("self-test FAILED, missing files:", ", ".join(missing))
            return 1
        try:
            pipeline_check()
        except Exception as e:
            print("self-test FAILED:", type(e).__name__, e)
            return 1
    app = QApplication([a for a in sys.argv if a != "--self-test"])
    app.setApplicationName("Bible Importer")
    app.setWindowIcon(QIcon(paths.resource_path(os.path.join("icon", "icon.png"))))
    app.setStyleSheet(theme.stylesheet())
    try:
        if self_test:
            # its own empty folder: the self-test never reads or changes the saved Bibles and list of the person
            import tempfile
            from pathlib import Path
            scratch = Path(tempfile.mkdtemp(prefix="bible-importer-self-test-"))
            window = MainWindow(Library(scratch / "data"), SelfTestBackend(scratch / "cache"), list_path=scratch / "list.json")
        else:
            window = MainWindow(Library(paths.data_dir()), Backend(paths.cache_dir()), list_path=paths.data_dir() / "list.json")
    except Exception as e:
        # the app has no console window: without this it would just not open, with no word why
        if self_test:
            print("self-test FAILED:", type(e).__name__, e)
            return 1
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.critical(None, "Bible Importer", "Bible Importer could not start.\n\nIt could not use its own folder for saved "
                             f"Bibles. Check that your user folder can be written to.\n\n({type(e).__name__}: {e})")
        return 1
    window.show()
    if self_test:
        QTimer.singleShot(2500, app.quit)
        code = app.exec()
        window.close()
        import shutil
        shutil.rmtree(scratch, ignore_errors=True)
        print("self-test ok" if code == 0 else "self-test FAILED")
        return code
    code = app.exec()
    if window.runner.active() > 0:
        # A download is still waiting for a slow server: leave at once instead of hanging.
        # Nothing is lost: Bibles are written to a temporary file and moved into place only when complete.
        sys.stdout and sys.stdout.flush()
        os._exit(code)
    return code


if __name__ == "__main__":
    sys.exit(main())
