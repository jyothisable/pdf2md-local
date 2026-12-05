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


def _explicit_chapters(lines: list[str]) -> list[tuple[int, int, str]]:
    """`# N Title` headings numbered in order, outside code; a missing number or two is allowed (OCR can lose a
    chapter's number: the gap is filled later). Level-1 headings first, `## N Title` when there is no such run."""
    for pattern in (CHAPTER_H1, CHAPTER_H2):
        found, expected, in_code = [], None, False
        for i, line in enumerate(lines):
            if line.strip().startswith(("```", "~~~")):
                in_code = not in_code
            m = None if in_code else pattern.match(line)
            if not m or re.search(r"\s\d{1,4}$", m.group(2)) or len(m.group(2)) > 120:   # not a ToC entry
                continue
            n = int(m.group(1))
            if expected is None and n >= 1 or expected is not None and expected <= n <= expected + 2:
                found.append((i, n, m.group(2)))
                expected = n + 1
        gaps = any(b[1] != a[1] + 1 for a, b in zip(found, found[1:]))
        if len(found) >= (3 if gaps else 2):
            return found
    return []


def find_chapters(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, number, title) of the chapters, in reading order: numbered chapter headings, chapters found
    by their sections or printed labels when OCR lost the number, and a chapter without numbered sections between
    two found ones. At least two are needed."""
    merged = {f[1]: f for f in _infer_chapters(lines)}
    merged.update({f[1]: f for f in _explicit_chapters(lines)})
    seq: list[tuple[int, int, str]] = []
    for f in sorted(merged.values()):
        if not seq or f[1] > seq[-1][1]:
            seq.append(f)
    seq = _fill_gaps(lines, seq)
    return seq if len(seq) >= 2 else []


_CHAPTER_END = re.compile(r"^(?:notes|exercises|problems|solutions|summary|references?|bibliography|further reading|"
                          r"bibliographic notes|key takeaways)\b", re.I)


def _fill_gaps(lines: list[str], seq: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """Chapter n+1 is missing between chapters n and n+2 (no number, no numbered sections): it is the first
    level-1 heading, or heading at the top of a page, after chapter n's last numbered section that is not one of
    its closing sections (Notes, Exercises ...)."""
    out = list(seq)
    for k in range(len(seq) - 1):
        (a, n, _), (b, m, _) = seq[k], seq[k + 1]
        if m != n + 2:
            continue
        last_sec = max((i for i in range(a, b) if (s := _SECTION.match(lines[i])) and int(s.group(1)) == n), default=a)
        for i in range(last_sec + 1, b):
            h = _ANY_HEADING.match(lines[i])
            if not h or _SECTION.match(lines[i]):
                continue
            t = h.group(1).strip()
            prev = next((lines[j].strip() for j in range(i - 1, -1, -1) if lines[j].strip()), "")
            top = lines[i].startswith("# ") or bool(_PAGE_LINE.match(prev))
            if top and not _CHAPTER_END.match(t) and not re.match(r"^\d", t) and len(t) <= 120:
                out.append((i, n + 1, t))
                break
    return sorted(out)


_SECTION = re.compile(r"^#{1,6} +(\d{1,3})\.(\d{1,2})\b")
_ANY_HEADING = re.compile(r"^#{1,6} +(.+?)\s*$")


def _infer_chapters(lines: list[str]) -> list[tuple[int, int, str]]:
    """Chapters whose number OCR lost (a big decorative numeral): chapter N is the heading just before the first
    "N.x" section heading, within a few dozen lines. Numbers must run in order; at least two are needed."""
    in_code, first_sec = False, {}
    for i, line in enumerate(lines):
        if line.strip().startswith(("```", "~~~")):
            in_code = not in_code
        m = None if in_code else _SECTION.match(line)
        if m and int(m.group(1)) not in first_sec:
            first_sec[int(m.group(1))] = i
    found, last = [], -1
    for n in sorted(first_sec):
        at = first_sec[n]
        if at <= last:
            continue
        cands = []
        for i in range(at - 1, max(last, at - 150), -1):
            h = _ANY_HEADING.match(lines[i])
            if not h:
                continue
            t = h.group(1)
            num = re.match(r"^(?:chapter\s+)?(\d{1,3})(?:[.:]?\s+)(\S.*)$", t, re.I)
            if _SECTION.match(lines[i]) or (num and int(num.group(1)) != n):
                break
            if re.match(r"^(?:references?|bibliography|exercises|notes|summary|contents|acknowledge?ments?|preface|"
                        r"foreword|table of contents)$", t, re.I):
                break
            if re.fullmatch(rf"(?:chapter\s+)?{n}\.?", t, re.I):     # the bare number: its title follows
                nxt = next((k for k in range(i + 1, min(at, i + 8)) if _ANY_HEADING.match(lines[k])), None)
                if nxt is None:
                    continue
                t = _ANY_HEADING.match(lines[nxt]).group(1)
                cands = [c for c in cands if c[0] != nxt]
            prev = next((lines[k].strip() for k in range(i - 1, -1, -1) if lines[k].strip()), "")
            level = len(lines[i]) - len(lines[i].lstrip("#"))
            cands.append((i, num.group(2) if num else t, bool(_PAGE_LINE.match(prev)) or i == 0, level))
        if not cands:                     # the title as a plain line just before the first section (OCR)
            seen = 0
            for i in range(at - 1, max(last, at - 25), -1):
                t = lines[i].strip()
                if not t or _PAGE_LINE.match(t) or "pdf#page=" in t or t.startswith(("!", "^", "<!--")):
                    continue
                seen += 1
                if seen > 3:
                    break
                if (len(t) <= 100 and t[:1].isupper() and not re.search(r"[.:;,$]$|\$", t)
                        and not _ANY_HEADING.match(lines[i]) and (i == 0 or not lines[i - 1].strip())):
                    cands.append((i, t, False, 7))
                    break
        if cands:
            # the shallowest headings first; among them a chapter title opens a page: the nearest at a page top
            top = min(c[3] for c in cands)
            best = [c for c in cands if c[3] == top]
            i, t, _, _ = next((c for c in best if c[2]), best[0])
            found.append((i, n, t))
            last = at
    # printed labels are stronger evidence: "CHAPTER" / "3" / title, "Chapter 3" / title, "Lecture 3" / title
    labelled: dict[int, tuple[int, int, str]] = {}
    content = [k for k, l in enumerate(lines) if l.strip() and not _PAGE_LINE.match(l.strip()) and "pdf#page=" not in l]
    for pos, k in enumerate(content):
        t = re.sub(r"^#{1,6}\s+", "", lines[k].strip())
        m = re.fullmatch(r"(?:chapter|lecture)\s+(\d{1,3})", t, re.I)
        nxt = content[pos + 1:pos + 3]
        if not m and re.fullmatch(r"chapter|lecture", t, re.I) and nxt and re.fullmatch(r"(?:#{1,6}\s+)?\d{1,3}", lines[nxt[0]].strip()):
            m = re.search(r"\d+", lines[nxt[0]])
            nxt = content[pos + 2:pos + 4]
        if not m or not nxt:
            continue
        h = _ANY_HEADING.match(lines[nxt[0]])
        if h and not _SECTION.match(lines[nxt[0]]):
            labelled.setdefault(int(m.group(1) if m.lastindex else m.group(0)), (nxt[0], int(m.group(1) if m.lastindex else m.group(0)), h.group(1)))
    if labelled:
        merged = {f[1]: f for f in found}
        merged.update(labelled)
        found = [merged[n] for n in sorted(merged)]
        found = [f for k, f in enumerate(found) if k == 0 or f[0] > found[k - 1][0]]
    return [f for k, f in enumerate(found) if k == 0 or f[1] > found[k - 1][1]]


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
                      "body": _demote_h1("\n".join(lines[:cuts[0][0]]).strip("\n"))})
    for k, (start, kind, n, title) in enumerate(cuts):
        end = cuts[k + 1][0] if k + 1 < len(cuts) else len(lines)
        body = "\n".join(lines[start + 1:end]).strip("\n")
        notes.append({"title": title, "kind": kind, "chapter": n or None, "body": body})
    notes = _split_back_matter(notes)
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


_BACK_ALWAYS = re.compile(r"^(?:(?:subject|author|general|name)\s+)?index|epilogue|afterword|list of (?:figures|tables)$", re.I)
_BACK_LONG = re.compile(r"^(?:bibliography|references|works cited|glossary)$", re.I)


def _heading_name(line: str) -> str | None:
    m = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
    if not m:
        return None
    t = re.sub(r"\s+\^[\w-]+$", "", m.group(1))
    t = re.sub(r"[*_`]", "", t).strip()
    return re.sub(r"^(?:\d+(?:\.\d+)*|[A-Z])[.:]?\s+", "", t).strip()


def _split_back_matter(notes: list[dict]) -> list[dict]:
    """Back matter without a bookmark of its own (a bibliography, an index) ends up at the end of the last chapter
    or inside another back-matter note: cut it into its own back-matter note at its heading. In the last chapter a
    bibliography counts only when it is long (a chapter's own short reference list stays)."""
    last_ch = max((k for k, n in enumerate(notes) if n["kind"] == "chapter"), default=None)
    if last_ch is None:
        return notes
    out = notes[:last_ch]
    queue = list(notes[last_ch:])
    while queue:
        n = queue.pop(0)
        lines = n["body"].split("\n")
        own = re.sub(r"\W+", "", n["title"]).lower()
        total = max(1, sum(len(l) for l in lines))
        in_code, cut = False, None
        for i, line in enumerate(lines):
            if line.strip().startswith(("```", "~~~")):
                in_code = not in_code
                continue
            name = None if in_code else _heading_name(line)
            if not name or re.sub(r"\W+", "", name).lower() == own:
                continue
            if _BACK_ALWAYS.match(name) and (i > 0 or n["kind"] != "chapter"):
                cut = (i, name)
            elif _BACK_LONG.match(name):
                # the section's own length, up to the next back-matter heading
                j = next((k for k in range(i + 1, len(lines)) if (h := _heading_name(lines[k]))
                          and (_BACK_ALWAYS.match(h) or _BACK_LONG.match(h))), len(lines))
                size = sum(len(l) for l in lines[i:j])
                if n["kind"] != "chapter" or size >= 0.3 * total or size >= 20000:
                    cut = (i, name)
            if cut:
                break
        if not cut:
            out.append(n)
            continue
        i, name = cut
        head = "\n".join(lines[:i]).strip("\n")
        if head.strip() and re.sub(r"<!--[^>]*-->", "", head).strip():
            out.append({**n, "body": head})
        title = name.title() if name.isupper() else name[:1].upper() + name[1:]
        queue.insert(0, {"title": title, "kind": "back", "chapter": None, "body": "\n".join(lines[i + 1:]).strip("\n")})
    return out


_JUNK_TITLE = re.compile(r"^(?:[0-9a-f]{16,}(?:\.pdf)?|.*\.(?:pdf|tex|indd|docx?)|untitled|bookmark\s*\d*)$", re.I)
_WRAPPER = re.compile(r"^(?:part|book|volume|vol\.|unit|module)\b|^[IVXLC]{1,6}(?:[.:]|\s)\s*\S", re.I)
_DOTTED = re.compile(r"^(?:section\s+)?\d+\.\d+")
# unnumbered bookmarks that belong to the chapter before them
_ATTACH = re.compile(r"^(?:exercises?|problems?|notes|chapter notes|end ?notes|bibliographic(?:al)? (?:and historical )?notes|"
                     r"further reading|summary|key (?:terms|points|takeaways)|questions|solutions?)\b(?: for .*)?$", re.I)
_FRONT = re.compile(r"^(?:cover|front ?cover|back ?cover|authors?|contributors|title(?: page)?|half[ -]?title|copyright|dedication|epigraph|"
                    r"(?:table of )?contents|brief contents|preface.*|foreword.*|acknowledge?ments?|about (?:this|the) .*|"
                    r"(?:list of|frequently used) .*|notation.*|abbreviations|symbols|how to (?:use|read) this book|"
                    r"praise for .*|other books.*|welcome|errata)$", re.I)
_BACK = re.compile(r"^(?:references|bibliography|works cited|index|subject index|author index|glossary|"
                   r"appendi(?:x|ces)\b.*|hints?(?: and solutions)? (?:to|for) .*|solutions to .*|answers to .*|"
                   r"about the authors?|authors'? biograph(?:y|ies)|colophon|afterword|epilogue|endnotes)$", re.I)


def _children(outline: list[dict]) -> list[list[int]]:
    kids: list[list[int]] = [[] for _ in outline]
    stack: list[int] = []
    for k, e in enumerate(outline):
        while stack and outline[stack[-1]]["level"] >= e["level"]:
            stack.pop()
        if stack:
            kids[stack[-1]].append(k)
        stack.append(k)
    return kids


def outline_cuts(outline: list[dict]) -> list[dict] | None:
    """Chapter and back-matter cuts from the PDF's bookmarks, numbered or not.

    Part-like bookmarks (Part I, II Linear Models, Core Material, or a single bookmark wrapping the whole book) are
    expanded: their chapters are the units, and the Part's page opens its first chapter. Unnumbered bookmarks at
    chapter level such as Exercises or Notes stay with the chapter before them. Leading front-matter bookmarks
    (preface, contents, acknowledgements ...) are left out (they fall into the front-matter note); trailing
    references, index and appendices become back-matter cuts. Chapters keep their bookmark numbers when the
    bookmarks number them; otherwise "chapter" is None. None when fewer than two chapters are found."""
    if not outline:
        return None
    outline = [e for e in outline if not _JUNK_TITLE.match(_outline_title(e["title"]))]
    if not outline:
        return None
    kids = _children(outline)
    title = lambda k: _outline_title(outline[k]["title"])

    def chapterish(k: int) -> bool:          # could this bookmark be a chapter (not a section, not boilerplate)?
        t = title(k)
        return not _DOTTED.match(t) and (bool(OUTLINE_CHAPTER.match(t)) or bool(kids[k]))

    def is_wrapper(k: int) -> bool:
        c, t = kids[k], title(k)
        if not c or OUTLINE_CHAPTER.match(t) or _DOTTED.match(t):
            return False
        if _WRAPPER.match(t):
            return True
        good = [j for j in c if chapterish(j) and not _ATTACH.match(title(j))]
        if len(good) < 2 or len(good) < 0.6 * len(c) or not any(kids[j] for j in c) or _FRONT.match(t):
            return False
        if outline[c[0]]["page"] <= outline[k]["page"]:
            return False                            # a chapter starts on its first section's page; a Part does not
        pages = sorted(outline[j]["page"] for j in good)
        gaps = sorted(b - a for a, b in zip(pages, pages[1:]))
        return gaps[len(gaps) // 2] >= 8            # chapter-sized children, not the sections of one chapter

    units: list[tuple[int, int]] = []         # (bookmark index, start page)

    def walk(sibs: list[int], carry: int | None, generic: bool) -> None:
        # a Part titled as such (Part I, II Linear Models) at any depth; an untitled grouping (Core Material) only
        # once, and only when few siblings look like one (many of them means these are the chapters)
        cand = [k for k in sibs if is_wrapper(k) and not _BACK.match(title(k))]
        titled = {k for k in cand if _WRAPPER.match(title(k))}
        untitled = len(cand) - len(titled)
        # chapters beside the groupings: when plain chapters outnumber them, a "grouping" is a long chapter
        plain = sum(1 for k in sibs if k not in cand and kids[k] and not _FRONT.match(title(k))
                    and not _BACK.match(title(k)))
        allow = generic and untitled <= 4 and untitled >= plain
        for n, k in enumerate(sibs):
            start = outline[k]["page"] if carry is None or n else min(carry, outline[k]["page"])
            if k in titled or (allow and k in cand):
                walk(kids[k], start, False)
            else:
                units.append((k, start))

    roots = [k for k, e in enumerate(outline) if not any(k in c for c in kids)]
    # one bookmark wrapping the whole book (the book's title, or a mislevelled first chapter): its children are the
    # top level; it is a chapter of its own only when it has text before its first child
    carry = None
    if len(roots) == 1 and len(kids[roots[0]]) >= 2:
        r = roots[0]
        if not _FRONT.match(title(r)) and outline[kids[r][0]]["page"] > outline[r]["page"] + 1:
            units.append((r, outline[r]["page"]))
        else:
            carry = outline[r]["page"]
        roots = kids[r]
    walk(roots, carry, True)
    if len(units) < 2:
        return None

    # classify: front (leading), chapters, attached (Exercises after a chapter), back (trailing)
    numbered = [bool(OUTLINE_CHAPTER.match(title(k))) for k, _ in units]
    boiler = [bool(_FRONT.match(title(k)) or _BACK.match(title(k)) or _ATTACH.match(title(k))) for k, _ in units]
    nums = [int(OUTLINE_CHAPTER.match(title(units[i][0])).group(1)) for i in range(len(units)) if numbered[i]]
    any_kids = any(kids[k] for k, _ in units)
    if len(nums) >= 2:
        if not all(b > a for a, b in zip(nums, nums[1:])):
            return None               # numbers out of order: these bookmarks are not a chapter list
        lo = numbered.index(True)
        hi = len(numbered) - 1 - numbered[::-1].index(True)
        mains = [i for i in range(len(units)) if numbered[i] or (lo < i < hi and not boiler[i]
                                                                  and (kids[units[i][0]] or not any_kids))]
        use_numbers = True
    else:
        mains = [i for i in range(len(units)) if not boiler[i] and (kids[units[i][0]] or not any_kids)]
        use_numbers = False
        if len(mains) < 3:
            return None               # two unnumbered "chapters" are more likely a title and a stray bookmark
        keys = {_title_key(title(units[i][0])) for i in mains}
        if len(keys) < len(mains) * 0.8:
            return None               # repeated titles: not a chapter list
    starts = sorted(units[i][1] for i in mains)
    gaps = sorted(b - a for a, b in zip(starts, starts[1:]))
    span = starts[-1] - starts[0]
    if gaps and gaps[len(gaps) // 2] < (3 if use_numbers else 8) and span < 40:
        return None                   # "chapters" a page or two apart: the sections of a paper, not a book
    if not use_numbers and len(mains) >= 3 and gaps[-1] > 0.7 * span and gaps[-1] > 5 * gaps[0]:
        return None                   # one "chapter" holds nearly the whole book: the nesting is broken
    first, last = mains[0], mains[-1]
    # Exercises / Notes right after the last chapter still belong to it
    while last + 1 < len(units) and _ATTACH.match(title(units[last + 1][0])):
        last += 1
    mains_set = set(mains)
    cuts: list[dict] = []
    lead = None
    kids_main = sum(1 for i in mains if kids[units[i][0]]) >= 0.6 * len(mains)
    for i, (k, start) in enumerate(units):
        t, e = title(k), outline[k]
        if i < first:
            continue                                            # front matter: everything before the first chapter
        # a short bookmark without sections between chapters that have them: a Part opener for the next chapter
        if (first < i < last and kids_main and i not in mains_set and not kids[k] and not boiler[i]
                and not numbered[i] and i + 1 in mains_set and 0 <= units[i + 1][1] - start <= 12):
            lead = (t, e["page"])
            continue
        if i > last:
            cuts.append({"kind": "back", "chapter": None, "title": t, "page": e["page"], "start": start,
                         "match": e["title"]})
        elif i in mains_set or not _ATTACH.match(t):
            m = OUTLINE_CHAPTER.match(t)
            chapter = int(m.group(1)) if (m and use_numbers) else None
            cuts.append({"kind": "chapter", "chapter": chapter, "title": m.group(2).strip() if chapter else t,
                         "page": e["page"], "start": start, "match": e["title"]})
            if lead:
                cuts[-1].update(start=min(start, lead[1]), lead=lead[0])
                lead = None
        # else: Exercises/Notes after a chapter stay in it
    for n, c in enumerate([c for c in cuts if c["kind"] == "chapter"], 1):
        c["seq"] = n                  # place in the whole book (a page selection converts only some chapters)
    merged: list[dict] = []
    for c in cuts:                    # "Appendices" > "Appendix A" on the same page is one note
        if merged and c["kind"] == "back" and merged[-1]["kind"] == "back" and merged[-1]["start"] == c["start"]:
            continue
        merged.append(c)
    return merged if sum(1 for c in merged if c["kind"] == "chapter") >= 2 else None


_LABEL = re.compile(r"^(?:#{1,6}\s+)?(?:(?:chapter|lecture|appendix|part)(?:\s+[\dA-Z]{1,4})?\.?|\d{1,3}|[A-Z])\s*$", re.I)


def _dup_key(text: str) -> str:
    t = re.sub(r"^#{1,6}\s+", "", text.strip())
    t = re.sub(r"^(?:lecture|chapter|appendix)\s+[\dA-Z]{1,4}[.:]?\s*", "", t, flags=re.I)
    return _title_key(t)


def _drop_repeated_title(body: list[str], title: str) -> list[str]:
    """The note's H1 is the title: a running header or a "Lecture 21. Pivoting" line repeating it at the top goes."""
    want, seen = _dup_key(title), 0
    if not want:
        return body
    out = list(body)
    for k, line in enumerate(body):
        t = line.strip()
        if not t or _PAGE_LINE.match(t) or "pdf#page=" in t:
            continue
        seen += 1
        if seen > 6:
            break
        if len(t) <= 160 and _dup_key(t) == want:
            out[k] = None
    return [l for l in out if l is not None]


def _section_numbers(starts: list, lines: list[str]) -> None:
    """Unnumbered bookmarks: a chapter whose sections are numbered "5.1", "5.2" is chapter 5. A chapter without
    numbered sections takes the number before the next one. Used only when the numbers run in order."""
    todo = [(n, c) for n, (_, c) in enumerate(starts) if c["kind"] == "chapter" and c["chapter"] is None]
    if not todo:
        return
    found: dict[int, int] = {}
    for n, c in todo:
        i = starts[n][0]
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        for line in lines[i:end]:
            m = re.match(r"^#{1,6} +(\d{1,3})\.\d{1,2}\b", line)
            if m:
                found[n] = int(m.group(1))
                break
    if len(found) < max(1, len(todo) // 2):
        return
    # the printed number minus the chapter's place among the bookmarks must be the same for all of them
    offsets = {found[n] - c["seq"] for n, c in todo if n in found and c.get("seq")}
    if len(offsets) == 1:
        off = offsets.pop()
        for n, c in todo:
            if c.get("seq") and c["seq"] + off >= 0:
                c["chapter"] = c["seq"] + off
        return
    seq = [found[n] for n, _ in todo if n in found]
    if all(b > a for a, b in zip(seq, seq[1:])):
        for n, c in todo:
            if n in found:
                c["chapter"] = found[n]


def _drop_bare_number(body: list[str], n: int) -> list[str]:
    seen = 0
    for k, line in enumerate(body):
        t = line.strip()
        if not t or _PAGE_LINE.match(t) or "pdf#page=" in t:
            continue
        seen += 1
        if re.fullmatch(rf"(?:#{{1,6}}\s+)?(?:chapter\s+)?{n}", t, re.I):
            return body[:k] + body[k + 1:]
        if seen >= 4:
            break
    return body


def _demote_h1(body: str) -> str:
    """The note's title is its only H1: a level-1 heading left in the body (a Part title) moves down one level, and
    the headings below it with it."""
    lines, in_code, heads = body.split("\n"), False, []
    for i, line in enumerate(lines):
        if line.strip().startswith(("```", "~~~")):
            in_code = not in_code
        elif not in_code and re.match(r"^#{1,6} \S", line):
            heads.append(i)
    if not any(lines[i].startswith("# ") for i in heads):
        return body
    for i in heads:
        if not lines[i].startswith("######"):
            lines[i] = "#" + lines[i]
    return "\n".join(lines)


def split_book_outline(md: str, book: str, outline: list[dict]) -> list[dict] | None:
    """Cut a book note (with its page markers) at the PDF's own chapter bookmarks. None when the bookmarks have no
    numbered chapters or fewer than two of them fall in the converted pages.

    Each chapter starts on its bookmark's page (or the page of a Part bookmark just before it), at the chapter
    heading when that page has one. Unnumbered bookmarks at chapter level stay with the chapter before them
    (e.g. Exercises); before the first chapter they are front matter, after the last one back matter (References,
    Index, appendices). Nothing is dropped except the matched chapter heading lines."""
    cuts = outline_cuts(outline or [])
    if not cuts:
        return None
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

    def line_for(c: dict, upto: int | None) -> int | None:
        """First line of the cut: the marker of its start page (or the next converted page before the following
        cut), moved to the chapter heading when that page shows it."""
        cand = [(i, p) for i, p in page_at if p >= c["start"] and (upto is None or p < upto)]
        if not cand:
            return None
        i0, p0 = cand[0]
        if c.get("lead"):            # a Part opener: cut at its title (its bookmark may point a page early)
            key = _title_key(c["lead"])
            stop = next((i for i, p in page_at if p > p0 + 1), len(lines))
            for i in range(i0 + 1, stop):
                t = re.sub(r"^#{1,6}\s+", "", lines[i].strip())
                if t and len(t) <= 120 and _title_key(t) == key:
                    return i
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
                    num = re.match(r"^(?:chapter\s+)?(\d{1,3})(?![.\d])", (h.group(1) if h else text).strip(), re.I)
                    if num:
                        c["ocr_number"] = int(num.group(1))
                    else:                       # the number on a line of its own next to the title ("1", "Chapter 1")
                        near = [k for k in range(max(0, i - 6), min(len(lines), i + 7))
                                if k != i and lines[k].strip() and not _PAGE_LINE.match(lines[k])
                                and "pdf#page=" not in lines[k]]
                        near = sorted(near, key=lambda k: abs(k - i))[:3]
                        for k in near:
                            bare = re.match(r"^(?:#{1,6}\s+)?(?:chapter\s+)?(\d{1,3})\s*$", lines[k].strip(), re.I)
                            if bare:
                                c["ocr_number"], c["number_line"] = int(bare.group(1)), k
                                break
                    # labels printed above the title ("Lecture 1", "CHAPTER" / "3", "Appendix A") open the chapter
                    top, labels = i, []
                    for k in range(i - 1, max(i0, i - 8), -1):
                        t = lines[k].strip()
                        if not t or "pdf#page=" in t:
                            continue
                        if _PAGE_LINE.match(t) or not _LABEL.match(t):
                            break
                        top = k
                        labels.append(k)
                    c["label_lines"] = labels
                    # a Part page before the chapter page opens the chapter; otherwise cut at the title itself
                    return i0 if p0 < c["page"] else top
        return i0

    starts: list[tuple[int, dict]] = []
    for n, c in enumerate(cuts):
        upto = cuts[n + 1]["start"] if n + 1 < len(cuts) else None
        i = line_for(c, upto)
        if i is not None and (not starts or i > starts[-1][0]):
            starts.append((i, c))
    if sum(1 for _, c in starts if c["kind"] == "chapter") < 2:
        return None

    # unnumbered bookmarks: take the chapter numbers printed in the headings when they run in order
    ocr = [c.get("ocr_number") for _, c in starts if c["kind"] == "chapter" and c["chapter"] is None]
    if ocr and all(x is not None for x in ocr) and all(b > a for a, b in zip(ocr, ocr[1:])):
        for _, c in starts:
            if c["kind"] == "chapter" and c["chapter"] is None:
                c["chapter"] = c["ocr_number"]
    _section_numbers(starts, lines)
    notes: list[dict] = []
    head = "\n".join(lines[:starts[0][0]])
    if strip_page_markers(head + "\n").strip():
        notes.append({"title": "Front matter", "kind": "front", "chapter": None, "body": _demote_h1(head.strip("\n"))})
    for n, (i, c) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        drop = {c.get("heading_line"), c.get("number_line") if c["chapter"] is not None else None,
                *c.get("label_lines", [])}
        body = [line for k, line in enumerate(lines[i:end], i) if k not in drop]
        if c["chapter"] is not None:          # a bare chapter number left near the top
            body = _drop_bare_number(body, c["chapter"])
        body = _drop_repeated_title(body, c["title"])
        if c["kind"] == "back" and c["title"].islower():
            c["title"] = c["title"][:1].upper() + c["title"][1:]
        notes.append({"title": c["title"], "kind": c["kind"], "chapter": c["chapter"], "seq": c.get("seq"),
                      "body": _demote_h1(_shift_headings("\n".join(body).strip("\n")))})
    notes = _split_back_matter(notes)
    width = max(2, len(str(max([c["chapter"] or 0 for _, c in starts] + [len(starts)]))))
    used: set[str] = set()
    back_no, seq = 90, 0
    for note in notes:
        if note["kind"] == "front":
            stem = "00 Front matter"
        elif note["kind"] == "chapter":
            seq = note.get("seq") or seq + 1
            stem = f"{(note['chapter'] if note['chapter'] is not None else seq):0{width}d} {safe_name(note['title'])}"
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
    return front + nav + "\n\n" + heading + "\n\n" + tidy_body(note["body"]).strip("\n") + "\n"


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
    """Remove the hidden per-page comments (and the blank lines after them); they are only needed for heading repair.
    A marker that ended up inside a line (a paragraph running across a page break) goes too."""
    return INLINE_PAGE_MARKER.sub("", PAGE_MARKER.sub("", md))


INLINE_PAGE_MARKER = re.compile(r"[ \t]*<!-- pdf2md:page=\d+ -->")
# watermarks and blank-page filler that carry no content
JUNK_LINE = re.compile(r"^[ \t>]*(?:\[?\*?OceanofPDF\.com\*?\]?(?:\([^)]*\))?|Taylor & Francis(?: Group)?|"
                       r"<?https?://(?:www\.)?taylorandfrancis\.com/?>?)[ \t]*$", re.I | re.M)
_CODE_SPLIT = re.compile(r"(^[ \t]*(`{3,}|~{3,}).*?^[ \t]*\2[ \t]*$|`[^`\n]+`)", re.S | re.M)


def single_title_only(md: str) -> str:
    """A paper written as one note: its sections were read as H1s next to the title. Keep the first H1 (the
    title) and move every other heading down one level."""
    lines, in_code, heads = md.split("\n"), False, []
    for i, line in enumerate(lines):
        if line.strip().startswith(("```", "~~~")):
            in_code = not in_code
        elif not in_code and re.match(r"^#{1,6} \S", line):
            heads.append(i)
    h1 = [i for i in heads if lines[i].startswith("# ")]
    if len(h1) < 2:
        return md
    for i in heads:
        if i != h1[0] and not lines[i].startswith("######"):
            lines[i] = "#" + lines[i]
    return "\n".join(lines)


def tidy_body(md: str) -> str:
    """Last touches on a finished note body, outside code: drop watermark/filler lines and escape a literal \"[\" right
    before a wikilink (\"[[[Ref#^x|KLC98]]; ...]\" would not be read as a link by Obsidian)."""
    parts = _CODE_SPLIT.split(md)
    out, k = [], 0
    while k < len(parts):
        seg = parts[k]
        if k % 3 == 0:
            seg = JUNK_LINE.sub("", seg)
            seg = re.sub(r"(?<![\\\[])\[(?=\[\[[^\[\]])", r"\\[", seg)
            out.append(seg)
            k += 1
        else:
            out.append(seg)
            k += 2                      # skip the fence-marker capture group
    return re.sub(r"\n{3,}", "\n\n", "".join(out))


def to_plain(text: str, assets_rel: str, pdf_rel: str) -> str:
    """Obsidian syntax -> standard Markdown: ![[x.png]] -> ![](assets/x.png), [[a|b]] -> [b](a.md), PDF page links."""
    q = lambda v: urllib.parse.quote(v, safe="/#=")
    text = re.sub(r"\[\[[^\]|#]+#page=(\d+)\|([^\]]+)\]\]", lambda m: f"[{m[2]}]({q(pdf_rel)}#page={m[1]})", text)
    text = re.sub(r"!\[\[([^\]|]+)\]\]", lambda m: f"![{Path(m[1]).stem}]({q(assets_rel + '/' + m[1])})", text)
    return re.sub(r"\[\[([^\]|#]+)\|([^\]]+)\]\]", lambda m: f"[{m[2]}]({q(m[1] + '.md')})", text)
