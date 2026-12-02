"""Remembers "Your list" between launches (a small file in the app's folder)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from ..library import NUMBERINGS, Library
from ..model import Entry
from .widgets import ListItem


def save_list(path: Path, items: list[ListItem]) -> None:
    doc = {"format": 1, "items": [
        {"key": i.key, "short": i.short, "name": i.name, "numbering": i.numbering, "code": i.code,
         "entry": asdict(i.entry) if i.entry is not None else None} for i in items]}
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(doc, ensure_ascii=False, indent=1))
            f.flush()
            os.fsync(f.fileno())                # on the disk before it takes the place of the old list (a power cut)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _keep_damaged(path: Path) -> None:
    """A list file that cannot be understood is kept as list.json.bad instead of being written over."""
    try:
        os.replace(path, path.with_name(path.name + ".bad"))
    except OSError:
        pass


def from_file_item(saved) -> ListItem:
    """The list row of a saved Bible that came from a file."""
    return ListItem(key=f"file:{saved.code}", entry=None, short=saved.short, name=saved.name, status="saved",
                    note="from a file", numbering=saved.numbering if saved.numbering in NUMBERINGS else "kjv", code=saved.code)


def load_list(path: Path, library: Library, problems: Optional[list] = None) -> list[ListItem]:
    """The list as it was, with every Bible marked saved or waiting by what is on the disk now.
    A Bible that came from a file is only kept while its saved copy still exists (there is nothing to download).

    problems (when given) gets "unreadable" when the file is there but could not be opened just now (held by a
    sync program or a virus scanner): the caller must not write an empty list over it. A file that opens but is
    damaged is set aside as list.json.bad."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        if problems is not None:
            problems.append("unreadable")
        return []
    try:
        raw = json.loads(text)["items"]
        if not isinstance(raw, list):           # a damaged file must never stop the app from starting
            raise TypeError
    except (ValueError, KeyError, TypeError):
        _keep_damaged(path)
        if problems is not None:
            problems.append("damaged")
        return []
    out: list[ListItem] = []
    seen: set[str] = set()
    for d in raw:
        try:
            key = str(d["key"])
            if key in seen:
                continue
            entry = Entry(**d["entry"]) if d.get("entry") else None
            code = str(d.get("code") or "")
            if code and library.get(code) is None:
                code = ""
            if not code and entry is not None:
                code = next((i.code for i in library.all() if i.source_key == entry.key), "")
            if entry is None and not code:
                continue
            numbering = d.get("numbering") if d.get("numbering") in NUMBERINGS else "kjv"
            note = ("from a file" if entry is None else "saved on this computer") if code else ""
            out.append(ListItem(key=key, entry=entry, short=str(d["short"]), name=str(d["name"]),
                                status="saved" if code else "waiting", note=note, numbering=numbering, code=code))
            seen.add(key)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out
