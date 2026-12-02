"""Reading a Bible file the church already has: Zefania, OSIS, USX, USFM, USFX, .rvbible and JSON.

Notes, cross references and headings are left out; only verse text is kept.
"""

from __future__ import annotations

import html
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Iterable, Optional

from lxml import etree

from . import getbible, usfm
from .books import book_number
from .model import BibleError, ParsedBible, xml_safe

OSIS_IDS = ["Gen", "Exod", "Lev", "Num", "Deut", "Josh", "Judg", "Ruth", "1Sam", "2Sam", "1Kgs", "2Kgs", "1Chr", "2Chr",
            "Ezra", "Neh", "Esth", "Job", "Ps", "Prov", "Eccl", "Song", "Isa", "Jer", "Lam", "Ezek", "Dan", "Hos", "Joel",
            "Amos", "Obad", "Jonah", "Mic", "Nah", "Hab", "Zeph", "Hag", "Zech", "Mal", "Matt", "Mark", "Luke", "John",
            "Acts", "Rom", "1Cor", "2Cor", "Gal", "Eph", "Phil", "Col", "1Thess", "2Thess", "1Tim", "2Tim", "Titus", "Phlm",
            "Heb", "Jas", "1Pet", "2Pet", "1John", "2John", "3John", "Jude", "Rev"]
OSIS_TO_NUM = {x.lower(): i + 1 for i, x in enumerate(OSIS_IDS)}

SKIP = {"note", "f", "x", "fig", "figure", "ref", "remark", "rt", "title", "head", "h", "toc", "fr", "xo", "ft", "fq", "xt"}

MAX_FILE = 200 * 1024 * 1024        # no real Bible is this big: a bigger file is refused (a zip can hold far more than it weighs)



def _parser():
    """XML reader for files we did not make: no external files or network, and entities are not expanded."""
    return etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False, no_network=True, load_dtd=False)


_NAMED = re.compile(rb"&([A-Za-z][A-Za-z0-9]{1,31});")
_XML_OWN = {b"amp", b"lt", b"gt", b"quot", b"apos"}


def _name_to_number(m: "re.Match") -> bytes:
    name = m.group(1)
    if name in _XML_OWN:
        return m.group(0)
    chars = html.entities.html5.get(name.decode("ascii") + ";")
    # a name nobody knows becomes a space, so two words are never glued together
    return "".join(f"&#{ord(c)};" for c in chars).encode("ascii") if chars else b" "


def _xml(data: bytes):
    """Reads an XML file we did not make.

    Names like &nbsp; and &mdash; that the file does not define are written as their characters first: left in,
    the reader would also drop every & < > that comes after the first of them in the whole file."""
    if b"&" in data and b"<!ENTITY" not in data[:65536] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        data = _NAMED.sub(_name_to_number, data)
    return etree.fromstring(data, _parser())


def _ignored(name: str) -> bool:
    """Junk a Mac adds to zip files (__MACOSX folders and ._ files)."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    return name.startswith("__MACOSX/") or "/__MACOSX/" in name or base.startswith("._")


def _local(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return etree.QName(tag).localname.lower()


def _entity_text(el) -> str:
    """The character a name like &nbsp; or &mdash; stands for (the file does not say, so the usual HTML names are
    used); a space when the name is not known, so two words are never glued together."""
    return html.entities.html5.get(f"{el.name};", " ")


def _verse_inner_text(el) -> str:
    """The text inside one element, without notes and cross references."""
    parts: list[str] = []

    def walk(node) -> None:
        if node.text:
            parts.append(node.text)
        for child in node:
            name = _local(child.tag)
            if isinstance(child, etree._Entity):
                parts.append(_entity_text(child))
            elif not isinstance(child.tag, str):    # a comment or a processing instruction: not text of the verse
                pass
            elif name not in SKIP:
                if name in ("br", "lb"):
                    parts.append(" ")               # a line break must not glue two words together
                walk(child)
            if child.tail:
                parts.append(child.tail)
    walk(el)
    return "".join(parts)


USX_HEADINGS = {"s", "s1", "s2", "s3", "s4", "r", "d", "ms", "ms1", "ms2", "mr", "sr", "sp", "h", "toc1", "toc2", "toc3",
                "mt", "mt1", "mt2", "mt3", "imt", "is", "ip", "rem", "cl", "cp", "id", "ide", "qa"}
USFX_HEADINGS = {"s", "s1", "s2", "r", "d", "ms", "mr", "sr", "sp", "h", "toc", "mt", "mt1", "mt2", "rem", "cl", "id", "ide",
                 "qa"}       # qa: the Hebrew letter above a part of Psalm 119, not text of the verse before it


def _usx_heading(el, name: str) -> bool:
    return name == "para" and (el.get("style") or "") in USX_HEADINGS


def _usfx_heading(el, name: str) -> bool:
    return name in USFX_HEADINGS


def _walk_milestones(root, on_start, on_end, on_text, skip_el=None) -> None:
    """Document-order walk that gives start/end of elements and the text between them (notes skipped)."""
    skip = 0
    for event, el in etree.iterwalk(root, events=("start", "end", "comment", "pi")):
        if event in ("comment", "pi"):          # not text itself, but the text after it belongs to the verse
            if not skip and el.tail:
                on_text(el.tail)
            continue
        if isinstance(el, etree._Entity):       # &nbsp; and the like, not defined in the file
            if not skip:
                if event == "start":
                    on_text(_entity_text(el))
                elif el.tail:
                    on_text(el.tail)
            continue
        name = _local(el.tag)
        if event == "start":
            if skip or name in SKIP or (skip_el is not None and skip_el(el, name)):
                skip += 1
            else:
                on_start(el, name)
            if not skip and el.text:
                on_text(el.text)
        else:
            if skip:
                skip -= 1
            else:
                on_end(el, name)
            # the tail belongs to the parent, so it is read even when the element itself was skipped
            if not skip and el.tail:
                on_text(el.tail)


# ---- Zefania -----------------------------------------------------------------------------------------

def parse_zefania(data: bytes) -> ParsedBible:
    root = _xml(data)
    pb = ParsedBible(name=root.get("biblename") or "")
    for info in root.iter():
        n = _local(info.tag)
        text = (info.text or "").strip()
        if n == "title" and text and not pb.name and not any(_local(a.tag) in ("vers", "biblebook") for a in info.iterancestors()):
            pb.name = text
        elif n == "language" and text:
            pb.lang_code = text
        elif n == "identifier" and text and not pb.short:
            pb.short = text
    for bi, book in enumerate(root.iter()):
        if _local(book.tag) != "biblebook":
            continue
        try:
            num = int(book.get("bnumber"))
        except (TypeError, ValueError):
            num = book_number(book.get("bsname") or "")
        if not 1 <= num <= 66:
            continue
        for ci, ch in enumerate(c for c in book if _local(c.tag) == "chapter"):
            try:
                cn = int(ch.get("cnumber"))
            except (TypeError, ValueError):
                cn = ci + 1
            for vi, v in enumerate(x for x in ch if _local(x.tag) == "vers"):
                m = re.match(r"\s*(\d+)", v.get("vnumber") or "")      # "3", and "3-4" or "3a" count as verse 3
                vn = int(m.group(1)) if m else vi + 1
                pb.add(num, cn, vn, _verse_inner_text(v))
    return pb


# ---- OSIS --------------------------------------------------------------------------------------------

def parse_osis(data: bytes) -> ParsedBible:
    root = _xml(data)
    pb = ParsedBible()
    for el in root.iter():
        n = _local(el.tag)
        if n == "osistext":
            pb.short = el.get("osisIDWork") or ""
            pb.lang_code = el.get("{http://www.w3.org/XML/1998/namespace}lang") or el.get("lang") or ""
        elif n == "title" and not pb.name and el.getparent() is not None and _local(el.getparent().tag) == "work":
            pb.name = "".join(el.itertext()).strip()
    state = {"ref": None, "container": False, "buf": [], "open_ended": False}

    def ref_of(osis_id: str) -> Optional[tuple[int, int, int]]:
        first = (osis_id or "").split(" ")[0]
        parts = first.rsplit(":", 1)[-1].split(".")           # "KJV:Ps.1.1": the part before the colon names the work
        verse = re.match(r"\d+", parts[2]) if len(parts) >= 3 else None      # "2", and "2!a" (a part of verse 2)
        if verse and parts[0].lower() in OSIS_TO_NUM and parts[1].isdigit():
            return OSIS_TO_NUM[parts[0].lower()], int(parts[1]), int(verse.group())
        return None

    def flush() -> None:
        if state["ref"]:
            pb.add(*state["ref"], "".join(state["buf"]))
        state["buf"] = []

    def on_start(el, name) -> None:
        if name == "lb" and state["ref"]:
            state["buf"].append(" ")            # a line break inside a verse (poetry)
        if name == "chapter" and state["open_ended"]:
            flush()                             # a verse marked only at its start ends where the next chapter starts
            state["ref"] = None
            state["open_ended"] = False
        if name == "verse":
            if el.get("eID"):
                flush()
                state["ref"] = None
                state["open_ended"] = False
            else:
                r = ref_of(el.get("osisID") or el.get("sID") or "")
                if r:
                    flush()
                    state["ref"] = r
                    # <verse osisID="…"/> with nothing in it marks only where the verse starts: its text comes after it
                    start_only = el.get("sID") is None and not el.text and len(el) == 0
                    state["container"] = el.get("sID") is None and not start_only
                    state["open_ended"] = start_only

    def on_end(el, name) -> None:
        if name == "verse" and state["container"] and not el.get("eID"):
            flush()
            state["ref"] = None
            state["container"] = False

    def on_end_with_space(el, name) -> None:
        if name in ("l", "lg", "p") and state["ref"]:
            state["buf"].append(" ")        # poetry lines and paragraphs inside a verse
        on_end(el, name)

    _walk_milestones(root, on_start, on_end_with_space, lambda t: state["buf"].append(t) if state["ref"] else None)
    flush()
    return pb


# ---- USX (also inside .rvbible) and USFX --------------------------------------------------------------

def parse_usx(data: bytes, pb: Optional[ParsedBible] = None) -> ParsedBible:
    """One USX book (2.x with <verse number>, 3.x with <verse sid> and <verse eid>)."""
    pb = pb or ParsedBible()
    root = _xml(data)
    st = {"book": 0, "chapter": 0, "verse": 0, "buf": [], "open": False}

    def flush() -> None:
        if st["book"] and st["chapter"] and st["verse"]:
            pb.add(st["book"], st["chapter"], st["verse"], "".join(st["buf"]))
        st["buf"] = []

    def on_start(el, name) -> None:
        if name == "book":
            st["book"] = book_number(el.get("code") or "")
        elif name == "chapter" and (el.get("number") or el.get("sid")):
            flush()
            st["verse"] = 0
            try:
                st["chapter"] = int(el.get("number") or el.get("sid").split(".")[-1].split()[-1])
            except (TypeError, ValueError):
                st["chapter"] += 1
        elif name == "verse":
            if el.get("eid"):
                flush()
                st["verse"] = 0
            else:
                flush()
                m = re.match(r"\s*(\d+)", el.get("number") or (el.get("sid") or "").split(":")[-1])
                st["verse"] = int(m.group(1)) if m else 0

    def on_text(t) -> None:
        if st["verse"]:
            st["buf"].append(t)

    def on_end(el, name) -> None:
        if name == "para" and st["verse"]:
            st["buf"].append(" ")       # the end of a paragraph or poetry line: a space, not glued words

    _walk_milestones(root, on_start, on_end, on_text, _usx_heading)
    flush()
    return pb


def parse_usfx(data: bytes) -> ParsedBible:
    pb = ParsedBible()
    root = _xml(data)
    st = {"book": 0, "chapter": 0, "verse": 0, "buf": []}

    def flush() -> None:
        if st["book"] and st["chapter"] and st["verse"]:
            pb.add(st["book"], st["chapter"], st["verse"], "".join(st["buf"]))
        st["buf"] = []

    def on_start(el, name) -> None:
        if name == "book":
            flush()
            st["book"], st["chapter"], st["verse"] = book_number(el.get("id") or ""), 0, 0
        elif name == "c":
            flush()
            st["verse"] = 0
            st["chapter"] = int(el.get("id")) if (el.get("id") or "").isdigit() else st["chapter"] + 1
        elif name == "v":
            flush()
            m = re.match(r"\s*(\d+)", el.get("id") or "")
            st["verse"] = int(m.group(1)) if m else 0
        elif name == "ve":
            flush()
            st["verse"] = 0

    def on_end(el, name) -> None:
        if name in ("p", "q", "l", "b", "li") and st["verse"]:
            st["buf"].append(" ")

    _walk_milestones(root, on_start, on_end, lambda t: st["buf"].append(t) if st["verse"] else None,
                     _usfx_heading)
    flush()
    return pb


# ---- reading any file -------------------------------------------------------------------------------

def _base(name: str) -> str:
    return name.replace("\\", "/").rsplit("/", 1)[-1]


def _member(zf: zipfile.ZipFile, wanted: str) -> bytes:
    """A file of the zip by its name, also when the zip has everything inside a folder."""
    names = [n for n in zf.namelist() if not _ignored(n) and _base(n) == wanted]
    if not names:
        raise KeyError(wanted)
    return zf.read(min(names, key=lambda n: n.count("/")))


def _from_zip(data: bytes, _depth: int = 0) -> ParsedBible:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise BibleError("This file is not a valid zip file.")
    if sum(i.file_size for i in zf.infolist()) > MAX_FILE:
        raise BibleError("This zip file is too big to be a Bible.")
    names = [n for n in zf.namelist() if not _ignored(n)]
    usx = sorted(n for n in names if n.lower().endswith(".usx"))
    if usx:
        pb = ParsedBible()
        for n in usx:
            try:
                parse_usx(zf.read(n), pb)
            except Exception:
                continue          # one damaged book file: the others are still read (a Bible with too few books is refused)
        _read_pp_metadata(zf, pb)
        return pb
    if any(n.lower().endswith((".usfm", ".sfm", ".usf")) for n in names):
        return usfm.parse_zip(data)
    # any other Bible file in the zip: the first one that reads as a Bible (a copyright or settings file is passed over)
    kinds = (".xml", ".osis", ".json", ".rvbible", ".zip")
    for n in sorted((n for n in names if n.lower().endswith(kinds)), key=lambda n: kinds.index("." + n.lower().rsplit(".", 1)[1])):
        if _base(n).lower().startswith(("metadata", "rvmetadata")):
            continue
        if n.lower().endswith((".rvbible", ".zip")) and _depth >= 1:
            continue                      # a zip in a zip in a zip is not followed
        try:
            pb = _from_zip(zf.read(n), _depth + 1) if n.lower().endswith((".rvbible", ".zip")) else parse_bytes(zf.read(n), n)
        except Exception:
            continue
        if pb.verse_count:
            return pb
    raise BibleError("There is no Bible text in this zip file.")


def _read_pp_metadata(zf: zipfile.ZipFile, pb: ParsedBible) -> None:
    """Name, short name and language from a ProPresenter .rvbible."""
    try:
        rv = etree.fromstring(_member(zf, "rvmetadata.xml"), _parser())
        pb.name = (rv.findtext("name") or "").strip()
        pb.short = (rv.findtext("displayAbbreviation") or rv.findtext("abbreviation") or "").strip()
    except Exception:
        pass
    try:
        meta = etree.fromstring(_member(zf, "metadata.xml"), _parser())
        pb.lang_code = (meta.findtext(".//language/iso") or "").strip()
        pb.language = (meta.findtext(".//language/name") or "").strip()
        pb.direction = "rtl" if (meta.findtext(".//language/scriptDirection") or "").lower() == "rtl" else "ltr"
        for b in meta.iterfind(".//bookNames/book"):
            num = book_number(b.get("code") or "")
            if num:
                pb.book_names[num] = (b.findtext("long") or "", b.findtext("short") or "", b.findtext("abbr") or "")
        if not pb.name:
            pb.name = (meta.findtext(".//identification/name") or "").strip()
    except Exception:
        pass


def parse_bytes(data: bytes, filename: str) -> ParsedBible:
    low = filename.lower()
    if low.endswith((".zip", ".rvbible")) or data[:2] == b"PK":
        return _from_zip(data)
    if low.endswith(".json"):
        try:
            return getbible.decode(json.loads(data.decode("utf-8-sig")))
        except ValueError:
            raise BibleError("This JSON file could not be read.")
    if low.endswith((".usfm", ".sfm", ".usf")):
        pb = ParsedBible()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("latin-1")       # as for the books of a zip: an old file, not a damaged one
        usfm.parse_book(text, pb)
        return pb
    head = data[:4096].decode("utf-8", errors="ignore").lower()
    if "<xmlbible" in head or "<biblebook" in head:
        return parse_zefania(data)
    if "<osis" in head:
        return parse_osis(data)
    if "<usfx" in head:
        return parse_usfx(data)
    if "<usx" in head:
        return parse_usx(data)
    # not found in the first lines as plain text: a UTF-16 file, or a long comment before the Bible starts
    root = _root_name(data)
    if root in ("xmlbible", "biblebook"):
        return parse_zefania(data)
    if root == "osis":
        return parse_osis(data)
    if root == "usfx":
        return parse_usfx(data)
    if root == "usx":
        return parse_usx(data)
    raise BibleError("This file is not a Bible file Bible Importer can read.")


def _root_name(data: bytes) -> str:
    """The name of the outermost XML element in lower case, or "" when this is not XML."""
    try:
        for _event, el in etree.iterparse(io.BytesIO(data), events=("start",), resolve_entities=False, no_network=True,
                                          huge_tree=False):
            return _local(el.tag).lower() if isinstance(el.tag, str) else ""
    except (etree.LxmlError, ValueError, TypeError):
        pass
    return ""


def read_files(paths: Iterable[Path]) -> ParsedBible:
    """One Bible from one file, or from several (for example one USFM or USX file per book)."""
    paths = [Path(p) for p in paths]
    if not paths:
        raise BibleError("No file was chosen.")
    result: Optional[ParsedBible] = None
    first_named_by_file = False
    for p in paths:
        try:
            if p.stat().st_size > MAX_FILE:
                raise BibleError(f"{p.name} is too big to be a Bible.")
            pb = parse_bytes(p.read_bytes(), p.name)
        except OSError:
            raise BibleError(f"{p.name} could not be opened.")
        except BibleError:
            raise
        except (Exception, RecursionError):         # a damaged file is a plain message, never a Python error
            raise BibleError(f"{p.name} is damaged or not a Bible file Bible Importer can read.")
        pb.name, pb.short = xml_safe(pb.name), xml_safe(pb.short)
        if result is None:
            first_named_by_file = not pb.name
        if not pb.name:
            pb.name = p.stem
        if not pb.short:
            pb.short = re.sub(r"[^A-Za-z0-9]", "", p.stem).upper()[:8] or "BIBLE"
        if result is None:
            result = pb
            continue
        clash = same = 0
        for b, chapters in pb.verses.items():       # more files of the same Bible: put the books together
            for c, vs in chapters.items():
                for v, t in vs.items():
                    old = result.verses.get(b, {}).get(c, {}).get(v)
                    if old is None:
                        result.add(b, c, v, t)
                    elif old == t:
                        same += 1               # the same file twice, or two files with the same book: kept once
                    else:
                        clash += 1
        if clash:
            # the same verses with other words: another translation. Putting them together would make one Bible
            # with two texts in every verse.
            raise BibleError(f"{p.name} looks like a different Bible than {paths[0].name}. Add Bibles one at a time "
                             "(several files together are only for one Bible that comes as a file for each book).")
    assert result is not None
    if len(paths) > 1 and first_named_by_file:
        # a Bible in a file for each book: named after its folder, not after its first book ("40-MATeng-web")
        folder = paths[0].resolve().parent.name
        if folder:
            result.name = xml_safe(folder)
            result.short = re.sub(r"[^A-Za-z0-9]", "", folder).upper()[:8] or result.short
    result.validate()
    return result
