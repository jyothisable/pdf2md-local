"""Output: cleaning Paddle Markdown, chapter splitting, note rendering, safe file names.
"""
from __future__ import annotations

import difflib
import html.parser
import json
import re
import shutil
import urllib.parse
from pathlib import Path

from pdf2md_local.latex import simplify_light_math, text_macros_to_unicode
from pdf2md_local.outline import HEADING, heading_key, wants_page_link

AMP_ENTITY = re.compile(r"&amp;(?!(?:[A-Za-z][A-Za-z0-9]*|#\d+|#x[0-9A-Fa-f]+);)")


def unescape_entities(md: str) -> str:
    """OCR output HTML-escapes '&' in text; undo that outside code (a literal &amp;nbsp; is left alone)."""
    out, in_code = [], False
    for line in md.split("\n"):
        if line.strip().startswith(("```", "~~~")):
            in_code = not in_code
        out.append(line if in_code else AMP_ENTITY.sub("&", line))
    return "\n".join(out)


CHAPTER_H1 = re.compile(r"^# (\d{1,3})[ \t]+(\S.*?)[ \t]*$")
CHAPTER_H2 = re.compile(r"^## (\d{1,3})[ \t]+(\S.*?)[ \t]*$")
BACK_HEADING = re.compile(r"^#{1,2} (bibliography|references|index|glossary)\s*$", re.I)
UNSAFE_NAME = re.compile(r'[\\/:*?"<>|#^\[\]]')


def safe_name(text: str, limit: int = 80) -> str:
    t = re.sub(r"\s+", " ", UNSAFE_NAME.sub(" ", text)).strip(" .")
    return (t[:limit].rstrip(" .") or "Untitled")


def find_chapters(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, number, title) of `# N Title` headings numbered in order (N, N+1, ...), outside code.

    The first chapter may have any number (a page selection can start mid-book). Level-1 headings are tried first;
    `## N Title` counts only when no level-1 sequence exists (books whose bookmarks put Parts above chapters)."""
    for pattern in (CHAPTER_H1, CHAPTER_H2):
        found, expected, in_code = [], None, False
        for i, line in enumerate(lines):
            if line.strip().startswith(("```", "~~~")):
                in_code = not in_code
            m = None if in_code else pattern.match(line)
            if not m or re.search(r"\s\d{1,4}$", m.group(2)):  # not a ToC entry
                continue
            n = int(m.group(1))
            if expected is None and n >= 1 or n == expected:
                found.append((i, n, m.group(2)))
                expected = n + 1
        if len(found) >= 2:
            return found
    return []


def split_book(md: str, book: str) -> list[dict] | None:
    """Cut a book note into front matter, chapters and back matter. None if no chapter structure is found.

    Returns notes in reading order: {"file", "title", "kind", "chapter", "body"}. Nothing is dropped except the
    chapter heading lines, which are rewritten as each note's own H1.
    """
    lines = md.split("\n")
    chapters = find_chapters(lines)
    if len(chapters) < 2:
        return None
    width = max(2, len(str(chapters[-1][1])))
    last_start = chapters[-1][0]
    back: list[tuple[int, str]] = []                      # (line, name): sections after the last chapter
    in_code = False
    for i in range(last_start + 1, len(lines)):
        if lines[i].strip().startswith(("```", "~~~")):
            in_code = not in_code
        m = None if in_code else BACK_HEADING.match(lines[i])
        if m and (not back or back[-1][1].lower() != m.group(1).lower()):
            back.append((i, m.group(1).title()))
    cuts = [(i, "chapter", n, t) for i, n, t in chapters] + [(i, "back", 0, name) for i, name in back]
    cuts.sort()
    notes: list[dict] = []
    if cuts[0][0] > 0 and "\n".join(lines[:cuts[0][0]]).strip():
        notes.append({"title": "Front matter", "kind": "front", "chapter": None,
                      "body": "\n".join(lines[:cuts[0][0]]).strip("\n")})
    for k, (start, kind, n, title) in enumerate(cuts):
        end = cuts[k + 1][0] if k + 1 < len(cuts) else len(lines)
        body = "\n".join(lines[start + 1:end]).strip("\n")
        notes.append({"title": title, "kind": kind, "chapter": n or None, "body": body})
    used: set[str] = set()
    back_no = 90
    for note in notes:
        if note["kind"] == "front":
            stem = "00 Front matter"
        elif note["kind"] == "chapter":
            stem = f"{note['chapter']:0{width}d} {safe_name(note['title'])}"
        else:
            stem = f"{back_no} {safe_name(note['title'])}"
            back_no += 1
        while stem in used:
            stem += " (2)"
        used.add(stem)
        note["file"] = stem
    return notes


# A numbered chapter bookmark: "3 Title", "3. Title", "Chapter 3: Title", "Chapter 3 - Title", "3_Title_(x)".
# "3.1 Title" (a section) is not one.
OUTLINE_CHAPTER = re.compile(r"^(?:chapter[ \t_]+)?(\d{1,3})(?![.\d]*\d)(?:[ \t_]*[.:\-–—][ \t_]*|[ \t_]+)(\S.*)$", re.I)
_PAGE_LINE = re.compile(r"^<!-- pdf2md:page=(\d+) -->[ \t]*$")


def _outline_title(title: str) -> str:
    t = title.replace("_", " ") if " " not in title else title
    return re.sub(r"\s+", " ", t).strip()


def _outline_chapters(outline: list[dict]) -> tuple[int, list[int]] | None:
    """(chapter level, indexes of the numbered chapter entries): the shallowest bookmark level with at least two
    numbered chapters in increasing order. None when the bookmarks do not number their chapters."""
    for level in sorted({e["level"] for e in outline}):
        idx = [k for k, e in enumerate(outline) if e["level"] == level and OUTLINE_CHAPTER.match(_outline_title(e["title"]))]
        if len(idx) < 2:
            continue
        nums = [int(OUTLINE_CHAPTER.match(_outline_title(outline[k]["title"])).group(1)) for k in idx]
        if all(b > a for a, b in zip(nums, nums[1:])):
            return level, idx
        return None
    return None


def _title_key(text: str) -> str:
    """Letters and digits of a title without its chapter number or "Chapter N" prefix, for matching."""
    t = _outline_title(text)
    m = OUTLINE_CHAPTER.match(t)
    return heading_key(m.group(2) if m else t)[1]


def _shift_headings(body: str) -> str:
    """Raise every heading of a note so the shallowest one is `##` (the note's own title is the only `#`)."""
    lines, in_code, levels = body.split("\n"), False, []
    for line in lines:
        if line.strip().startswith(("```", "~~~")):
            in_code = not in_code
        m = None if in_code else re.match(r"^(#{1,6}) \S", line)
        if m:
            levels.append(len(m.group(1)))
    if not levels or min(levels) <= 2:
        return body
    shift, in_code = min(levels) - 2, False
    for i, line in enumerate(lines):
        if line.strip().startswith(("```", "~~~")):
            in_code = not in_code
        elif not in_code and re.match(r"^#{1,6} \S", line):
            lines[i] = line[shift:]
    return "\n".join(lines)


def split_book_outline(md: str, book: str, outline: list[dict]) -> list[dict] | None:
    """Cut a book note (with its page markers) at the PDF's own chapter bookmarks. None when the bookmarks have no
    numbered chapters or fewer than two of them fall in the converted pages.

    Each chapter starts on its bookmark's page (or the page of a Part bookmark just before it), at the chapter
    heading when that page has one. Unnumbered bookmarks at chapter level stay with the chapter before them
    (e.g. Exercises); before the first chapter they are front matter, after the last one back matter (References,
    Index, appendices). Nothing is dropped except the matched chapter heading lines."""
    found = _outline_chapters(outline or [])
    if not found:
        return None
    level, chapter_idx = found
    lines = md.split("\n")
    page_at: list[tuple[int, int]] = []                     # (line, page) of every page marker, in order
    in_code = False
    for i, line in enumerate(lines):
        if line.strip().startswith(("```", "~~~")):
            in_code = not in_code
        m = None if in_code else _PAGE_LINE.match(line)
        if m:
            page_at.append((i, int(m.group(1))))
    if not page_at:
        return None

    last_ch = chapter_idx[-1]
    cuts: list[dict] = []
    for k, e in enumerate(outline):
        if k in chapter_idx:
            m = OUTLINE_CHAPTER.match(_outline_title(e["title"]))
            start = e["page"]
            # a Part (or other wrapper) bookmark right before the chapter: its title page opens the chapter
            j, below = k - 1, level
            while j >= 0 and outline[j]["level"] < below:       # only the chapter's direct ancestors
                start, below = min(start, outline[j]["page"]), outline[j]["level"]
                j -= 1
            cuts.append({"kind": "chapter", "chapter": int(m.group(1)), "title": m.group(2).strip(),
                         "page": e["page"], "start": start, "match": e["title"]})
        elif k > last_ch and e["level"] <= level:
            cuts.append({"kind": "back", "chapter": None, "title": _outline_title(e["title"]),
                         "page": e["page"], "start": e["page"], "match": e["title"]})
    # a back entry nested in a back wrapper on the same page ("Appendices" > "Appendix A") is one note
    merged: list[dict] = []
    for c in cuts:
        if merged and c["kind"] == "back" and merged[-1]["kind"] == "back" and merged[-1]["start"] == c["start"]:
            continue
        merged.append(c)
    cuts = merged

    def line_for(c: dict, upto: int | None) -> int | None:
        """First line of the cut: the marker of its start page (or the next converted page before the following
        cut), moved to the chapter heading when that page shows it."""
        cand = [(i, p) for i, p in page_at if p >= c["start"] and (upto is None or p < upto)]
        if not cand:
            return None
        i0, p0 = cand[0]
        # the bookmark's page and the one after it (some PDFs point a bookmark at the bottom of the previous page)
        last = max(p0, c["page"]) + 1
        if upto is not None:
            last = min(last, upto - 1)
        end = next((i for i, p in page_at if p > last), len(lines))
        wants = {_title_key(c["match"]), _title_key(c["title"])}
        home = max(p0, c["page"])                      # the page the bookmark points to (or the first one converted)
        page_no, first_line = p0, False
        for i in range(i0 + 1, end):
            pm = _PAGE_LINE.match(lines[i])
            if pm:
                page_no, first_line = int(pm.group(1)), True
                continue
            text = lines[i].strip()
            if not text or re.match(r"^\[\[[^\]]*\.pdf#page=\d+", text):   # blank lines and page links
                continue
            on_next, is_first, first_line = page_no > home, first_line, False
            if on_next and not is_first:                 # on the following page only its opening line may be the title
                continue
            h = re.match(r"^#{1,6} +(.+?)\s*$", lines[i])
            # OCR sometimes leaves the title as a plain line: only an exact, standalone match counts then
            plain = not h and len(text) <= 120 and not text.startswith(("<", "!", "[", "|", "$", ">")) \
                and not lines[i - 1].strip() and (i + 1 >= len(lines) or not lines[i + 1].strip())
            if h or plain:
                got = _title_key(h.group(1) if h else text)
                if got and any(got == w or (h and len(w) >= 12 and difflib.SequenceMatcher(None, got, w).ratio() > .9)
                               for w in wants):
                    c["heading_line"] = i
                    # a Part page before the chapter page opens the chapter; otherwise cut at the title itself
                    return i0 if p0 < c["page"] else i
        return i0

    starts: list[tuple[int, dict]] = []
    for n, c in enumerate(cuts):
        upto = cuts[n + 1]["start"] if n + 1 < len(cuts) else None
        i = line_for(c, upto)
        if i is not None and (not starts or i > starts[-1][0]):
            starts.append((i, c))
    if sum(1 for _, c in starts if c["kind"] == "chapter") < 2:
        return None

    notes: list[dict] = []
    head = "\n".join(lines[:starts[0][0]])
    if strip_page_markers(head + "\n").strip():
        notes.append({"title": "Front matter", "kind": "front", "chapter": None, "body": head.strip("\n")})
    for n, (i, c) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        body = [line for k, line in enumerate(lines[i:end], i) if k != c.get("heading_line")]
        notes.append({"title": c["title"], "kind": c["kind"], "chapter": c["chapter"],
                      "body": _shift_headings("\n".join(body).strip("\n"))})
    width = max(2, len(str(max(c["chapter"] for _, c in starts if c["chapter"]))))
    used: set[str] = set()
    back_no = 90
    for note in notes:
        if note["kind"] == "front":
            stem = "00 Front matter"
        elif note["kind"] == "chapter":
            stem = f"{note['chapter']:0{width}d} {safe_name(note['title'])}"
        else:
            stem = f"{back_no} {safe_name(note['title'])}"
            back_no += 1
        while stem in used:
            stem += " (2)"
        used.add(stem)
        note["file"] = stem
    return notes


_YAML_UNSAFE = re.compile("[\x7f-\x9f\u2028\u2029\ufeff\ud800-\udfff]")


def yaml_str(value) -> str:
    """Any text as a YAML double-quoted scalar (JSON strings are valid YAML); odd line breaks and controls escaped."""
    return _YAML_UNSAFE.sub(lambda m: "\\u%04x" % ord(m.group(0)), json.dumps(str(value), ensure_ascii=False))


FAILED_MARKER = re.compile(r"<!-- pdf2md:failed page=(\d+) -->")


def failed_marker(page: int) -> str:
    return f"<!-- pdf2md:failed page={page} -->"


def render_note(note: dict, book: str, source_pdf: str, prev: str | None, nxt: str | None,
                index: str, date: str, warnings: int) -> str:
    heading = f"# {note['chapter']} {note['title']}" if note["chapter"] else f"# {note['title']}"
    nav = " | ".join(x for x in (f"[[{prev}|Previous]]" if prev else "", f"[[{index}|Contents]]",
                                  f"[[{nxt}|Next]]" if nxt else "") if x)
    front = (f"---\ntitle: {yaml_str(note['title'])}\nbook: {yaml_str(book)}\n"
             + (f"chapter: {note['chapter']}\n" if note["chapter"] else "")
             + f"source_pdf: {yaml_str(source_pdf)}\nconverted: {date}\nmath_warnings: {warnings}\ntags: [pdf_import]\n---\n\n")
    return front + nav + "\n\n" + heading + "\n\n" + note["body"].strip("\n") + "\n"


def render_index(notes: list[dict], book: str, source_pdf: str, date: str, pages_failed: list[int] | None = None,
                 pages: str | None = None) -> str:
    rows = []
    for n in notes:
        label = f"{n['chapter']}. {n['title']}" if n["chapter"] else n["title"]
        rows.append(f"- [[{n['file']}|{label}]]")
    return (f"---\ntitle: {yaml_str(book)}\nsource_pdf: {yaml_str(source_pdf)}\nconverted: {date}\n"
            + (f"pages: {yaml_str(pages)}\n" if pages else "")
            + (f"pages_failed: {sorted(pages_failed)}\n" if pages_failed else "")
            + f"tags: [pdf_import]\n---\n\n# {book}\n\n" + "\n".join(rows) + "\n")


_PAGE_NUM = re.compile(r"<!-- pdf2md:page=(\d+) -->")
_TRAILING_PAGE = re.compile(r"<!-- pdf2md:page=\d+ -->\s*$")


def split_book_paged(md: str, book: str, keep_markers: bool = False,
                     outline: list[dict] | None = None) -> list[dict] | None:
    """Split text that still has its page markers: at the PDF's numbered chapter bookmarks when it has them, else at
    numbered chapter headings. Each note gets "pages" (the pages that start in it; a marker at the very end belongs
    to the next note). Markers are then removed from the bodies unless kept."""
    notes = (split_book_outline(md, book, outline) if outline else None) or split_book(md, book)
    if not notes:
        return None
    for n in notes:
        n["pages"] = [int(x) for x in _PAGE_NUM.findall(n["body"])]
    for i, n in enumerate(notes[:-1]):
        if n["pages"] and _TRAILING_PAGE.search(n["body"]):
            notes[i + 1]["pages"].insert(0, n["pages"].pop())
    if not keep_markers:
        strip_note_markers(notes)
    return notes


def strip_note_markers(notes: list[dict]) -> None:
    """Remove the page markers from every note body (in place); an emptied front-matter note is dropped."""
    for n in notes:
        n["body"] = strip_page_markers(n["body"] + "\n").strip("\n")
    if notes and notes[0]["kind"] == "front" and not notes[0]["body"].strip():
        notes.pop(0)


def note_index_for_page(notes: list[dict], page: int) -> int:
    """Index of the note that holds a PDF page (the note whose pages include it, else the last one starting before)."""
    for i, n in enumerate(notes):
        if page in n.get("pages", ()):
            return i
    best = 0
    for i, n in enumerate(notes):
        if n.get("pages") and n["pages"][0] <= page:
            best = i
    return best


def unique_dir(p: Path) -> Path:
    q, n = p, 2
    while q.exists():
        q, n = p.with_name(f"{p.name} ({n})"), n + 1
    return q


class _TableParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self.cell: list[str] | None = None
        self.spans = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th"):
            self.cell = []
            if any(str(a.get(k) or "1").strip() not in ("", "1") for k in ("rowspan", "colspan")):
                self.spans = True
        elif tag == "br" and self.cell is not None:
            self.cell.append("<br>")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None and self.rows:
            self.rows[-1].append(table_cell_breaks(" ".join("".join(self.cell).split())))
            self.cell = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def html_table_to_md(table_html: str) -> str | None:
    """A Markdown table for a simple HTML table, or None when it has merged cells (kept as HTML)."""
    t = _TableParser()
    t.feed(table_html)
    rows = [r for r in t.rows if r]
    if t.spans or not rows:
        return None
    width = max(len(r) for r in rows)
    esc = lambda c: c.replace("|", "\\|")
    rows = [[esc(c) for c in r] + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def table_cell_breaks(text: str) -> str:
    """Recover escaped bullet line breaks, not TeX macros or file paths."""
    return re.sub(r"\\n(?=\s*(?:[•●▪]|[-*]\s))", "<br>", text)


_TABLE = re.compile(r"<table\b.*?</table>", re.S | re.I)
_DIV = re.compile(r"<div\b[^>]*>\s*(.*?)\s*</div>", re.S | re.I)
_IMG = re.compile(r"<img\b[^>]*?\bsrc=[\"']([^\"']+)[\"'][^>]*>", re.I)


def clean_paddle_markdown(md: str, page_no: int, src_dir: Path | None, assets_dir: Path | None,
                          link: str | None = None) -> str:
    """Paddle's page Markdown -> Obsidian Markdown: simple HTML tables become Markdown tables, caption wrappers
    go, <img> becomes an ![[embed]] (the picture is copied to the assets folder), headings get a PDF page link."""
    md = _TABLE.sub(lambda m: "\n\n" + (html_table_to_md(m.group(0)) or m.group(0)) + "\n\n", md)
    md = '\n'.join(table_cell_breaks(line) if line.lstrip().startswith('|') else line for line in md.split('\n'))
    md = _DIV.sub(lambda m: m.group(1), md)

    def img(m: re.Match) -> str:
        src = m.group(1)
        if src_dir is None or assets_dir is None or not (src_dir / src).is_file():
            return ""
        name = f"p{page_no:04d}_{Path(src).name}"
        assets_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_dir / src, assets_dir / name)
        return f"![[{name}]]"

    md = simplify_light_math(text_macros_to_unicode(_IMG.sub(img, md)))
    out, in_code = [], False
    for line in md.split("\n"):
        if line.strip().startswith(("```", "~~~")):
            in_code = not in_code
        elif not in_code and not line.lstrip().startswith("|"):
            line = re.sub(r"(?<=\S)  +(?=\S)", " ", line)         # "Two  $x$-moves" -> one space
        out.append(line)
        m = None if (in_code or not link) else HEADING.match(line)
        if m and wants_page_link(m.group(2), len(m.group(1))):
            out += ["", link]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip("\n") + "\n"


def unique_path(p: Path) -> Path:
    if not p.exists():
        return p
    n = 2
    while (q := p.with_name(f"{p.stem} ({n}){p.suffix}")).exists():
        n += 1
    return q


PAGE_MARKER = re.compile(r"^(?:>[ \t]?)*<!-- pdf2md:page=\d+ -->[ \t]*\n(?:(?:>[ \t]*)?[ \t]*\n)*", re.M)  # also inside a callout


def strip_page_markers(md: str) -> str:
    """Remove the hidden per-page comments (and the blank lines after them); they are only needed for heading repair."""
    return PAGE_MARKER.sub("", md)


def to_plain(text: str, assets_rel: str, pdf_rel: str) -> str:
    """Obsidian syntax -> standard Markdown: ![[x.png]] -> ![](assets/x.png), [[a|b]] -> [b](a.md), PDF page links."""
    q = lambda v: urllib.parse.quote(v, safe="/#=")
    text = re.sub(r"\[\[[^\]|#]+#page=(\d+)\|([^\]]+)\]\]", lambda m: f"[{m[2]}]({q(pdf_rel)}#page={m[1]})", text)
    text = re.sub(r"!\[\[([^\]|]+)\]\]", lambda m: f"![{Path(m[1]).stem}]({q(assets_rel + '/' + m[1])})", text)
    return re.sub(r"\[\[([^\]|#]+)\|([^\]]+)\]\]", lambda m: f"[{m[2]}]({q(m[1] + '.md')})", text)
