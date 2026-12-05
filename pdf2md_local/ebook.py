"""E-books to Markdown: EPUB through Pandoc; MOBI, AZW3 and FB2 through Calibre's `ebook-convert` first.

An EPUB is a zip of XHTML documents, so its text, headings, tables, images and MathML maths are read directly: no
OCR, no model and no GPU. Each document in the reading order (the spine) is converted on its own with Pandoc, then the
same finishing steps as for PDFs run: maths is normalised and checked, the book is split into chapter notes at the
EPUB's own table of contents, figures become embeds, links between documents become links between notes, and
nothing is overwritten.

The archive is untrusted: nothing is extracted by its own paths, sizes are limited, Pandoc runs with --sandbox, and
DRM-protected books are refused with a clear message.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import html.parser
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree as ET

from pdf2md_local.latex import normalize_math, validate_document
from pdf2md_local.notes import (
    OUTLINE_CHAPTER, _shift_headings, _title_key, _outline_title, render_index, render_note, safe_name, split_book,
    strip_page_markers, to_plain, unique_dir, unique_path, yaml_str, tidy_body,
)

EPUB_SUFFIXES = {".epub"}
CALIBRE_SUFFIXES = {".mobi", ".azw", ".azw3", ".fb2", ".fbz", ".prc"}
EBOOK_SUFFIXES = EPUB_SUFFIXES | CALIBRE_SUFFIXES

MIN_PANDOC = (2, 15)                    # --sandbox
MAX_MEMBERS = 20000
MAX_DOC_BYTES = 64 * 1024 * 1024       # one XHTML document
MAX_IMAGE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
PANDOC_TIMEOUT = 300
CALIBRE_TIMEOUT = 900
PANDOC_TO = ("markdown_strict+tex_math_dollars+pipe_tables+footnotes+backtick_code_blocks+fenced_code_attributes"
             "+strikeout+raw_html")
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/svg+xml": ".svg",
               "image/webp": ".webp"}

TOP_MARK = "PDF2MDTOP"                         # links to these tokens go to the note itself
DOC_MARK = "<!-- pdf2md:page={} -->"          # one per spine document: the PDF page marker, so shared code works
TOC_MARK = "<!-- pdf2md:toc={} -->"
TOC_LINE = re.compile(r"^<!-- pdf2md:toc=(\d+) -->[ \t]*$")
DOC_LINE = re.compile(r"^<!-- pdf2md:page=(\d+) -->[ \t]*$")
ID_TOKEN = re.compile(r"PDF2MDID(\d+)Z")
TOC_TOKEN = re.compile(r"PDF2MDTOC(\d+)Z")

BOILERPLATE = re.compile(
    r"^(?:cover|front ?cover|back ?cover|title ?page|titlepage|half[ -]?title(?: ?page)?|halftitlepage|imprint|"
    r"copyright(?: page)?|uncopyright|colophon|dedication|epigraphs?|(?:table of )?contents|toc|"
    r"list of (?:illustrations|figures|tables|abbreviations)|about (?:this|the) (?:e-?book|edition|publisher)|"
    r"also by .*|other books by .*|praise for .*|frontispiece|landmarks|reviews?|imprints? page|brief contents|"
    r"welcome|series page|copyright notice)$", re.I)
BACK = re.compile(r"^(?:index|bibliography|references|works cited|glossary|endnotes|notes|footnotes|"
                  r"appendix(?:es)?\b.*|appendices|about the authors?|acknowledg(?:e)?ments|citing|citation|how to cite|"
                  r"contributing|licen[cs]e|changelog|further reading|references and further reading)$", re.I)
WRAPPER_TITLE = re.compile(r"^(?:part|book|volume|vol\.|section)\b", re.I)


# ----------------------------------------------------------------------------
# Tools
# ----------------------------------------------------------------------------
def _version(exe: str) -> tuple[int, ...] | None:
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", r.stdout or "")
    return tuple(int(x) for x in m.groups() if x is not None) if m else None


def find_pandoc() -> str | None:
    """$PDF2MD_PANDOC, `pandoc` on PATH, or the copy bundled with the `pypandoc_binary` package (the [ebook] extra)."""
    candidates = [os.environ.get("PDF2MD_PANDOC"), shutil.which("pandoc")]
    try:
        import pypandoc  # type: ignore  # noqa: PLC0415
        candidates.append(str(Path(pypandoc.__file__).with_name("files") / ("pandoc.exe" if os.name == "nt" else "pandoc")))
    except Exception:  # noqa: BLE001  (optional)
        pass
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            v = _version(c)
            if v and v[:2] >= MIN_PANDOC:
                return c
    return None


def find_ebook_convert() -> str | None:
    """Calibre's converter: $PDF2MD_EBOOK_CONVERT, PATH, or its usual install places."""
    candidates = [os.environ.get("PDF2MD_EBOOK_CONVERT"), shutil.which("ebook-convert"), "/opt/calibre/ebook-convert",
                  "/Applications/calibre.app/Contents/MacOS/ebook-convert",
                  r"C:\Program Files\Calibre2\ebook-convert.exe", r"C:\Program Files (x86)\Calibre2\ebook-convert.exe"]
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return c
    return None


PANDOC_FIX = ("install Pandoc (https://pandoc.org/installing.html, or your package manager), or reinstall pdf2md with "
              "the ebook extra: uv tool install --force \"pdf2md-local[ebook] @ git+https://github.com/jyothisable/pdf2md-local\"")
CALIBRE_FIX = "install Calibre (https://calibre-ebook.com/download), which provides ebook-convert"


def status_checks() -> list[dict]:
    """Extra rows for `pdf2md check`; not required for PDFs."""
    pandoc = find_pandoc()
    calibre = find_ebook_convert()
    return [
        {"id": "pandoc", "ok": pandoc is not None, "required": False,
         "detail": f"Pandoc for e-books (EPUB): {pandoc}" if pandoc else "Pandoc for e-books (EPUB)",
         "fix": PANDOC_FIX},
        {"id": "ebook-convert", "ok": calibre is not None, "required": False,
         "detail": f"Calibre ebook-convert for MOBI, AZW3 and FB2: {calibre}" if calibre
         else "Calibre ebook-convert for MOBI, AZW3 and FB2", "fix": CALIBRE_FIX},
    ]


# ----------------------------------------------------------------------------
# Reading the EPUB container
# ----------------------------------------------------------------------------
class EbookError(Exception):
    pass


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _resolve(base_dir: str, href: str) -> str | None:
    """A zip path for a relative reference, or None if it leaves the archive or is not a local reference."""
    href = href.strip()
    if not href or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", href) or href.startswith("//"):
        return None
    path = urllib.parse.unquote(href.split("#", 1)[0])
    if not path:
        return None
    p = posixpath.normpath(posixpath.join(base_dir, path)) if not path.startswith("/") else posixpath.normpath(path[1:])
    if p.startswith("../") or p == ".." or p.startswith("/"):
        return None
    return p


class _NavParser(html.parser.HTMLParser):
    """The EPUB 3 navigation document's table of contents: nested <ol><li><a href> as (level, title, href)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.entries: list[tuple[int, str, str]] = []
        self.in_toc = 0             # depth of <nav> elements while inside the toc nav
        self.depth = 0              # <ol> depth inside the toc nav
        self.link: list | None = None
        self.navs = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "nav":
            self.navs += 1
            kind = (a.get("epub:type") or "") + " " + (a.get("role") or "")
            if self.in_toc:
                self.in_toc += 1
            elif re.search(r"\b(?:toc|doc-toc)\b", kind):
                self.in_toc = 1
        elif self.in_toc and tag == "ol":
            self.depth += 1
        elif self.in_toc and tag in ("a", "span") and self.link is None:
            self.link = [self.depth, [], a.get("href") or ""]

    def handle_endtag(self, tag):
        if tag == "nav" and self.in_toc:
            self.in_toc -= 1
        elif self.in_toc and tag == "ol":
            self.depth -= 1
        elif self.in_toc and tag in ("a", "span") and self.link is not None:
            level, text, href = self.link
            title = " ".join("".join(text).split())
            if title:
                self.entries.append((max(1, level), title, href))
            self.link = None

    def handle_data(self, data):
        if self.link is not None:
            self.link[1].append(data)


def _decode(raw: bytes) -> str:
    head = raw[:1024].decode("ascii", "replace")
    m = re.search(r"""encoding\s*=\s*["']([\w.-]+)["']""", head) or re.search(r"""charset\s*=\s*["']?([\w.-]+)""", head)
    for enc in ([m.group(1)] if m else []) + ["utf-8", "cp1252"]:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


class Epub:
    def __init__(self, path: Path) -> None:
        try:
            self.zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise EbookError(f"not a readable EPUB (zip) file: {exc}") from exc
        infos = self.zip.infolist()
        if len(infos) > MAX_MEMBERS:
            raise EbookError(f"the EPUB has {len(infos)} files; at most {MAX_MEMBERS} are read")
        if sum(i.file_size for i in infos) > MAX_TOTAL_BYTES:
            raise EbookError("the EPUB is larger than 2 GB uncompressed")
        self.names = {i.filename: i for i in infos}
        container = self._xml("META-INF/container.xml")
        root = next((e.get("full-path") for e in container.iter() if _local(e.tag) == "rootfile" and e.get("full-path")), None)
        if not root or root not in self.names:
            raise EbookError("the EPUB has no package document (META-INF/container.xml)")
        self.opf_path = root
        self.opf_dir = posixpath.dirname(root)
        self._check_drm()
        opf = self._xml(root)
        self.title = self.author = None
        self.manifest: dict[str, dict] = {}
        spine_ids: list[tuple[str, bool]] = []
        toc_id = None
        for e in opf.iter():
            tag = _local(e.tag)
            if tag == "title" and self.title is None and (e.text or "").strip():
                self.title = " ".join(e.text.split())
            elif tag == "creator" and self.author is None and (e.text or "").strip():
                self.author = " ".join(e.text.split())
            elif tag == "item" and e.get("id") and e.get("href"):
                p = _resolve(self.opf_dir, e.get("href"))
                if p:
                    self.manifest[e.get("id")] = {"path": p, "type": (e.get("media-type") or "").lower(),
                                                  "props": (e.get("properties") or "").split()}
            elif tag == "spine":
                toc_id = e.get("toc")
            elif tag == "itemref" and e.get("idref"):
                spine_ids.append((e.get("idref"), (e.get("linear") or "yes").lower() != "no"))
        docs = [(self.manifest[i]["path"], linear) for i, linear in spine_ids
                if i in self.manifest and self.manifest[i]["path"] in self.names
                and self.manifest[i]["type"] in ("application/xhtml+xml", "text/html", "application/x-dtbook+xml", "")]
        # linear documents in reading order, then the non-linear ones (notes, pop-ups) at the end
        self.spine = [p for p, linear in docs if linear] + [p for p, linear in docs if not linear]
        seen: set[str] = set()
        self.spine = [p for p in self.spine if not (p in seen or seen.add(p))]
        if not self.spine:
            raise EbookError("the EPUB has no readable documents in its spine")
        self.types = {m["path"]: m["type"] for m in self.manifest.values()}
        self.toc = self._read_toc(toc_id)

    def _xml(self, name: str) -> ET.Element:
        try:
            return ET.fromstring(self.read(name))
        except ET.ParseError as exc:
            raise EbookError(f"{name} is not well-formed XML: {exc}") from exc

    def read(self, name: str, limit: int = MAX_DOC_BYTES) -> bytes:
        info = self.names.get(name)
        if info is None:
            raise EbookError(f"missing file in the EPUB: {name}")
        if info.file_size > limit:
            raise EbookError(f"{name} is larger than {limit // (1024 * 1024)} MB")
        with self.zip.open(info) as f:
            data = f.read(limit + 1)
        if len(data) > limit:
            raise EbookError(f"{name} is larger than {limit // (1024 * 1024)} MB")
        return data

    def _check_drm(self) -> None:
        if "META-INF/rights.xml" in self.names:
            raise EbookError("this EPUB is DRM-protected (META-INF/rights.xml); only DRM-free books can be converted")
        if "META-INF/encryption.xml" not in self.names:
            return
        enc = self._xml("META-INF/encryption.xml")
        fonts = ("http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC")
        for data in (e for e in enc.iter() if _local(e.tag) == "EncryptedData"):
            method = next((m.get("Algorithm") for m in data.iter() if _local(m.tag) == "EncryptionMethod"), "")
            uri = next((c.get("URI") for c in data.iter() if _local(c.tag) == "CipherReference"), "") or ""
            if method not in fonts and not re.search(r"\.(?:otf|ttf|woff2?)$", uri, re.I):
                raise EbookError("this EPUB is DRM-protected (encrypted content); only DRM-free books can be converted")

    def _read_toc(self, toc_id: str | None) -> list[dict]:
        """[{level, title, doc, anchor}] from the EPUB 3 nav document, else the EPUB 2 NCX."""
        raw: list[tuple[int, str, str, str]] = []        # level, title, href, base dir
        nav = next((m for m in self.manifest.values() if "nav" in m["props"]), None)
        if nav and nav["path"] in self.names:
            p = _NavParser()
            try:
                p.feed(_decode(self.read(nav["path"])))
            except EbookError:
                pass
            raw = [(lvl, t, h, posixpath.dirname(nav["path"])) for lvl, t, h in p.entries]
        if not raw:
            ncx = self.manifest.get(toc_id or "") or next(
                (m for m in self.manifest.values() if m["type"] == "application/x-dtbncx+xml"), None)
            if ncx and ncx["path"] in self.names:
                try:
                    root = self._xml(ncx["path"])
                except EbookError:
                    root = None

                def walk(el: ET.Element, level: int) -> None:
                    for np in el:
                        if _local(np.tag) != "navPoint":
                            continue
                        label = next((t for t in np.iter() if _local(t.tag) == "text"), None)
                        content = next((c for c in np if _local(c.tag) == "content"), None)
                        title = " ".join("".join(label.itertext()).split()) if label is not None else ""
                        if title and content is not None and content.get("src"):
                            raw.append((level, title, content.get("src"), posixpath.dirname(ncx["path"])))
                        walk(np, level + 1)

                if root is not None:
                    nav_map = next((e for e in root.iter() if _local(e.tag) == "navMap"), None)
                    if nav_map is not None:
                        walk(nav_map, 1)
        toc = []
        index = {p: i for i, p in enumerate(self.spine)}
        for level, title, href, base in raw:
            doc = _resolve(base, href)
            if doc not in index:
                continue
            frag = urllib.parse.unquote(href.split("#", 1)[1]) if "#" in href else None
            toc.append({"level": level, "title": title, "doc": index[doc], "anchor": frag or None})
        return toc


# ----------------------------------------------------------------------------
# One document -> Markdown
# ----------------------------------------------------------------------------
_START_ID = re.compile(r"<([a-zA-Z][\w:.-]*)\b((?:[^<>\"']|\"[^\"]*\"|'[^']*')*?)\bid\s*=\s*([\"'])(.*?)\3"
                       r"((?:[^<>\"']|\"[^\"]*\"|'[^']*')*?)(/?)>", re.S)
_VOID = {"img", "br", "hr", "input", "meta", "link", "col", "area", "source", "wbr", "image"}
_BEFORE = {"table", "thead", "tbody", "tfoot", "tr", "ol", "ul", "dl", "colgroup", "html", "body", "head"}
_NO_TOKEN = {"math", "m:math", "svg", "title", "style", "script", "pre", "code", "mi", "mo", "mn", "mrow"}
_NOTE_TYPE = re.compile(r"""(?:epub:type|role)\s*=\s*["'][^"']*\b(?:doc-)?(?:end|foot|rear)notes?\b""", re.I)
_NOTE_ATTR = re.compile(r"""\s(?:epub:type|role)\s*=\s*(["'])[^"']*\b(?:doc-)?(?:end|foot|rear)notes?\b[^"']*\1""", re.I)
_A_TAG = re.compile(r"<a\b[^>]*>", re.S | re.I)
_NOTE_LINK = re.compile(r"""(?:epub:type|role|class)\s*=\s*["'][^"']*\b(?:noteref|doc-noteref|footnote-ref|backlink|"""
                        r"""doc-backlink|footnote-back)\b""", re.I)
_HREF = re.compile(r"""\bhref\s*=\s*(["'])(.*?)\1""", re.S)
_SVG_IMAGE = re.compile(r"<svg\b[^>]*>.*?<image\b[^>]*?\b(?:xlink:)?href\s*=\s*([\"'])(.*?)\1.*?</svg>", re.S | re.I)
_IMG_SRC = re.compile(r"""(<img\b[^>]*?\bsrc\s*=\s*)(["'])(.*?)\2""", re.S | re.I)


def prepare_html(text: str, doc_dir: str, targets: dict[str, int], toc_ids: dict[str, int],
                 image_name: "callable") -> str:
    """Mark linked and contents-listed ids with plain-text tokens and point images at their asset names."""
    text = re.sub(r"<head\b.*?</head>", "", text, count=1, flags=re.S | re.I)
    text = _SVG_IMAGE.sub(lambda m: f'<img src="{m.group(2)}" alt=""/>', text)

    def img(m: re.Match) -> str:
        name = image_name(_resolve(doc_dir, html.unescape(m.group(3))))
        return f"{m.group(1)}{m.group(2)}{name or ''}{m.group(2)}" if name else m.group(0)

    text = _IMG_SRC.sub(img, text)

    def mark(m: re.Match) -> str:
        tag, ident, closing = m.group(1).lower(), html.unescape(m.group(4)), m.group(6)
        tokens = ""
        if ident in toc_ids:
            tokens += f"PDF2MDTOC{toc_ids[ident]}Z"
        if ident in targets:
            tokens += f"PDF2MDID{targets[ident]}Z"
        if not tokens or tag in _NO_TOKEN:
            return m.group(0)
        if tag in _BEFORE:
            return f"<p>{tokens}</p>" + m.group(0)
        if closing or tag in _VOID:
            return m.group(0) + tokens
        return m.group(0) + tokens

    # notes cited from other documents (endnotes): Pandoc drops note-typed elements it cannot attach to a reference
    # in the same document, so they become ordinary content here
    if any(_NOTE_TYPE.search(m.group(0)) for m in _START_ID.finditer(text) if html.unescape(m.group(4)) in targets):
        text = re.sub(r"""<[a-zA-Z][^<>]*>""", lambda m: _NOTE_ATTR.sub("", m.group(0)) if _NOTE_TYPE.search(m.group(0))
                      else m.group(0), text)
    return _START_ID.sub(mark, text)


def run_pandoc(pandoc: str, text: str) -> str:
    try:
        r = subprocess.run([pandoc, "--sandbox", "-f", "html+epub_html_exts", "-t", PANDOC_TO, "--wrap=none"],
                           input=text, capture_output=True, text=True, encoding="utf-8", timeout=PANDOC_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise EbookError("Pandoc took too long on one document") from exc
    if r.returncode != 0:
        raise EbookError(f"Pandoc failed: {(r.stderr or '').strip()[:400]}")
    return r.stdout


_MD_IMAGE = re.compile(r"!\[((?:[^\[\]\\]|\\.)*)\]\(<?([^()\s<>]+)>?(?:\s+\"[^\"]*\")?\)")
_FOOT = re.compile(r"\[\^([^\]\s]+)\]")
_RAW_IMG = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*(["'])([^"']+)\1[^>]*>""", re.I)


_RAW_A = re.compile(r"<a\b[^>]*?\bhref\s*=\s*([\"'])(.*?)\1[^>]*>(.*?)</a>", re.S | re.I)
_RAW_SPAN = re.compile(r"</?(?:span|abbr|cite|small|bdi|data|time|ruby|rb|rp|rt)\b[^>]*>", re.I)


def _raw_inline_html(text: str) -> str:
    """Inline HTML Pandoc keeps for its attributes: links become Markdown links, wrappers go."""
    text = _RAW_A.sub(lambda m: f"[{_RAW_SPAN.sub('', m.group(3)).strip()}]({html.unescape(m.group(2))})", text)
    return _RAW_SPAN.sub("", text)


_WRAP_TAG = re.compile(r"</?(?:div|figure|figcaption|section|article|aside|header|footer|main|nav|center|"
                       r"p|blockquote)\b[^>]*>", re.I)
_RAW_H = re.compile(r"<h([1-6])\b[^>]*>(.*?)</h\1>", re.I | re.S)
_EMPH_HEADING = re.compile(r"^(#{1,6} +)(\*{1,3}|_{1,3})(?=\S)(.+?)(?<=\S)\2([ \t]*(?:\^[\w-]+|PDF2MD\w+)?)[ \t]*$", re.M)


def _unwrap_blocks(text: str) -> str:
    """Block HTML that Pandoc keeps for its attributes (<figure>, <div class=...>, <h6 id=...> captions): Obsidian
    does not render Markdown or embeds inside an HTML block, so the wrappers go and the content stays."""
    tables: list[str] = []

    def keep(m: re.Match) -> str:               # an HTML table stays exactly as it is (no blank lines inside)
        tables.append(m.group(0))
        return f"\x00T{len(tables) - 1}\x00"

    text = re.sub(r"<table\b.*?</table>", keep, text, flags=re.S | re.I)
    text = _RAW_H.sub(lambda m: "\n\n" + re.sub(r"\s+", " ", m.group(2)).strip() + "\n\n", text)
    text = _WRAP_TAG.sub("\n", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"\x00T(\d+)\x00", lambda m: tables[int(m.group(1))], text)
    return _EMPH_HEADING.sub(r"\1\3\4", text)


def _outside_code(md: str, fn) -> str:
    parts, last, out = [], 0, []
    for m in re.finditer(r"^([ \t]*)(`{3,}|~{3,}).*?^\1\2[ \t]*$", md, flags=re.S | re.M):
        out.append(fn(md[last:m.start()]))
        out.append(m.group(0))
        last = m.end()
    out.append(fn(md[last:]))
    return "".join(out)


def finish_document(md: str, k: int, assets: set[str]) -> str:
    """Pandoc's Markdown for one document -> house style: figures as embeds, per-document footnote names,
    tokens alone on a line kept on their own line."""
    md = _MD_IMAGE.sub(lambda m: f"![[{urllib.parse.unquote(m.group(2))}]]" if urllib.parse.unquote(m.group(2)) in assets
                       else m.group(0), md)
    md = re.sub(r"^([ \t]*(?:`{3,}|~{3,}))[ \t]*\{([^}\n]*)\}[ \t]*$", lambda m: m.group(1) + next(
        (c.lstrip(".") for c in m.group(2).split() if c.startswith(".") and c != ".sourceCode"), ""), md, flags=re.M)
    md = re.sub(r"^([ \t]*(?:`{3,}|~{3,})) +(\w[\w+#.-]*)[ \t]*$", r"\1\2", md, flags=re.M)
    md = _outside_code(md, _raw_inline_html)
    md = _outside_code(md, _unwrap_blocks)
    # "1.  TOKEN" + blank + indented paragraph (an id on <li>): the paragraph joins its list marker
    md = re.sub(r"^([ \t]*(?:\d+[.)]|[-*+])[ \t]+)((?:PDF2MD(?:ID|TOC)\d+Z)+)[ \t]*\n[ \t]*\n[ \t]+(\S[^\n]*)$",
                r"\1\2\3", md, flags=re.M)
    md = _RAW_IMG.sub(lambda m: f"![[{m.group(2)}]]" if m.group(2) in assets else m.group(0), md)
    md = _FOOT.sub(lambda m: f"[^d{k}-{m.group(1)}]", md)
    out = []
    for line in md.split("\n"):
        toks = TOC_TOKEN.findall(line)
        if toks:                       # a contents anchor: a cut marker on its own line before the block
            out.extend(TOC_MARK.format(n) for n in toks)
            out.append("")
            line = TOC_TOKEN.sub("", line)
            if not line.strip():
                continue
        out.append(line)
    return "\n".join(out)


# ----------------------------------------------------------------------------
# Splitting at the table of contents
# ----------------------------------------------------------------------------
def _text_between(lines: list[str], a: int, b: int) -> int:
    body = "\n".join(l for l in lines[a:b] if not DOC_LINE.match(l) and not TOC_LINE.match(l))
    body = ID_TOKEN.sub("", body)
    return len(re.sub(r"\s+", "", re.sub(r"^#+ ", "", body, flags=re.M)))


def _units(toc: list[dict], pos: dict[int, int], lines: list[str]) -> list[tuple[dict, int]]:
    """Chapter-level entries with their start line. An entry whose children are in other documents and whose own
    text is short (a half-title or a Part page) is a wrapper: its children are the chapters and its own page opens
    the first of them."""
    out: list[tuple[dict, int]] = []

    def kids(i: int) -> list[int]:
        lvl = toc[i]["level"]
        if i + 1 >= len(toc) or toc[i + 1]["level"] <= lvl:
            return []
        child, res = toc[i + 1]["level"], []
        for j in range(i + 1, len(toc)):
            if toc[j]["level"] <= lvl:
                break
            if toc[j]["level"] == child:
                res.append(j)
        return res

    def subtree(i: int) -> list[int]:
        res = []
        for j in range(i + 1, len(toc)):
            if toc[j]["level"] <= toc[i]["level"]:
                break
            res.append(j)
        return res

    def walk(idx: list[int], carry: int | None) -> None:
        for n, i in enumerate(idx):
            start = pos.get(i)
            if start is None:
                continue
            if carry is not None and n == 0:
                start = min(start, carry)
            c = [j for j in kids(i) if j in pos]
            below = {toc[j]["doc"] for j in subtree(i) if j in pos}
            sections = sum(1 for j in c if re.match(r"^\d+\.\d+", toc[j]["title"]))
            numbered_title = bool(OUTLINE_CHAPTER.match(_outline_title(toc[i]["title"])))
            if c and sections * 2 < len(c) and not (numbered_title and not WRAPPER_TITLE.match(toc[i]["title"])) \
                    and (len(below - {toc[i]["doc"]}) >= 2 or WRAPPER_TITLE.match(toc[i]["title"])):
                first = pos[c[0]]
                # a titled Part may carry a page or two of introduction; it still opens its first chapter
                limit = 8000 if WRAPPER_TITLE.match(toc[i]["title"]) else 1500
                if first >= pos[i] and _text_between(lines, pos[i], first) < limit:
                    walk(c, start)
                    continue
            out.append((toc[i], start))

    top = min((e["level"] for e in toc), default=1)
    walk([i for i, e in enumerate(toc) if e["level"] == top], None)
    return out


def _drop_title(body: list[str], title: str) -> list[str]:
    """Remove the chapter's own title from the top of its note (it becomes the note's H1): a heading equal to the
    contents title, or a short heading plus the next line or two that together spell it ("I" + "Variation ...")."""
    want = _title_key(title)
    if not want:
        return body
    idx = [i for i, l in enumerate(body[:40]) if l.strip() and not DOC_LINE.match(l) and not TOC_LINE.match(l)]
    for n, i in enumerate(idx[:8]):
        h = re.match(r"^#{1,6} +(.+?)\s*$", ID_TOKEN.sub("", body[i]))
        if not h:
            continue
        acc, used = _title_key(h.group(1)), [i]
        if acc == want:
            return _without(body, used)
        for j in idx[n + 1:n + 3]:
            line = re.sub(r"^#{1,6} +", "", ID_TOKEN.sub("", body[j])).strip()
            if len(line) > 160 or line.startswith(("!", "|", "$", ">")):
                break
            acc += _title_key(line)
            used.append(j)
            if acc == want:
                return _without(body, used)
            if not want.startswith(acc):
                break
    return body


def _without(body: list[str], used: list[int]) -> list[str]:
    """Drop the title lines; links that pointed at them (or at the section that opens with them) point at the note."""
    last = max(used)
    toks = []
    for k in range(last + 1):
        if k in used or (ID_TOKEN.search(body[k]) and not ID_TOKEN.sub("", body[k]).strip()):
            toks += ID_TOKEN.findall(body[k])
    rest = [l for k, l in enumerate(body) if k not in used
            and not (k < last and ID_TOKEN.search(l) and not ID_TOKEN.sub("", l).strip())]
    return ([TOP_MARK + "".join(f"PDF2MDID{t}Z" for t in toks)] if toks else []) + rest


TINY = 120          # characters of text: a Part page or a title page, not a chapter


def _demote_h1(body: str) -> str:
    """The note's title is its only H1: a level-1 heading left in the body (a Part title) moves down one level, and
    the headings under it with it."""
    lines, in_code = body.split("\n"), False
    heads = []
    for i, l in enumerate(lines):
        if _FENCE.match(l):
            in_code = not in_code
        elif not in_code and re.match(r"^#{1,6} \S", l):
            heads.append(i)
    if not any(lines[i].startswith("# ") for i in heads):
        return body
    for i in heads:
        if not lines[i].startswith("######"):
            lines[i] = "#" + lines[i]
    return "\n".join(lines)


def _promote_toc_headings(lines: list[str], toc: list[dict], pos: dict[int, int | None],
                          kept: list[tuple[dict, int]]) -> None:
    """Some e-books (often MOBI/AZW3 through Calibre) style their section titles as plain or quoted paragraphs. A
    contents entry whose title is the first text at its target becomes a heading, one level per level below its
    chapter. Lines that already are headings are left alone."""
    starts = [(start, e["level"]) for e, start in kept]
    units = {id(e) for e, _ in kept}
    for i, e in enumerate(toc):
        p = pos.get(i)
        if p is None or id(e) in units:
            continue
        owner = [lvl for st, lvl in starts if st <= p]
        if not owner or e["level"] <= owner[-1]:
            continue
        want = _title_key(e["title"])
        if not want:
            continue
        seen = 0
        for j in range(p, min(len(lines), p + 40)):
            line = lines[j]
            if not line.strip() or DOC_LINE.match(line) or TOC_LINE.match(line) or not ID_TOKEN.sub("", line).strip():
                continue
            if re.match(r"^#{1,6} ", line):
                break
            toks = ID_TOKEN.findall(line)
            text = re.sub(r"^(?:>[ \t]*)+", "", ID_TOKEN.sub("", line)).strip()
            text = re.sub(r"^(\*{1,3}|_{1,3})(.+?)\1$", r"\2", text).strip()
            if len(text) <= 200 and _title_key(text) == want:
                lines[j] = "#" * min(6, 1 + e["level"] - owner[-1]) + " " + text + "".join(f"PDF2MDID{t}Z" for t in toks)
                break
            seen += 1
            if seen >= 3:
                break


def split_ebook(md: str, toc: list[dict], book_title: str | None = None) -> list[dict] | None:
    """Notes cut at the contents entries: boilerplate before the first chapter is front matter, notes, index and
    appendices after the last chapter are back matter. None without at least two usable entries."""
    lines = md.split("\n")
    doc_at: dict[int, int] = {}
    toc_at: dict[int, int] = {}
    for i, l in enumerate(lines):
        m = DOC_LINE.match(l)
        if m:
            doc_at.setdefault(int(m.group(1)), i)
        m = TOC_LINE.match(l)
        if m:
            toc_at.setdefault(int(m.group(1)), i)
    pos = {}
    for i, e in enumerate(toc):
        p = toc_at.get(i) if e["anchor"] else None
        pos[i] = p if p is not None else doc_at.get(e["doc"])
    units = _units(toc, {i: p for i, p in pos.items() if p is not None}, lines)
    kept: list[tuple[dict, int]] = []
    for e, start in units:
        if not kept or start > kept[-1][1]:
            kept.append((e, start))
    if len(kept) < 2:
        return None
    kinds = []
    titles = [e["title"] for e, _ in kept]
    book_key = _title_key(book_title or "")
    sizes = [_text_between(lines, start, kept[k + 1][1] if k + 1 < len(kept) else len(lines))
             for k, (_, start) in enumerate(kept)]

    def boiler(k: int) -> bool:
        return bool(BOILERPLATE.match(titles[k])) or (bool(book_key) and _title_key(titles[k]) == book_key)

    main = [k for k, t in enumerate(titles) if not boiler(k) and not BACK.match(t) and sizes[k] >= TINY]
    if not main:
        main = [k for k, t in enumerate(titles) if not boiler(k) and not BACK.match(t)]
    if not main:
        return None
    num_at = {k: OUTLINE_CHAPTER.match(_outline_title(t)) for k, t in enumerate(titles)}
    num_idx = [k for k in range(len(titles)) if num_at[k] and not boiler(k) and not BACK.match(titles[k])]
    seq = [int(num_at[k].group(1)) for k in num_idx]
    if len(seq) >= 2 and all(b > a for a, b in zip(seq, seq[1:])):
        # a numbered book: before chapter 1 only Preface-like pages are notes, after the last chapter all is back
        lo, hi = num_idx[0], num_idx[-1]
        kinds = ["front" if k < lo and boiler(k) else "back" if k > hi else "chapter" for k in range(len(titles))]
    else:
        for k, t in enumerate(titles):
            if k < main[0] and boiler(k):
                kinds.append("front")
            elif k > main[-1] and (BACK.match(t) or boiler(k)):
                kinds.append("back")
            else:
                kinds.append("chapter")
    # boilerplate after a Preface (Contents, Acknowledgments page ...) joins the note before it
    first_other = next((k for k, kd in enumerate(kinds) if kd != "front"), len(kinds))
    keep = [k for k in range(len(kept)) if not (kinds[k] == "front" and k > first_other)]
    kept, kinds, sizes = [kept[k] for k in keep], [kinds[k] for k in keep], [sizes[k] for k in keep]
    titles = [e["title"] for e, _ in kept]
    # a near-empty page between chapters (a Part title) opens the next chapter instead of being a note
    merged_kept, merged_kinds, carry = [], [], None
    for k, (e, start) in enumerate(kept):
        if kinds[k] == "chapter" and sizes[k] < TINY and k + 1 < len(kept) and kinds[k + 1] == "chapter":
            carry = start if carry is None else carry
            continue
        merged_kept.append((e, start if carry is None else carry))
        merged_kinds.append(kinds[k])
        carry = None
    kept, kinds = merged_kept, merged_kinds
    titles = [e["title"] for e, _ in kept]
    chapters = [k for k, kd in enumerate(kinds) if kd == "chapter"]
    nums = {k: OUTLINE_CHAPTER.match(_outline_title(titles[k])) for k in chapters}
    seq_nums = [int(m.group(1)) for k in chapters if (m := nums[k])]
    # numbered when at least two chapters carry increasing numbers; unnumbered ones keep their place around them
    numbered = len(seq_nums) >= 2 and all(b > a for a, b in zip(seq_nums, seq_nums[1:]))

    _promote_toc_headings(lines, toc, pos, kept)
    notes: list[dict] = []
    first_main = next(k for k, kd in enumerate(kinds) if kd != "front")
    head_end = kept[first_main][1]
    head = "\n".join(lines[:head_end])
    if strip_page_markers(head + "\n").strip():
        notes.append({"title": "Front matter", "kind": "front", "chapter": None,
                      "body": _demote_h1(head.strip("\n"))})
    for k in range(first_main, len(kept)):
        e, start = kept[k]
        end = kept[k + 1][1] if k + 1 < len(kept) else len(lines)
        body = _drop_title(lines[start:end], e["title"])
        title, chapter, kind = e["title"], None, kinds[k] if kinds[k] != "front" else "chapter"
        if kind == "chapter" and numbered:
            m = nums.get(k)
            if m:
                chapter, title = int(m.group(1)), m.group(2).strip()
            else:
                kind = "extra"            # Preface, Interlude, Afterword ... in a numbered book
        notes.append({"title": title, "kind": kind, "chapter": chapter,
                      "body": _demote_h1(_shift_headings("\n".join(body).strip("\n")))})
    width = max(2, len(str(sum(1 for n in notes if n["kind"] == "chapter"))),
                len(str(max([n["chapter"] for n in notes if n["chapter"]] or [0]))))
    used: set[str] = set()
    seq, back_no, last_no = 0, 90, 0
    for note in notes:
        if note["kind"] == "front":
            stem = "00 Front matter"
        elif note["kind"] == "chapter":
            seq += 1
            last_no = note["chapter"] or seq
            stem = f"{last_no:0{width}d} {safe_name(note['title'])}"
        elif note["kind"] == "extra":       # before chapter 1: "00 Preface"; later: "07a Interlude"
            stem = f"{last_no:0{width}d}{'a' if last_no else ''} {safe_name(note['title'])}"
            note["kind"] = "chapter"
        else:
            stem = f"{back_no} {safe_name(note['title'])}"
            back_no += 1
        while stem.lower() in used:
            stem += " (2)"
        used.add(stem.lower())
        note["file"] = stem
    return notes


# ----------------------------------------------------------------------------
# Links between documents, footnotes
# ----------------------------------------------------------------------------
_LINK = re.compile(r"(?<![!\\])\[((?:[^\[\]\\]|\\.|\[[^\]]*\])*)\]\(<?([^()\s<>]*)>?(?:\s+\"[^\"]*\")?\)")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _heading_text(line: str) -> str:
    t = re.sub(r"^#{1,6} +", "", line).strip()
    t = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", t)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"[*_`]", "", t).replace("\\", "")
    return re.sub(r"[#^|\[\]]", " ", t).strip()


def resolve_targets(notes: list[dict]) -> dict[int, tuple[str, str]]:
    """Remove every id token; return token -> (note file, '#Heading' or '#^ref-N' or '')."""
    found: dict[int, tuple[str, str]] = {}
    for note in notes:
        lines = note["body"].split("\n")
        in_code = False
        for i, line in enumerate(lines):
            if _FENCE.match(line):
                in_code = not in_code
            toks = ID_TOKEN.findall(line)
            if not toks:
                continue
            if line.startswith(TOP_MARK):
                for t in toks:
                    found.setdefault(int(t), (note["file"], ""))
                lines[i] = None
                continue
            line = ID_TOKEN.sub("", line)
            lines[i] = line
            j = i
            if not line.strip():                      # a token alone: it marks the next block
                lines[i] = None
                j = next((x for x in range(i + 1, min(i + 8, len(lines))) if lines[x].strip()
                          and not DOC_LINE.match(lines[x]) and not TOC_LINE.match(lines[x])), i)
            target = lines[j] if lines[j] is not None else ""
            if in_code or j == i and not target.strip():
                where = ""
            elif re.match(r"^#{1,6} ", target):
                where = "#" + _heading_text(ID_TOKEN.sub("", target))
            elif target.lstrip().startswith(("|", "$$", "```", "~~~", "<")):
                where = ""
            else:
                m = re.search(r"\s\^([A-Za-z0-9-]+)\s*$", target)
                if m:
                    ref = m.group(1)
                else:
                    ref = f"ref-{toks[0]}"
                    lines[j] = target.rstrip() + f" ^{ref}"
                where = f"#^{ref}"
            for t in toks:
                found.setdefault(int(t), (note["file"], where))
        note["body"] = "\n".join(l for l in lines if l is not None)
    return found


def rewrite_links(notes: list[dict], doc_paths: list[str], targets: dict[tuple[str, str], int],
                  doc_notes: dict[int, str], found: dict[int, tuple[str, str]], plain: bool, single: bool) -> int:
    """Links between the book's documents (already absolute: "text/ch2.xhtml#x") -> links between notes, or within
    the note. External links stay; links to something outside the book become their text."""
    count = 0
    index = {p: i for i, p in enumerate(doc_paths)}
    for note in notes:
        out, in_code = [], False
        for line in note["body"].split("\n"):
            if _FENCE.match(line):
                in_code = not in_code
            if in_code or "](" not in line:
                out.append(line)
                continue

            def link(m: re.Match) -> str:
                nonlocal count
                label, href = m.group(1), m.group(2)
                if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", href) or href.startswith("//"):
                    return m.group(0)
                doc, _, frag = href.partition("#")
                path, frag = urllib.parse.unquote(doc), urllib.parse.unquote(frag)
                if path not in index:
                    return label
                tok = targets.get((path, frag)) if frag else None
                dest = found.get(tok) if tok is not None else None
                if dest is None:
                    file = doc_notes.get(index[path])
                    dest = (file, "") if file else None
                if dest is None:
                    return label
                file, where = dest
                clean = re.sub(r"[\[\]|]", "", label).strip() or "link"
                count += 1
                if plain:
                    if single or file == note["file"]:
                        return clean
                    return f"[{clean}]({urllib.parse.quote(file + '.md')})"
                if single or file == note["file"]:
                    return f"[[{where}|{clean}]]" if where else clean
                return f"[[{file}{where}|{clean}]]"

            out.append(_LINK.sub(link, line))
        note["body"] = "\n".join(out)
    return count


_FOOTDEF = re.compile(r"^\[\^([^\]\s]+)\]:")


def take_footnotes(notes: list[dict]) -> dict[int, list[list[str]]]:
    """Remove footnote definitions from the bodies; return them by the note that cites them (a document cut in two
    keeps its notes at its end, so they may belong to an earlier note). Callouts and anchors never see them."""
    defs: dict[str, tuple[int, list[str]]] = {}
    for n, note in enumerate(notes):
        lines, keep, i = note["body"].split("\n"), [], 0
        while i < len(lines):
            m = _FOOTDEF.match(lines[i])
            if not m:
                keep.append(lines[i])
                i += 1
                continue
            block = [lines[i]]
            i += 1
            while i < len(lines) and (lines[i].startswith("    ") or (not lines[i].strip() and i + 1 < len(lines)
                                                                        and lines[i + 1].startswith("    "))):
                block.append(lines[i])
                i += 1
            defs[m.group(1)] = (n, block)
        note["body"] = "\n".join(keep)
    placed: dict[int, list[list[str]]] = {}
    for name, (n, block) in defs.items():
        ref = f"[^{name}]"
        owner = next((k for k, note in enumerate(notes) if ref in note["body"]), n)
        placed.setdefault(owner, []).append(block)
    return placed


def put_footnotes(notes: list[dict], placed: dict[int, list[list[str]]]) -> None:
    for k, note in enumerate(notes):
        if placed.get(k):
            note["body"] = note["body"].rstrip("\n") + "\n\n" + "\n\n".join("\n".join(b).rstrip() for b in placed[k])


# ----------------------------------------------------------------------------
# Conversion
# ----------------------------------------------------------------------------
def _calibre_to_epub(src: Path, tmp: Path) -> Path:
    exe = find_ebook_convert()
    if not exe:
        raise EbookError(f"{src.suffix} books need Calibre's ebook-convert: {CALIBRE_FIX}")
    out = tmp / "book.epub"
    print(f"[1/4] Calibre: {src.name} -> EPUB", flush=True)
    try:
        r = subprocess.run([exe, str(src), str(out)], capture_output=True, text=True, timeout=CALIBRE_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise EbookError("Calibre took too long") from exc
    if r.returncode != 0 or not out.is_file():
        msg = (r.stderr or r.stdout or "").strip()
        if re.search(r"DRM", msg):
            raise EbookError("this book is DRM-protected; only DRM-free books can be converted")
        raise EbookError(f"Calibre could not convert the book: {msg.splitlines()[-1] if msg else r.returncode}")
    return out


def convert_ebook(a: argparse.Namespace, src: Path) -> None:
    from pdf2md_local.convert import find_vault_root, run_backup  # noqa: PLC0415  (avoid an import cycle)
    from pdf2md_local.structure import apply_callouts  # noqa: PLC0415
    from pdf2md_local.xref import add_anchors, link_references  # noqa: PLC0415
    t0 = time.time()
    pandoc = find_pandoc()
    if not pandoc:
        sys.exit(f"error: converting e-books needs Pandoc {'.'.join(map(str, MIN_PANDOC))} or newer: {PANDOC_FIX}")
    if a.pages:
        print("warning: --pages applies to PDFs only; the whole e-book is converted", flush=True)
    flavor = a.flavor if a.flavor != "auto" else (
        "obsidian" if find_vault_root(a.out.expanduser().resolve() if a.out else src.parent) else "plain")
    plain = flavor == "plain"
    callouts_on = a.callouts == "on" or (a.callouts == "auto" and flavor == "obsidian")
    cross_on = a.cross_links == "on" or (a.cross_links == "auto" and flavor == "obsidian")
    tmp = Path(tempfile.mkdtemp(prefix="pdf2md-ebook-"))
    try:
        epub_path = src
        engines = [f"pandoc {'.'.join(map(str, _version(pandoc) or ()))}".strip()]
        if src.suffix.lower() in CALIBRE_SUFFIXES:
            epub_path = _calibre_to_epub(src, tmp)
            engines.insert(0, "calibre")
        try:
            book = Epub(epub_path)
        except EbookError as exc:
            sys.exit(f"error: {src.name}: {exc}")
        _convert_epub(a, src, book, pandoc, tmp, flavor, plain, callouts_on, cross_on, engines, t0,
                      find_vault_root, run_backup, apply_callouts, add_anchors, link_references)
    except EbookError as exc:
        sys.exit(f"error: {src.name}: {exc}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _convert_epub(a, src, book, pandoc, tmp, flavor, plain, callouts_on, cross_on, engines, t0,
                  find_vault_root, run_backup, apply_callouts, add_anchors, link_references) -> None:
    docs = book.spine
    print(f"[1/4] EPUB: {src.name} ({len(docs)} document(s), {len(book.toc)} contents entr{'y' if len(book.toc) == 1 else 'ies'})",
          flush=True)
    texts = {p: _decode(book.read(p)) for p in docs}

    # link targets: every (document, id) some link points to, numbered for tokens
    targets: dict[tuple[str, str], int] = {}
    for p, t in texts.items():
        for tag in _A_TAG.finditer(t):
            m = _HREF.search(tag.group(0))
            if not m:
                continue
            href = html.unescape(m.group(2))
            if "#" not in href:
                continue
            path = _resolve(posixpath.dirname(p), href.split("#", 1)[0]) if href.split("#", 1)[0] else p
            frag = urllib.parse.unquote(href.split("#", 1)[1])
            if path == p and _NOTE_LINK.search(tag.group(0)):
                continue                       # a footnote in the same document: Pandoc makes it a real footnote
            if path in texts and frag:
                targets.setdefault((path, frag), len(targets))
    toc_ids: dict[str, dict[str, int]] = {}
    for i, e in enumerate(book.toc):
        if e["anchor"]:
            toc_ids.setdefault(docs[e["doc"]], {})[e["anchor"]] = i

    # images: only those referenced, under safe unique names
    images: dict[str, str] = {}
    used_names: set[str] = set()

    def image_name(path: str | None) -> str | None:
        if not path or path not in book.names:
            return None
        if path in images:
            return images[path]
        kind = book.types.get(path, "")
        ext = IMAGE_TYPES.get(kind) or (Path(path).suffix.lower() if Path(path).suffix.lower() in IMAGE_TYPES.values() else None)
        if not ext:
            return None
        stem = re.sub(r"[^\w.-]+", "_", Path(path).stem).strip("._") or "image"
        name, n = f"{stem}{ext}", 2
        while name.lower() in used_names:
            name, n = f"{stem}_{n}{ext}", n + 1
        used_names.add(name.lower())
        images[path] = name
        return name

    prepared = []
    for p in docs:
        prepared.append(prepare_html(texts[p], posixpath.dirname(p),
                                     {f: n for (d, f), n in targets.items() if d == p}, toc_ids.get(p, {}), image_name))
    print(f"[2/4] Pandoc: converting {len(docs)} document(s)", flush=True)
    print(f"PROGRESS 0 {len(docs)}", flush=True)
    done = 0
    results: list[str] = [""] * len(docs)
    with ThreadPoolExecutor(max_workers=max(1, min(8, os.cpu_count() or 2))) as pool:
        futures = {pool.submit(run_pandoc, pandoc, h): k for k, h in enumerate(prepared)}
        for fut in futures:
            k = futures[fut]
            results[k] = fut.result()
            done += 1
            print(f"PROGRESS {done} {len(docs)}", flush=True)
    assets_set = set(images.values())
    pieces = []
    for k, md in enumerate(results):
        pieces.append(DOC_MARK.format(k) + "\n\n" + finish_document(md, k, assets_set).strip("\n"))
    md = _normalize_math_keep_escapes(_resolve_relative_links("\n\n".join(pieces), docs) + "\n")
    issues = validate_document(strip_page_markers(_strip_tokens(md)))
    print(f"[3/4] math check: {len(issues)} problem(s)", flush=True)
    for ln, why, snip in issues[:20]:
        print(f"  body line {ln}: {why}: {snip}")
    if len(issues) > 20:
        print(f"  ... {len(issues) - 20} more")

    out = (a.out.expanduser().resolve() if a.out else src.parent)
    if out.suffix.lower() != ".md":
        out = out / f"{src.stem}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out = unique_path(out)
    notes = None
    if a.split_chapters:
        notes = split_ebook(md, book.toc, book.title) or split_book(md, src.stem)
        if not notes:
            print("warning: no chapters found in the table of contents or headings; writing a single note instead")
    folder = unique_dir(out.with_suffix("")) if notes else None
    assets = folder / "assets" if folder else out.parent / f"{out.stem}_assets"

    if a.backup_command and not a.no_backup and find_vault_root(out.parent):
        run_backup(a.backup_command)
    if images:
        assets.mkdir(parents=True, exist_ok=True)
        for path, name in images.items():
            dest = assets / name
            if not dest.exists():
                try:
                    data = book.read(path, MAX_IMAGE_BYTES)
                except EbookError as exc:
                    print(f"warning: image skipped: {exc}")
                    continue
                with open(dest, "xb") as f:
                    f.write(data)

    work = notes if notes else [{"file": out.stem, "title": src.stem, "kind": "chapter", "chapter": None,
                                 "body": md.strip("\n")}]
    # which document each note starts with, and which note holds each document (for links to whole documents)
    doc_notes: dict[int, str] = {}
    for n in work:
        for k in re.findall(r"<!-- pdf2md:page=(\d+) -->", n["body"]):
            doc_notes.setdefault(int(k), n["file"])
    for n in work:
        n["warnings"] = len(validate_document(strip_page_markers(_strip_tokens(n["body"]) + "\n")))
    found = resolve_targets(work)
    n_internal = rewrite_links(work, docs, targets, doc_notes, found, plain, notes is None)
    footnotes = take_footnotes(work)
    n_callouts = n_links = 0
    if callouts_on:
        for n in work:
            n["body"], c = apply_callouts(n["body"], plain)
            n_callouts += c
    registry = add_anchors(work, plain) if cross_on else {}
    if cross_on:
        n_links = link_references(work, registry, plain)
    put_footnotes(work, footnotes)
    for n in work:
        body = re.sub(r"^<!-- pdf2md:toc=\d+ -->[ \t]*\n?", "", n["body"], flags=re.M)
        body = _merge_double_anchors(body, work)
        n["body"] = strip_page_markers(body + "\n").strip("\n")
        n["body"] = re.sub(r"\n{3,}", "\n\n", n["body"])
    if notes and notes[0]["kind"] == "front" and not notes[0]["body"].strip():
        notes.pop(0)

    date = dt.date.today().isoformat()
    written: list[Path] = []
    math_warnings: list[dict] = []
    source_rel = os.path.relpath(src, folder or out.parent)
    if notes:
        folder.mkdir(parents=True, exist_ok=True)
        index_stem = "00 Index"
        files = [n["file"] for n in notes]
        for i, n in enumerate(notes):
            text = render_note(n, src.stem, src.name, files[i - 1] if i else None,
                               files[i + 1] if i + 1 < len(files) else None, index_stem, date, n["warnings"])
            text = _ebook_frontmatter(text, engines)
            if plain:
                text = to_plain(text, "assets", source_rel)
            path = folder / f"{n['file']}.md"
            with open(path, "x", encoding="utf-8") as f:
                f.write(text)
            written.append(path)
            if n["warnings"]:
                math_warnings.append({"note": str(path), "count": n["warnings"]})
        index_path = folder / f"{index_stem}.md"
        index_text = render_index(notes, src.stem, src.name, date)
        index_text = _ebook_frontmatter(index_text, engines, book)
        with open(index_path, "x", encoding="utf-8") as f:
            f.write(to_plain(index_text, "assets", source_rel) if plain else index_text)
        written.insert(0, index_path)
        main_note = index_path
        print(f"[4/4] wrote {len(notes)} notes + index to {folder} ({time.time() - t0:.0f}s)", flush=True)
        for n in notes:
            print(f"      {n['file']}  ({n['body'].count(chr(10)) + 1} lines)")
    else:
        body = work[0]["body"]
        front = (f"---\ntitle: {yaml_str(src.stem)}\n"
                 + (f"book_title: {yaml_str(book.title)}\n" if book.title else "")
                 + (f"author: {yaml_str(book.author)}\n" if book.author else "")
                 + f"source: {yaml_str(src.name)}\nconverted: {date}\nconverter: {' + '.join(engines)}\n"
                 f"math_warnings: {len(issues)}\ntags: [ebook_import]\n---\n\n")
        text = front + tidy_body(body).strip() + "\n"
        with open(out, "x", encoding="utf-8") as f:
            f.write(to_plain(text, assets.name, source_rel) if plain else text)
        written = [out]
        main_note = out
        if issues:
            math_warnings.append({"note": str(out), "count": len(issues)})
        print(f"[4/4] wrote {out} ({time.time() - t0:.0f}s)", flush=True)
    print(f"      structure: {n_callouts} callout(s), {n_links} cross-reference link(s), {n_internal} book link(s)")
    if images:
        print(f"      figures: {len(images)} in {assets}")
    print("RESULT " + json.dumps({
        "pdf": str(src), "source": str(src), "format": src.suffix.lower().lstrip("."), "output": str(main_note),
        "folder": str(folder) if folder else None, "notes": [str(p) for p in written], "pages_failed": [],
        "formula_images": [], "math_warnings": math_warnings, "cache_kept": False, "callouts": n_callouts,
        "cross_links": n_links, "pdf_links": 0, "url_links": 0, "book_links": n_internal,
    }, ensure_ascii=True), flush=True)


_ESCAPES = {"\\[": "\x00LB\x00", "\\]": "\x00RB\x00", "\\(": "\x00LP\x00", "\\)": "\x00RP\x00"}


def _normalize_math_keep_escapes(md: str) -> str:
    """Pandoc writes maths as $...$ and escapes literal brackets and parentheses (\\[0, 1\\]); only the dollars are
    maths here, so the escapes are kept out of normalize_math's \\[...\\] and \\(...\\) handling."""
    def protect(text: str) -> str:
        # inside $...$ the escapes are LaTeX (\\left\\[ ...): leave maths spans alone
        parts = re.split(r"(\$\$.*?\$\$|(?<!\\)\$[^$\n]+?(?<!\\)\$)", text, flags=re.S)
        for n in range(0, len(parts), 2):
            for a, b in _ESCAPES.items():
                parts[n] = parts[n].replace(a, b)
        return "".join(parts)
    out = normalize_math(_outside_code(md, protect))
    for a, b in _ESCAPES.items():
        out = out.replace(b, a)
    return out


def _strip_tokens(md: str) -> str:
    return ID_TOKEN.sub("", md)


def _resolve_relative_links(body: str, docs: list[str]) -> str:
    """Make every internal link absolute within the archive ("/text/ch2.xhtml#x"), using the document it came from,
    so that later steps do not need to know where a note's lines were."""
    out, current = [], None
    for line in body.split("\n"):
        m = DOC_LINE.match(line)
        if m:
            current = docs[int(m.group(1))]
            out.append(line)
            continue
        if current is None or "](" not in line:
            out.append(line)
            continue

        def fix(mm: re.Match) -> str:
            label, href = mm.group(1), mm.group(2)
            if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", href) or href.startswith("//"):
                return mm.group(0)
            doc, _, frag = href.partition("#")
            path = _resolve(posixpath.dirname(current), doc) if doc else current
            if path is None:
                return label
            return f"[{label}]({urllib.parse.quote(path)}{'#' + frag if frag else ''})"

        out.append(_LINK.sub(fix, line))
    return "\n".join(out)


def _merge_double_anchors(body: str, notes: list[dict]) -> str:
    """A line can get our ^ref-N and then a figure/equation anchor; Obsidian only sees the last one."""
    return re.sub(r" \^(ref-\d+)( \^[A-Za-z0-9-]+)[ \t]*$", r"\2", body, flags=re.M)


def _ebook_frontmatter(text: str, engines: list[str], book: Epub | None = None) -> str:
    """render_note/render_index write PDF wording; adjust it for an e-book."""
    text = text.replace("\nsource_pdf: ", "\nsource: ", 1).replace("tags: [pdf_import]", "tags: [ebook_import]", 1)
    extra = f"converter: {' + '.join(engines)}\n"
    if book is not None:
        extra = ((f"book_title: {yaml_str(book.title)}\n" if book.title else "")
                 + (f"author: {yaml_str(book.author)}\n" if book.author else "") + extra)
    return text.replace("\nconverted: ", "\n" + extra + "converted: ", 1)
