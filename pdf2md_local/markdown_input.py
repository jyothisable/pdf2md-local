"""Markdown in, structured notes out: every finishing step of a conversion, without the conversion.

A Markdown book or long note (for example one converted elsewhere, or written by hand) is split into chapter notes
at its own headings, with a contents note and Previous / Contents / Next links; maths is checked (not rewritten); theorem-like paragraphs become callouts and "Figure 2.1"-style references become links
(when enabled); links to headings and block ids are retargeted to the note that now holds them; footnotes follow the
text that cites them. The source note is never modified, and nothing is overwritten.

Figures stay where they are: embeds keep their names (Obsidian finds them in the vault), and in the plain flavour
they become relative links to the existing files.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import time
import urllib.parse
from pathlib import Path

from pdf2md_local.latex import validate_document
from pdf2md_local.notes import render_index, render_note, strip_page_markers, to_plain, unique_dir, unique_path, yaml_str, tidy_body
from pdf2md_local import ebook

MARKDOWN_SUFFIXES = {".md", ".markdown"}
_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_EMBED = re.compile(r"!\[\[([^\]|#]+?)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]")
_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\((<[^>]+>|[^)\s]+)(?:\s+\"[^\"]*\")?\)")
_WIKI_HEADING = re.compile(r"(?<!!)\[\[#([^\]|]+)(?:\|([^\]]*))?\]\]")
_MD_ANCHOR = re.compile(r"(?<!!)\[([^\]]+)\]\(#([^)\s]+)\)")
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp", ".avif"}


def split_frontmatter(text: str) -> tuple[dict, str, str]:
    """(simple key: value pairs, raw frontmatter block or "", body). The block is kept verbatim for the index."""
    m = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*\n", text, re.S)
    if not m:
        return {}, "", text
    fields = {}
    for line in m.group(1).split("\n"):
        kv = re.match(r"^([A-Za-z_][\w-]*):[ \t]*(.*)$", line)
        if kv:
            fields[kv.group(1)] = kv.group(2).strip().strip('"\'')
    return fields, m.group(1), text[m.end():]


def headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line, level, text) of every ATX heading outside fenced code."""
    out, in_code = [], False
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            in_code = not in_code
            continue
        m = None if in_code else _HEADING.match(line)
        if m:
            out.append((i, len(m.group(1)), m.group(2)))
    return out


def chapter_level(heads: list[tuple[int, int, str]]) -> tuple[int | None, int | None]:
    """(chapter level, line of a lone title heading to leave out). The shallowest level used at least twice; a single
    heading above it is the document's title."""
    levels = sorted({lvl for _, lvl, _ in heads})
    title = None
    for lvl in levels:
        at = [h for h in heads if h[1] == lvl]
        if len(at) >= 2:
            return lvl, title
        if title is None:
            title = at[0][0]
    return None, title


def _slug(text: str) -> str:
    """GitHub-style heading anchor."""
    t = re.sub(r"[^\w\- ]", "", text.strip().lower())
    return re.sub(r"\s", "-", t)


def _key(text: str) -> str:
    return re.sub(r"[\W_]+", "", _plain_heading(text).lower())


def _plain_heading(text: str) -> str:
    t = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    return re.sub(r"\s+\^[\w-]+$", "", t).strip()


def find_image(name: str, src_dir: Path, vault: Path | None) -> Path | None:
    """An embedded file by name: next to the note, in a sibling *_assets/assets folder, else anywhere in the vault."""
    name = urllib.parse.unquote(name.strip())
    if Path(name).suffix.lower() not in IMAGE_EXT:
        return None
    direct = (src_dir / name)
    if direct.is_file():
        return direct
    base = Path(name).name
    for d in [src_dir, *sorted(p for p in src_dir.iterdir() if p.is_dir() and re.search(r"assets|attachments|images", p.name, re.I))]:
        if (d / base).is_file():
            return d / base
    if vault:
        for p in vault.rglob(base):
            if ".obsidian" not in p.parts and ".trash" not in p.parts and p.is_file():
                return p
    return None


def retarget_links(notes: list[dict], plain: bool) -> int:
    """Links to headings and block ids inside the original note point at the note that now holds them."""
    by_heading: dict[str, tuple[str, str]] = {}
    by_slug: dict[str, tuple[str, str]] = {}
    by_block: dict[str, str] = {}
    by_key: dict[str, tuple[str, str]] = {}           # Obsidian drops ":", "#" ... from heading links
    for n in notes:
        title = n["title"]
        for key in {title, f"{n['chapter']} {title}" if n.get("chapter") is not None else title}:
            by_heading.setdefault(key.lower(), (n["file"], ""))
            by_slug.setdefault(_slug(key), (n["file"], ""))
            by_key.setdefault(_key(key), (n["file"], ""))
        for _, _, text in headings(n["body"].split("\n")):
            t = _plain_heading(text)
            by_heading.setdefault(t.lower(), (n["file"], "#" + t))
            by_key.setdefault(_key(t), (n["file"], "#" + t))
            by_slug.setdefault(_slug(t), (n["file"], "#" + t))
        for b in re.findall(r"\s\^([\w-]+)\s*$", n["body"], re.M):
            by_block.setdefault(b, n["file"])
    count = 0
    for n in notes:
        out, in_code = [], False
        for line in n["body"].split("\n"):
            if _FENCE.match(line):
                in_code = not in_code
            if in_code or ("[[#" not in line and "](#" not in line):
                out.append(line)
                continue

            def make(file: str, where: str, label: str | None) -> str:
                nonlocal count
                count += 1
                if where and not where.startswith("#^"):      # Obsidian heading links cannot hold : # | ^ [ ]
                    where = "#" + re.sub(r"\s+", " ", re.sub(r"[:#|^\[\]]", " ", where[1:])).strip()
                if file == n["file"]:
                    if not where:
                        return label or file
                    return (f"[{label or where[1:]}](#{_slug(where[1:].lstrip('^'))})" if plain
                            else f"[[{where}{'|' + label if label else ''}]]")
                if plain:
                    return f"[{label or (where[1:] if where else file)}]({urllib.parse.quote(file + '.md')}" + (
                        f"#{_slug(where[1:])}" if where else "") + ")"
                return f"[[{file}{where}|{label}]]" if label else f"[[{file}{where}]]"

            def wiki(m: re.Match) -> str:
                target, label = m.group(1).strip(), m.group(2)
                if target.startswith("^"):
                    f = by_block.get(target[1:])
                    return make(f, "#" + target, label) if f else m.group(0)
                hit = by_heading.get(_plain_heading(target).lower()) or by_key.get(_key(target))
                if not hit and "#" in target:          # a heading path ([[#Chapter#Section]]): the last part
                    last = target.rsplit("#", 1)[1]
                    hit = by_heading.get(_plain_heading(last).lower()) or by_key.get(_key(last))
                return make(hit[0], hit[1], label) if hit else m.group(0)

            def anchor(m: re.Match) -> str:
                hit = by_slug.get(m.group(2).lower())
                return make(hit[0], hit[1], m.group(1)) if hit else m.group(0)

            out.append(_MD_ANCHOR.sub(anchor, _WIKI_HEADING.sub(wiki, line)))
        n["body"] = "\n".join(out)
    return count


def plain_images(text: str, src_dir: Path, out_dir: Path, vault: Path | None) -> str:
    """Plain flavour: ![[x.png|400]] -> ![](relative/path/x.png) to the existing file."""
    def sub(m: re.Match) -> str:
        found = find_image(m.group(1), src_dir, vault)
        if not found:
            return m.group(0)
        rel = os.path.relpath(found, out_dir)
        return f"![{Path(found).stem}]({urllib.parse.quote(rel)})"
    return _EMBED.sub(sub, text)


def convert_markdown(a: argparse.Namespace, src: Path) -> None:
    from pdf2md_local.convert import find_vault_root, run_backup  # noqa: PLC0415  (avoid an import cycle)
    from pdf2md_local.structure import apply_callouts  # noqa: PLC0415
    from pdf2md_local.xref import add_anchors, link_references  # noqa: PLC0415
    t0 = time.time()
    if a.pages:
        print("warning: --pages applies to PDFs only; the whole note is used", flush=True)
    out = (a.out.expanduser().resolve() if a.out else src.parent)
    vault = find_vault_root(out if out.suffix.lower() != ".md" else out.parent) or find_vault_root(src.parent)
    flavor = a.flavor if a.flavor != "auto" else ("obsidian" if vault else "plain")
    plain = flavor == "plain"
    callouts_on = a.callouts == "on" or (a.callouts == "auto" and flavor == "obsidian")
    cross_on = a.cross_links == "on" or (a.cross_links == "auto" and flavor == "obsidian")

    text = src.read_text(encoding="utf-8-sig")
    fields, raw_front, body = split_frontmatter(text)
    title = fields.get("title") or src.stem
    lines = body.split("\n")
    heads = headings(lines)
    print(f"[1/4] Markdown: {src.name} ({len(lines)} lines, {len(heads)} headings)", flush=True)

    # chapters are the shallowest repeated heading level; contents markers go right before them
    level, title_line = chapter_level(heads)
    toc, marked = [], [ebook.DOC_MARK.format(0), ""]
    chapter_lines = {i: (lvl, t) for i, lvl, t in heads if lvl == level}
    for i, line in enumerate(lines):
        if i in chapter_lines:
            marked += [ebook.TOC_MARK.format(len(toc)), ""]
            toc.append({"level": 1, "title": _plain_heading(chapter_lines[i][1]), "doc": 0, "anchor": f"h{i}"})
        marked.append(line)
    print(f"[2/4] structure: {len(toc)} chapter heading(s) at level {level or '-'}", flush=True)
    # the note is already Markdown with Obsidian maths: it is checked, never rewritten (callout maths, spacing ...)
    md = "\n".join(marked) + "\n"
    issues = validate_document(strip_page_markers(md))
    print(f"[3/4] math check: {len(issues)} problem(s)", flush=True)
    for ln, why, snip in issues[:20]:
        print(f"  body line {ln}: {why}: {snip}")

    if out.suffix.lower() != ".md":
        out = out / f"{src.stem}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out = unique_path(out)
    notes = ebook.split_ebook(md, toc, title) if a.split_chapters and len(toc) >= 2 else None
    if a.split_chapters and not notes:
        print("warning: no chapters found (fewer than two headings at one level); writing a single note instead")
    folder = unique_dir(out.with_suffix("")) if notes else None
    if a.backup_command and not a.no_backup and find_vault_root(out.parent):
        run_backup(a.backup_command)

    work = notes if notes else [{"file": out.stem, "title": title, "kind": "chapter", "chapter": None,
                                 "body": md.strip("\n")}]
    for n in work:
        n["body"] = re.sub(r"^<!-- pdf2md:toc=\d+ -->[ \t]*\n?", "", n["body"], flags=re.M)
        n["warnings"] = len(validate_document(strip_page_markers(n["body"] + "\n")))
    footnotes = ebook.take_footnotes(work)
    n_callouts = n_links = 0
    if callouts_on:
        for n in work:
            n["body"], c = apply_callouts(n["body"], plain)
            n_callouts += c
    registry = add_anchors(work, plain) if cross_on else {}
    if cross_on:
        n_links = link_references(work, registry, plain)
    ebook.put_footnotes(work, footnotes)
    for n in work:
        n["body"] = re.sub(r"\n{3,}", "\n\n", strip_page_markers(n["body"] + "\n").strip("\n"))
    if notes:                    # a section that only held footnotes (they moved to the text citing them)
        notes[:] = [n for n in notes if n["kind"] == "chapter" or n["body"].strip()]
        work = notes
    n_moved = retarget_links(work, plain) if notes else 0

    date = dt.date.today().isoformat()
    written, math_warnings = [], []
    keep = "".join(f"{line}\n" for line in raw_front.split("\n")
                   if line.strip() and not re.match(r"^(title|tags|converted|source_md)\s*:", line))

    def front(text: str) -> str:
        text = text.replace("\nsource_pdf: ", "\nsource_md: ", 1).replace("tags: [pdf_import]", "tags: [md_import]", 1)
        return text.replace("\nconverted: ", "\nconverter: pdf2md (markdown pass)\nconverted: ", 1)

    if notes:
        folder.mkdir(parents=True, exist_ok=True)
        files = [n["file"] for n in notes]
        for i, n in enumerate(notes):
            note = front(render_note(n, title, src.name, files[i - 1] if i else None,
                                     files[i + 1] if i + 1 < len(files) else None, "00 Index", date, n["warnings"]))
            if plain:
                note = to_plain(plain_images(note, src.parent, folder, vault), "assets", os.path.relpath(src, folder))
            path = folder / f"{n['file']}.md"
            with open(path, "x", encoding="utf-8") as f:
                f.write(note)
            written.append(path)
            if n["warnings"]:
                math_warnings.append({"note": str(path), "count": n["warnings"]})
        index = front(render_index(notes, title, src.name, date))
        if keep:                                    # the source's own metadata (authors, source URL, licence ...)
            index = index.replace("\nconverted: ", "\n" + keep + "converted: ", 1)
        index_path = folder / "00 Index.md"
        with open(index_path, "x", encoding="utf-8") as f:
            f.write(to_plain(index, "assets", os.path.relpath(src, folder)) if plain else index)
        written.insert(0, index_path)
        main_note = index_path
        print(f"[4/4] wrote {len(notes)} notes + index to {folder} ({time.time() - t0:.0f}s)", flush=True)
        for n in notes:
            print(f"      {n['file']}  ({n['body'].count(chr(10)) + 1} lines)")
    else:
        head = (f"---\ntitle: {yaml_str(title)}\n" + keep + f"source_md: {yaml_str(src.name)}\n"
                f"converter: pdf2md (markdown pass)\nconverted: {date}\nmath_warnings: {len(issues)}\n"
                "tags: [md_import]\n---\n\n")
        note = head + tidy_body(work[0]["body"]).strip() + "\n"
        if plain:
            note = to_plain(plain_images(note, src.parent, out.parent, vault), "assets", os.path.relpath(src, out.parent))
        with open(out, "x", encoding="utf-8") as f:
            f.write(note)
        written, main_note = [out], out
        if issues:
            math_warnings.append({"note": str(out), "count": len(issues)})
        print(f"[4/4] wrote {out} ({time.time() - t0:.0f}s)", flush=True)
    print(f"      structure: {n_callouts} callout(s), {n_links} cross-reference link(s), {n_moved} retargeted link(s)")
    print("RESULT " + json.dumps({
        "pdf": str(src), "source": str(src), "format": "md", "output": str(main_note),
        "folder": str(folder) if folder else None, "notes": [str(p) for p in written], "pages_failed": [],
        "formula_images": [], "math_warnings": math_warnings, "cache_kept": False, "callouts": n_callouts,
        "cross_links": n_links, "pdf_links": 0, "url_links": 0, "book_links": n_moved,
    }, ensure_ascii=True), flush=True)
