"""The Markdown pass: every finishing step of a conversion on an existing note (no models, no Pandoc)."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pdf2md_local import convert  # noqa: E402
from pdf2md_local import markdown_input as mi  # noqa: E402

NOTE = """---
title: Scaling Book
authors: [A. Author]
source: https://example.org/book
tags: [llm]
---

> [!info] Scaling Book
> Converted from the web.

## Contents
- [[#Introduction|Introduction]]
- [[#Part 1 – Rooflines|Part 1]]

# Introduction

Intro text with $x^2$ and a footnote[^a]. See [[#Part 1 – Rooflines#Appendix A: Why?|the appendix]].

![[fig one.png|400]]

## Outline

Details. [Back](#introduction)

# Part 1 – Rooflines

> Inside a callout:
> $$
> y = mx
> $$

```python
# not a heading
x = 1
```

### Appendix A: Why?

Because. ^why

See [[#^why|this block]] and [[#Outline]].

# References

[^a]: The footnote text.
"""


class MarkdownPassTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / ".obsidian").mkdir()
        (self.dir / "book_assets").mkdir()
        (self.dir / "book_assets" / "fig one.png").write_bytes(b"png")
        self.src = self.dir / "Scaling Book.md"
        self.src.write_text(NOTE, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            convert.main([str(self.src), "--no-backup", *args])
        return json.loads(next(l for l in buf.getvalue().splitlines() if l.startswith("RESULT "))[7:])

    def test_split_retargets_links_and_keeps_everything(self):
        r = self.run_cli("--split-chapters", "-o", str(self.dir / "out"))
        folder = Path(r["folder"])
        self.assertEqual(sorted(p.stem for p in folder.glob("*.md")),
                         ["00 Front matter", "00 Index", "01 Introduction", "02 Part 1 – Rooflines"])
        intro = (folder / "01 Introduction.md").read_text()
        part = (folder / "02 Part 1 – Rooflines.md").read_text()
        self.assertIn("# Introduction\n", intro)
        self.assertEqual(intro.count("\n# "), 1)
        self.assertIn("[[02 Part 1 – Rooflines#Appendix A Why?|the appendix]]", intro)   # nested heading path
        self.assertIn("![[fig one.png|400]]", intro)                       # embeds untouched
        self.assertIn("[^a]: The footnote text.", intro)                   # follows the text citing it
        self.assertIn("> $$\n> y = mx\n> $$", part)                        # maths never rewritten
        self.assertIn("# not a heading", part)
        self.assertIn("[[#^why|this block]]", part)
        self.assertIn("[[01 Introduction#Outline]]", part)
        front = (folder / "00 Front matter.md").read_text()
        self.assertIn("[[01 Introduction|Introduction]]", front)           # chapter title -> the note
        index = (folder / "00 Index.md").read_text()
        self.assertIn("authors: [A. Author]", index)                       # the source's own metadata
        self.assertIn('source_md: "Scaling Book.md"', index)
        self.assertNotIn("References", " ".join(p.stem for p in folder.glob("*.md")))  # emptied: footnotes moved
        self.assertEqual(self.src.read_text(encoding="utf-8"), NOTE)       # the source is never changed
        self.assertEqual(r["format"], "md")

    def test_single_note_and_plain_flavour(self):
        r = self.run_cli("-o", str(self.dir / "single"))
        text = Path(r["output"]).read_text()
        self.assertIsNone(r["folder"])
        self.assertIn("[[#Part 1 – Rooflines#Appendix A: Why?|the appendix]]", text)   # one note: links as written
        self.assertIn("tags: [md_import]", text)
        r = self.run_cli("--split-chapters", "--flavor", "plain", "-o", str(self.dir / "plain"))
        intro = (Path(r["folder"]) / "01 Introduction.md").read_text()
        self.assertNotIn("[[", intro)
        self.assertIn("![fig one](../../book_assets/fig%20one.png)", intro)

    def test_chapter_level(self):
        heads = mi.headings(NOTE.split("\n"))
        self.assertEqual(mi.chapter_level(heads)[0], 1)
        playbook = [(0, 1, "Title"), (2, 2, "A"), (4, 3, "a.1"), (6, 2, "B")]
        self.assertEqual(mi.chapter_level(playbook), (2, 0))
        self.assertEqual(mi.chapter_level([(0, 1, "Only")]), (None, 0))


if __name__ == "__main__":
    unittest.main()
