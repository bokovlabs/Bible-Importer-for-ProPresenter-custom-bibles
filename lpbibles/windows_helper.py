"""Getting Bibles into ProPresenter on Windows (the "Get ready for ProPresenter" helper).

ProPresenter for Windows only accepts a Bible whose name code it already knows, so each of our Bibles takes the
place of one of ProPresenter's own free Bibles (the same idea as the original tool's "overwrite a free Bible").

Two steps:
  prepare()  makes everything in a folder of our own (nothing in ProPresenter is touched): one folder for each
             Bible, and either a new BibleData.proPref (ProPresenter's list plus our Bibles) or, when
             ProPresenter is not on this PC, a text file with the lines to add.
  install()  (only when the person asks for it) puts the prepared folders and list into ProPresenter's folder.
             ProPresenter must be closed, the old list is kept as BibleData.proPref.old, the list must not have
             changed since prepare(), and anything that fails is rolled back.
  undo()     takes our Bibles out again.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from uuid import uuid4

from . import export_pp
from .model import BibleError, ParsedBible, xml_safe
from .paths import resource_path

PREF_NAME = "BibleData.proPref"
LINES_FILE = "Lines for BibleData.proPref.txt"
_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def clean_entry_name(text: str) -> str:
    """A Bible name that is safe inside a ProPresenter list entry ("id|CODE|name|1"): no | " \\ ] or control characters."""
    t = xml_safe(text or "").replace("|", "/")
    t = re.sub(r'["\\\]\[]', "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t or "Bible"


def find_bibles_folder(programdata: Optional[str] = None) -> Optional[Path]:
    """ProPresenter's Bibles folder on this PC, or None when ProPresenter is not here."""
    pd = programdata or os.environ.get("PROGRAMDATA")
    if not pd:
        return None
    folder = Path(pd) / "RenewedVision" / "ProPresenter" / "Bibles"
    return folder if (folder / PREF_NAME).is_file() else None


class CannotTell(BibleError):
    """Windows could not say whether ProPresenter is open: the person is asked."""


def is_propresenter_running() -> Optional[bool]:
    """True when ProPresenter is open (Windows), False when it is not, None when Windows could not be asked.
    Anywhere but Windows: False.

    Looks for any program with "propresenter" in its name, so a different version name is still found."""
    if sys.platform != "win32":
        return False
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # stdin is given too: an app without a console window has no usable one to pass on
        r = subprocess.run(["tasklist", "/NH", "/FO", "CSV"], stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
                           creationflags=flags)
        if r.returncode != 0 or not r.stdout.strip():
            return None
        return b"propresenter" in r.stdout.lower()
    except Exception:                       # no tasklist, blocked, timed out…: cannot tell
        return None


def _must_be_closed(running: Callable[[], Optional[bool]], assume_closed: bool) -> None:
    state = running()
    if state:
        raise BibleError("ProPresenter is open. Close it first, then try again.")
    if state is None and not assume_closed:
        raise CannotTell("Bible Importer could not check whether ProPresenter is open.")


def free_bibles(bibles_folder: Optional[Path]) -> list[dict]:
    """ProPresenter's free Bibles a new Bible may take the place of (the ones not installed, when the list is known)."""
    if bibles_folder is not None:
        return export_pp.windows_free_bibles(bibles_folder)
    free = json.loads(Path(resource_path("available_bibles.json")).read_text(encoding="utf-8"))
    return sorted(free, key=lambda f: (f.get("language", ""), f.get("name", "")))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def add_entries(text: str, entries: list[str]) -> str:
    """The text of ProPresenter's list with entries added. Only the end of the list changes: every other entry and
    the rest of the file stay exactly as they were."""
    if not text.strip():
        return export_pp.LIST_KEY + json.dumps(entries) + ";\n"
    start, end, items, sep = export_pp.parse_installed(text)
    literals = [lit for lit, _v in items] + [json.dumps(e) for e in entries]
    return text[:start] + export_pp.render_installed(literals, sep) + text[end:]


def remove_entries(text: str, ids: set[str]) -> str:
    start, end, items, sep = export_pp.parse_installed(text)
    kept = [lit for lit, v in items if v.split("|", 1)[0] not in ids]
    return text[:start] + export_pp.render_installed(kept, sep) + text[end:]


@dataclass
class Prepared:
    ready_dir: Path
    bibles_folder: Optional[Path]                  # ProPresenter's folder when it is on this PC
    folders: list[Path] = field(default_factory=list)      # one folder per Bible (named by its id)
    entries: list[str] = field(default_factory=list)       # "id|CODE|name|1"
    names: list[str] = field(default_factory=list)
    new_pref: Optional[Path] = None                 # the ready BibleData.proPref (ProPresenter on this PC)
    lines_file: Optional[Path] = None               # the text file with the lines (ProPresenter not on this PC)
    pref_hash: str = ""                             # the list as it was when we read it
    tried: set = field(default_factory=set)         # folders an earlier try put in ProPresenter's folder and could not remove


def prepare(bibles: list[ParsedBible], codes: list[str], ready_dir: Path, bibles_folder: Optional[Path]) -> Prepared:
    """Makes the ready folders and list in ready_dir (which must not exist yet). Nothing in ProPresenter is touched."""
    if not bibles or len(bibles) != len(codes):
        raise BibleError("Pick a free Bible for every Bible in the list.")
    if len(set(codes)) != len(codes):
        raise BibleError("Pick a different free Bible for each one of your Bibles.")
    valid = {f["internalAbbreviation"] for f in free_bibles(bibles_folder)}
    for c in codes:
        if c not in valid:
            raise BibleError("One of the free Bibles you picked is already installed in ProPresenter. Pick another one.")
    pref_text, pref_bytes = "", b""
    if bibles_folder is not None:
        try:
            pref_bytes = (Path(bibles_folder) / PREF_NAME).read_bytes()
            pref_text = pref_bytes.decode("utf-8")
        except (OSError, ValueError):
            raise BibleError("ProPresenter's Bible list could not be read, so nothing was made.")
        add_entries(pref_text, [])                  # refuse a list we cannot read before making anything
    ready_dir = Path(ready_dir)
    ready_dir.mkdir(parents=True, exist_ok=False)
    p = Prepared(ready_dir=ready_dir, bibles_folder=Path(bibles_folder) if bibles_folder else None,
                 pref_hash=_sha(pref_bytes) if bibles_folder is not None else "")
    try:
        for pb, code in zip(bibles, codes):
            bible_id = str(uuid4())
            folder = ready_dir / bible_id
            try:
                export_pp.write_files(pb, folder, abbreviation=code)
            except BibleError as e:
                raise BibleError(f"{pb.name or pb.short}: {e}")
            name = clean_entry_name(pb.name or pb.short)
            p.folders.append(folder)
            p.entries.append("|".join([bible_id, code, name, "1"]))
            p.names.append(name)
        if bibles_folder is not None:
            p.new_pref = ready_dir / PREF_NAME
            # written as bytes: the file keeps the line endings it had (text mode on Windows would change them)
            p.new_pref.write_bytes(add_entries(pref_text, p.entries).encode("utf-8"))
        else:
            p.lines_file = ready_dir / LINES_FILE
            p.lines_file.write_bytes((",\r\n".join(json.dumps(e) for e in p.entries) + "\r\n").encode("utf-8"))
    except Exception:
        shutil.rmtree(ready_dir, ignore_errors=True)
        raise
    return p


@dataclass
class Installed:
    bibles_folder: Path
    folders: list[Path]
    ids: list[str]
    backup: Path
    pref_hash: str = ""


def next_backup_name(bibles_folder: Optional[Path]) -> str:
    """The name the next copy of the list gets: BibleData.proPref.old, or .old-2… when that one is there already."""
    n = 1
    while True:
        name = PREF_NAME + (".old" if n == 1 else f".old-{n}")
        if bibles_folder is None or not (Path(bibles_folder) / name).exists():
            return name
        n += 1


def _backup(pref: Path) -> Path:
    """Keeps a copy of the list as BibleData.proPref.old (or .old-2…): an earlier copy is never replaced."""
    data = pref.read_bytes()
    n = 1
    while True:
        path = pref.with_name(PREF_NAME + (".old" if n == 1 else f".old-{n}"))
        try:
            with open(path, "xb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            return path
        except FileExistsError:
            n += 1


def _plain(e: OSError) -> BibleError:
    """The problem in plain words (shutil.Error holds a raw list of file problems: never shown as it is)."""
    denied = isinstance(e, PermissionError) or "denied" in str(e).lower() or "permission" in str(e).lower()
    if denied:
        return BibleError("Windows will not let Bible Importer change ProPresenter's folder. "
                          "Use the steps instead, or start Bible Importer as an administrator.")
    if isinstance(e, shutil.Error):
        return BibleError("Could not copy the Bibles into ProPresenter's folder. Nothing was changed.")
    return BibleError(f"Could not put the Bibles in ProPresenter's folder: {e}")


def install(p: Prepared, running: Callable[[], Optional[bool]] = is_propresenter_running,
            assume_closed: bool = False) -> Installed:
    """Puts the prepared Bibles into ProPresenter. Raises BibleError (plain words) and leaves ProPresenter as it was."""
    if p.bibles_folder is None or p.new_pref is None:
        raise BibleError("ProPresenter was not found on this PC, so there is nothing to put the Bibles into.")
    _must_be_closed(running, assume_closed)
    folder = p.bibles_folder
    pref = folder / PREF_NAME
    try:
        current = pref.read_bytes()
    except OSError as e:
        raise _plain(e)
    except ValueError:
        raise BibleError("ProPresenter's Bible list could not be read, so nothing was changed.")
    if _sha(current) != p.pref_hash:
        raise BibleError("ProPresenter's list has changed since the files were made. Close this window and click "
                         "Get ready for ProPresenter again.")
    targets = [folder / f.name for f in p.folders]
    for t in targets:
        if t.name in p.tried and _ID.fullmatch(t.name):       # what an earlier try of ours left behind
            shutil.rmtree(t, ignore_errors=True)
    stuck = [t for t in targets if t.exists()]
    if stuck:
        if all(t.name in p.tried for t in stuck):
            raise BibleError(f"A folder from the earlier try is still in ProPresenter's Bibles folder and could not be "
                             f"removed: {stuck[0].name}. Delete it yourself, then try again.")
        raise BibleError("A folder with the same name is already in ProPresenter's Bibles folder.")
    backup: Optional[Path] = None
    copied: list[Path] = []           # every folder we started to make (a half copied one is removed as well)
    tmp = folder / f".{PREF_NAME}.{uuid4().hex[:8]}.part"
    try:
        backup = _backup(pref)
        for src, dst in zip(p.folders, targets):
            copied.append(dst)
            shutil.copytree(src, dst)
        shutil.copyfile(p.new_pref, tmp)
        os.replace(tmp, pref)                     # the list changes last: until now ProPresenter sees nothing new
    except OSError as e:
        for d in copied:
            shutil.rmtree(d, ignore_errors=True)
        p.tried.update(d.name for d in copied if d.exists())
        try:
            if backup is not None and pref.read_bytes() == current:
                backup.unlink()               # the list is as it was: the spare copy is not needed
        except OSError:
            pass
        raise _plain(e)
    except Exception:
        for d in copied:
            shutil.rmtree(d, ignore_errors=True)
        p.tried.update(d.name for d in copied if d.exists())
        raise
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    # (nothing that can fail comes after the list was replaced: a failure here would be reported as "nothing changed")
    return Installed(bibles_folder=folder, folders=copied, ids=[f.name for f in copied], backup=backup)


def undo(done: Installed, running: Callable[[], Optional[bool]] = is_propresenter_running,
         assume_closed: bool = False) -> list[Path]:
    """Takes our Bibles out of ProPresenter again. Other Bibles added since stay (only our entries are removed).
    Returns the folders that could not be deleted (the list no longer names them, so ProPresenter ignores them)."""
    _must_be_closed(running, assume_closed)
    pref = done.bibles_folder / PREF_NAME
    if not pref.is_file():
        raise BibleError("ProPresenter's Bible list was not found, so nothing was changed.")
    left: list[Path] = []
    try:
        text = pref.read_bytes().decode("utf-8")
        new = remove_entries(text, set(done.ids))
        tmp = pref.with_name(f".{PREF_NAME}.{uuid4().hex[:8]}.part")
        try:
            tmp.write_bytes(new.encode("utf-8"))
            os.replace(tmp, pref)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        for f in done.folders:
            if _ID.fullmatch(f.name) and f.parent == done.bibles_folder:       # only a folder we made
                shutil.rmtree(f, ignore_errors=True)
                if f.exists():
                    left.append(f)
    except OSError as e:
        raise _plain(e)
    except ValueError:
        raise BibleError("ProPresenter's Bible list could not be read, so nothing was changed.")
    return left


# ---- remembering what was put in ProPresenter, so it can be undone later too --------------------------------

def names_in_list(bibles_folder: Optional[Path]) -> set[str]:
    """The names of the Bibles ProPresenter's list has now (empty when the list is not here or cannot be read)."""
    if bibles_folder is None:
        return set()
    try:
        text = (Path(bibles_folder) / PREF_NAME).read_bytes().decode("utf-8")
        values = [v for _lit, v in export_pp.parse_installed(text)[2]] if text.strip() else []
    except (OSError, ValueError, BibleError):
        return set()
    return {v.split("|")[2] for v in values if v.count("|") >= 3}


def _ids_in_list(bibles_folder: Path) -> Optional[set[str]]:
    try:
        text = (Path(bibles_folder) / PREF_NAME).read_bytes().decode("utf-8")
        values = [v for _lit, v in export_pp.parse_installed(text)[2]] if text.strip() else []
    except (OSError, ValueError, BibleError):
        return None
    return {v.split("|", 1)[0] for v in values}


def _read_record(record: Optional[Path]) -> list[dict]:
    if record is None:
        return []
    try:
        doc = json.loads(Path(record).read_text(encoding="utf-8"))
        runs = doc["runs"]
        return [r for r in runs if isinstance(r, dict) and isinstance(r.get("ids"), list) and r.get("folder")]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _write_record(record: Path, runs: list[dict]) -> None:
    try:
        record = Path(record)
        record.parent.mkdir(parents=True, exist_ok=True)
        tmp = record.with_name(f".{record.name}.{uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps({"runs": runs}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, record)
    except OSError:
        pass                # the note is a convenience: the Bibles are in ProPresenter either way


def remember(record: Optional[Path], done: Installed, names: list[str]) -> None:
    """Notes what "Do it for me" put in ProPresenter, so Undo is still there when the window is opened again."""
    if record is None:
        return
    runs = _read_record(record)
    runs.append({"folder": str(done.bibles_folder), "ids": list(done.ids), "names": list(names),
                 "backup": done.backup.name if done.backup else ""})
    _write_record(Path(record), runs)


def forget(record: Optional[Path], ids: list[str]) -> None:
    if record is None:
        return
    gone = set(ids)
    _write_record(Path(record), [r for r in _read_record(record) if not gone & set(r["ids"])])


def remembered(record: Optional[Path], bibles_folder: Optional[Path]) -> list[tuple[Installed, list[str]]]:
    """What this program put in this ProPresenter folder earlier and is still in its list: (what, the names)."""
    if record is None or bibles_folder is None:
        return []
    folder = Path(bibles_folder)
    listed = _ids_in_list(folder)
    if listed is None:
        return []
    out = []
    for r in _read_record(record):
        ids = [i for i in r["ids"] if isinstance(i, str) and _ID.fullmatch(i) and i in listed]
        if not ids or os.path.normcase(str(r["folder"])) != os.path.normcase(str(folder)):
            continue
        names = [str(n) for n in (r.get("names") or [])]
        if len(names) != len(r["ids"]):
            names = [f"Bible {i + 1}" for i in range(len(ids))]
        else:
            names = [n for i, n in zip(r["ids"], names) if i in ids]
        out.append((Installed(bibles_folder=folder, folders=[folder / i for i in ids], ids=ids,
                              backup=folder / str(r.get("backup") or (PREF_NAME + ".old"))), names))
    return out
