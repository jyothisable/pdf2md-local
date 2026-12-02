"""E-book conversion. Structure tests need nothing; end-to-end tests need Pandoc (skipped without it)."""
import contextlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pdf2md_local import ebook as eb  # noqa: E402
from pdf2md_local import convert  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


def xhtml(body: str, title: str = "x") -> str:
    return ('<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml" '
            'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>' + title + '</title></head><body>'
            + body + "</body></html>")


DOCS = {
    "titlepage.xhtml": xhtml('<section id="titlepage"><h1>Maths Book</h1><p>A. Author</p></section>'),
    "preface.xhtml": xhtml("<section><h2>Preface</h2><p>" + "Why this book exists. " * 12 + "</p></section>"),
    "part-1.xhtml": xhtml('<section id="part-1"><h2>Part I</h2><p>Foundations</p></section>'),
    "chapter-1.xhtml": xhtml(
        '<section id="chapter-1"><hgroup><h2>I</h2><p>Vectors</p></hgroup>'
        '<p>A vector <math xmlns="http://www.w3.org/1998/Math/MathML"><semantics><mi>x</mi>'
        '<annotation encoding="application/x-tex">x \\in \\mathbb{R}^n</annotation></semantics></math> has a norm'
        '<a href="#fn1" id="fnref1" epub:type="noteref">1</a> and an endnote'
        '<a href="endnotes.xhtml#note-1" id="noteref-1" epub:type="noteref">2</a>.</p>'
        '<p><math xmlns="http://www.w3.org/1998/Math/MathML" display="block"><mi>y</mi><mo>=</mo><mn>2</mn></math></p>'
        '<p><img src="../images/fig%201.png" alt="Figure one"/></p>'
        '<section id="chapter-1-1"><h3>Inner products</h3><p>' + "Inner products measure angles. " * 8
        + '</p><pre><code class="language-python">x = 1  # a $ sign stays</code></pre>'
        '<p>See <a href="chapter-2.xhtml#chapter-2-1">matrix basics</a> and <a href="https://example.org/">the web</a>.</p>'
        '</section></section>'
        '<aside epub:type="footnote" id="fn1"><p>Also called the length.</p></aside>'),
    "chapter-2.xhtml": xhtml(
        '<section id="chapter-2"><h2>II: Matrices</h2><p>' + "Matrices are tables of numbers. " * 8 + "</p>"
        '<section id="chapter-2-1"><h3>Basics</h3><p>A matrix <math xmlns="http://www.w3.org/1998/Math/MathML">'
        '<mi>A</mi></math>.</p><p>Back to <a href="chapter-1.xhtml">chapter one</a>.</p></section></section>'),
    "endnotes.xhtml": xhtml(
        '<section id="endnotes" epub:type="endnotes" role="doc-endnotes"><h2>Endnotes</h2><ol>'
        '<li id="note-1" epub:type="endnote"><p>An endnote text. <a href="chapter-1.xhtml#noteref-1" '
        'epub:type="backlink">↩</a></p></li></ol></section>'),
    "colophon.xhtml": xhtml("<section><h2>Colophon</h2><p>Made by volunteers.</p></section>"),
}
SPINE = ["titlepage.xhtml", "preface.xhtml", "part-1.xhtml", "chapter-1.xhtml", "chapter-2.xhtml",
         "endnotes.xhtml", "colophon.xhtml"]
NAV = """<nav epub:type="toc"><ol>
<li><a href="text/titlepage.xhtml">Titlepage</a></li>
<li><a href="text/preface.xhtml">Preface</a></li>
<li><a href="text/part-1.xhtml">Maths Book</a><ol>
  <li><a href="text/part-1.xhtml">Part I: Foundations</a><ol>
    <li><a href="text/chapter-1.xhtml">I: Vectors</a><ol>
       <li><a href="text/chapter-1.xhtml#chapter-1-1">Inner products</a></li></ol></li>
    <li><a href="text/chapter-2.xhtml">II: Matrices</a></li></ol></li></ol></li>
<li><a href="text/endnotes.xhtml">Endnotes</a></li>
<li><a href="text/colophon.xhtml">Colophon</a></li>
</ol></nav>"""


def make_epub(path: Path, docs=DOCS, spine=SPINE, nav: str | None = NAV, ncx: bool = False, extra: dict | None = None,
              linear_no: tuple = ()) -> Path:
    items = "".join(f'<item id="d{i}" href="text/{n}" media-type="application/xhtml+xml"/>' for i, n in enumerate(spine))
    items += '<item id="img" href="images/fig 1.png" media-type="image/png"/>'
    if nav is not None:
        items += '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    if ncx:
        items += '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    refs = "".join(f'<itemref idref="d{i}"{" linear=\"no\"" if n in linear_no else ""}/>' for i, n in enumerate(spine))
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Maths Book</dc:title>'
           '<dc:creator>A. Author</dc:creator></metadata>'
           f'<manifest>{items}</manifest><spine{" toc=\"ncx\"" if ncx else ""}>{refs}</spine></package>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:'
                   'xmlns:container" version="1.0"><rootfiles><rootfile full-path="OEBPS/content.opf" '
                   'media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", opf)
        if nav is not None:
            z.writestr("OEBPS/nav.xhtml", xhtml(nav))
        if ncx:
            z.writestr("OEBPS/toc.ncx", '<?xml version="1.0"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>'
                       '<navPoint id="a"><navLabel><text>Preface</text></navLabel><content src="text/preface.xhtml"/></navPoint>'
                       '<navPoint id="b"><navLabel><text>1 Vectors</text></navLabel><content src="text/chapter-1.xhtml"/>'
                       '<navPoint id="c"><navLabel><text>1.1 Inner</text></navLabel>'
                       '<content src="text/chapter-1.xhtml#chapter-1-1"/></navPoint></navPoint>'
                       '<navPoint id="d"><navLabel><text>2 Matrices</text></navLabel><content src="text/chapter-2.xhtml"/>'
                       '</navPoint></navMap></ncx>')
        for name in spine:
            z.writestr(f"OEBPS/text/{name}", docs[name])
        z.writestr("OEBPS/images/fig 1.png", PNG)
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return path


class ContainerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_epub3_nav_spine_and_metadata(self):
        book = eb.Epub(make_epub(self.dir / "b.epub", linear_no=("colophon.xhtml",)))
        self.assertEqual(book.title, "Maths Book")
        self.assertEqual(book.author, "A. Author")
        self.assertEqual(book.spine[-1], "OEBPS/text/colophon.xhtml")             # non-linear documents go last
        self.assertEqual([(e["level"], e["title"]) for e in book.toc][:4],
                         [(1, "Titlepage"), (1, "Preface"), (1, "Maths Book"), (2, "Part I: Foundations")])
        inner = next(e for e in book.toc if e["title"] == "Inner products")
        self.assertEqual((inner["level"], inner["anchor"]), (4, "chapter-1-1"))
        self.assertEqual(book.spine[inner["doc"]], "OEBPS/text/chapter-1.xhtml")

    def test_epub2_ncx(self):
        book = eb.Epub(make_epub(self.dir / "b.epub", nav=None, ncx=True))
        self.assertEqual([(e["level"], e["title"], e["anchor"]) for e in book.toc],
                         [(1, "Preface", None), (1, "1 Vectors", None), (2, "1.1 Inner", "chapter-1-1"),
                          (1, "2 Matrices", None)])

    def test_drm_is_refused_but_font_obfuscation_is_not(self):
        with self.assertRaisesRegex(eb.EbookError, "DRM"):
            eb.Epub(make_epub(self.dir / "a.epub", extra={"META-INF/rights.xml": "<rights/>"}))
        enc = ('<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
               'xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData><enc:EncryptionMethod Algorithm="{}"/>'
               '<enc:CipherData><enc:CipherReference URI="{}"/></enc:CipherData></enc:EncryptedData></encryption>')
        eb.Epub(make_epub(self.dir / "f.epub", extra={"META-INF/encryption.xml": enc.format(
            "http://www.idpf.org/2008/embedding", "OEBPS/fonts/a.otf")}))
        with self.assertRaisesRegex(eb.EbookError, "DRM"):
            eb.Epub(make_epub(self.dir / "e.epub", extra={"META-INF/encryption.xml": enc.format(
                "http://www.w3.org/2001/04/xmlenc#aes128-cbc", "OEBPS/text/chapter-1.xhtml")}))

    def test_not_an_epub(self):
        p = self.dir / "x.epub"
        p.write_text("not a zip")
        with self.assertRaisesRegex(eb.EbookError, "zip"):
            eb.Epub(p)

    def test_references_never_leave_the_archive(self):
        self.assertIsNone(eb._resolve("OEBPS/text", "../../../etc/passwd"))
        self.assertIsNone(eb._resolve("OEBPS", "https://example.org/x.png"))
        self.assertIsNone(eb._resolve("OEBPS", "#only-a-fragment"))
        self.assertEqual(eb._resolve("OEBPS/text", "../images/fig%201.png#x"), "OEBPS/images/fig 1.png")

    def test_member_size_limit(self):
        book = eb.Epub(make_epub(self.dir / "b.epub"))
        with self.assertRaisesRegex(eb.EbookError, "larger than"):
            book.read("OEBPS/text/chapter-1.xhtml", limit=10)


def mark(k):
    return f"<!-- pdf2md:page={k} -->"


class SplitTests(unittest.TestCase):
    TOC = [{"level": 1, "title": "Titlepage", "doc": 0, "anchor": None},
           {"level": 1, "title": "Preface", "doc": 1, "anchor": None},
           {"level": 1, "title": "Book", "doc": 2, "anchor": None},
           {"level": 2, "title": "I: Vectors", "doc": 3, "anchor": None},
           {"level": 3, "title": "Inner", "doc": 3, "anchor": "s1"},
           {"level": 2, "title": "II: Matrices", "doc": 4, "anchor": None},
           {"level": 1, "title": "Endnotes", "doc": 5, "anchor": None},
           {"level": 1, "title": "Colophon", "doc": 6, "anchor": None}]
    MD = "\n\n".join([mark(0), "# Book\n\nBy someone", mark(1), "## Preface\n\n" + "Text. " * 40,
                      mark(2), "## Book", mark(3), "## I\n\nVectors\n\n" + "Body. " * 40 + "\n\n### Inner\n\nmore",
                      mark(4), "## II: Matrices\n\n" + "Rows. " * 40, mark(5), "## Endnotes\n\n1. note",
                      mark(6), "## Colophon\n\nmade"])

    def test_wrapper_boilerplate_and_back_matter(self):
        notes = eb.split_ebook(self.MD, self.TOC, "Book")
        self.assertEqual([n["file"] for n in notes], ["00 Front matter", "01 Preface", "02 I Vectors", "03 II Matrices",
                                                      "90 Endnotes", "91 Colophon"])
        ch1 = notes[2]["body"]
        self.assertTrue(ch1.lstrip().startswith(mark(2)))               # the half-title page opens chapter one
        self.assertNotIn("## I\n", ch1)                                  # "I" + "Vectors" spell the title: dropped
        self.assertNotIn("\nVectors\n", ch1)
        self.assertIn("## Inner", ch1)                                   # sections raised to ##
        self.assertNotIn("## II: Matrices", notes[3]["body"])
        self.assertIn("By someone", notes[0]["body"])

    def test_numbered_book_keeps_unnumbered_extras_in_place(self):
        toc = [{"level": 1, "title": "Preface", "doc": 0, "anchor": None},
               {"level": 1, "title": "1 Vectors", "doc": 1, "anchor": None},
               {"level": 1, "title": "Interlude", "doc": 2, "anchor": None},
               {"level": 1, "title": "2 Matrices", "doc": 3, "anchor": None}]
        md = "\n\n".join(f"{mark(k)}\n\n## {t}\n\n" + "Words here. " * 20
                         for k, t in enumerate(["Preface", "1 Vectors", "Interlude", "2 Matrices"]))
        notes = eb.split_ebook(md, toc)
        self.assertEqual([n["file"] for n in notes], ["00 Preface", "01 Vectors", "01a Interlude", "02 Matrices"])
        self.assertEqual([n["chapter"] for n in notes], [None, 1, None, 2])

    def test_tiny_part_page_opens_the_next_chapter(self):
        toc = [{"level": 1, "title": "Part I", "doc": 0, "anchor": None},
               {"level": 1, "title": "Alpha", "doc": 1, "anchor": None},
               {"level": 1, "title": "Beta", "doc": 2, "anchor": None}]
        md = f"{mark(0)}\n\n# Part I\n\n{mark(1)}\n\n# Alpha\n\n" + "aa " * 100 + f"\n\n{mark(2)}\n\n# Beta\n\n" + "bb " * 100
        notes = eb.split_ebook(md, toc)
        self.assertEqual([n["file"] for n in notes], ["01 Alpha", "02 Beta"])
        self.assertIn("## Part I", notes[0]["body"])                     # demoted below the note's own H1

    def test_anchor_inside_a_document(self):
        toc = [{"level": 1, "title": "One", "doc": 0, "anchor": None},
               {"level": 1, "title": "Two", "doc": 0, "anchor": "two"}]
        md = f"{mark(0)}\n\n# One\n\n" + "xx " * 80 + "\n\n<!-- pdf2md:toc=1 -->\n\n# Two\n\n" + "yy " * 80
        notes = eb.split_ebook(md, toc)
        self.assertEqual([n["file"] for n in notes], ["01 One", "02 Two"])
        self.assertNotIn("yy", notes[0]["body"])

    def test_no_usable_contents(self):
        self.assertIsNone(eb.split_ebook(f"{mark(0)}\n\ntext", []))
        self.assertIsNone(eb.split_ebook(f"{mark(0)}\n\ntext", [{"level": 1, "title": "Only", "doc": 0, "anchor": None}]))


class MarkdownTests(unittest.TestCase):
    def test_finish_document(self):
        md = ('``` {.sourceCode .python}\nx = 1\n```\n\n``` js\ny\n```\n\n![alt](fig.png)\n\n<img src="fig.png" width="5" />\n\n'
              'A <a href="other.xhtml#x" epub:type="noteref">1</a> <span epub:type="z3998:roman">IV</span> [^1]\n\n'
              '1.  PDF2MDID3Z\n\n    Note text.\n\nPDF2MDTOC2Z\n\n## Heading')
        out = eb.finish_document(md, 7, {"fig.png"})
        self.assertIn("```python\nx = 1", out)
        self.assertIn("```js\n", out)
        self.assertEqual(out.count("![[fig.png]]"), 2)
        self.assertIn("A [1](other.xhtml#x) IV [^d7-1]", out)
        self.assertIn("1.  PDF2MDID3ZNote text.", out)
        self.assertIn("<!-- pdf2md:toc=2 -->", out)
        self.assertNotIn("PDF2MDTOC", out)

    def test_prepare_html_marks_targets_and_images(self):
        h = ('<head><title>t</title></head><section id="a"><p id="b">x <span id="c">y</span></p>'
             '<table id="t"><tr><td>1</td></tr></table><math id="m"><mi>x</mi></math>'
             '<img src="../images/p.png"/></section>')
        out = eb.prepare_html(h, "OEBPS/text", {"b": 1, "c": 2, "t": 3, "m": 4}, {"a": 0}, lambda p: "p.png" if p else None)
        self.assertNotIn("<title>", out)
        self.assertIn('<section id="a">PDF2MDTOC0Z', out)
        self.assertIn('<p id="b">PDF2MDID1Z', out)
        self.assertIn('<span id="c">PDF2MDID2Z', out)
        self.assertIn('<p>PDF2MDID3Z</p><table id="t">', out)          # never inside a table
        self.assertNotIn("PDF2MDID4Z", out)                               # never inside maths
        self.assertIn('src="p.png"', out)


@unittest.skipUnless(eb.find_pandoc(), "Pandoc is not installed")
class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.epub = make_epub(self.dir / "Maths Book.epub")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            convert.main([str(self.epub), "--no-backup", *args])
        text = buf.getvalue()
        result = json.loads(next(l for l in text.splitlines() if l.startswith("RESULT "))[7:])
        return text, result

    def read(self, folder, name):
        return (folder / f"{name}.md").read_text(encoding="utf-8")

    def test_split_book(self):
        out = self.dir / "out"
        text, r = self.run_cli("-o", str(out), "--split-chapters", "--flavor", "obsidian")
        folder = Path(r["folder"])
        self.assertEqual(sorted(p.stem for p in folder.glob("*.md")),
                         ["00 Front matter", "00 Index", "01 Preface", "02 I Vectors", "03 II Matrices",
                          "90 Endnotes", "91 Colophon"])
        self.assertIn("PROGRESS 7 7", text)
        ch1 = self.read(folder, "02 I Vectors")
        self.assertIn("source: \"Maths Book.epub\"", ch1)
        self.assertIn("tags: [ebook_import]", ch1)
        self.assertIn("# I: Vectors", ch1)
        self.assertIn("## Part I", ch1)                                    # the Part page opens chapter one
        self.assertIn(r"$x \in \mathbb{R}^n$", ch1)                        # the author's TeX annotation
        self.assertIn("$$\ny = 2\n$$", ch1)
        self.assertRegex(ch1, r"\[\^d\d+-1\]: Also called the length\.")  # in-document footnote, at the end
        self.assertRegex(ch1, r"\[\[90 Endnotes#\^ref-\d+\|2\]\]")         # endnote in another document
        self.assertIn("[[03 II Matrices#Basics|matrix basics]]", ch1)
        self.assertIn("[the web](https://example.org/)", ch1)
        self.assertIn("```python\nx = 1  # a $ sign stays\n```", ch1)
        self.assertIn("![[fig_1.png]]", ch1)
        self.assertTrue((folder / "assets" / "fig_1.png").is_file())
        self.assertIn("[[02 I Vectors|chapter one]]", self.read(folder, "03 II Matrices"))
        notes = self.read(folder, "90 Endnotes")
        self.assertRegex(notes, r"An endnote text\. \[\[02 I Vectors#\^ref-\d+\|↩\ufe0e?\]\]")
        self.assertRegex(ch1, r"\^ref-\d+$|\^ref-\d+\n")                    # the back-link's target exists
        for f in folder.glob("*.md"):
            body = f.read_text(encoding="utf-8")
            self.assertNotRegex(body, r"PDF2MD|pdf2md:page|pdf2md:toc", f.name)
        index = self.read(folder, "00 Index")
        self.assertIn('book_title: "Maths Book"', index)
        self.assertIn("- [[02 I Vectors|I: Vectors]]", index)
        self.assertEqual(r["format"], "epub")
        self.assertEqual(r["pdf"], str(self.epub))
        # never overwrite: a second run writes a new folder
        _, r2 = self.run_cli("-o", str(out), "--split-chapters", "--flavor", "obsidian")
        self.assertEqual(Path(r2["folder"]).name, "Maths Book (2)")

    def test_single_note_and_plain_flavour(self):
        _, r = self.run_cli("-o", str(self.dir / "single"), "--flavor", "obsidian")
        md = Path(r["output"]).read_text(encoding="utf-8")
        self.assertIsNone(r["folder"])
        self.assertRegex(md, r"\[\[#\^ref-\d+\|2\]\]")
        self.assertIn("![[fig_1.png]]", md)
        self.assertTrue((self.dir / "single" / "Maths Book_assets" / "fig_1.png").is_file())
        _, r = self.run_cli("-o", str(self.dir / "plain"), "--split-chapters", "--flavor", "plain")
        ch1 = (Path(r["folder"]) / "02 I Vectors.md").read_text(encoding="utf-8")
        self.assertNotIn("[[", ch1)
        self.assertIn("![fig_1](assets/fig_1.png)", ch1)
        self.assertIn("[2](90%20Endnotes.md)", ch1)

    def test_calibre_formats(self):
        mobi = self.dir / "Kindle Book.azw3"
        mobi.write_bytes(b"not really")
        with mock.patch.object(eb, "find_ebook_convert", return_value=None):
            with self.assertRaises(SystemExit) as cm, contextlib.redirect_stdout(io.StringIO()):
                convert.main([str(mobi), "--no-backup", "-o", str(self.dir / "k")])
        self.assertIn("Calibre", str(cm.exception.code))
        fake = self.dir / "ebook-convert"
        fake.write_text(f"#!{sys.executable}\nimport shutil, sys\nshutil.copy({str(self.epub)!r}, sys.argv[2])\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        with mock.patch.dict(os.environ, {"PDF2MD_EBOOK_CONVERT": str(fake)}):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                convert.main([str(mobi), "--no-backup", "-o", str(self.dir / "k"), "--split-chapters"])
        r = json.loads(next(l for l in buf.getvalue().splitlines() if l.startswith("RESULT "))[7:])
        self.assertEqual(Path(r["folder"]).name, "Kindle Book")
        self.assertEqual(r["format"], "azw3")
        self.assertIn("converter: calibre + pandoc", (Path(r["folder"]) / "00 Index.md").read_text())


class CliTests(unittest.TestCase):
    def test_unknown_suffix_and_missing_pandoc(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.txt"
            p.write_text("x")
            with self.assertRaises(SystemExit) as cm:
                convert.main([str(p)])
            self.assertIn("EPUB", str(cm.exception.code))
            e = make_epub(Path(d) / "b.epub")
            with mock.patch.object(eb, "find_pandoc", return_value=None), self.assertRaises(SystemExit) as cm:
                convert.main([str(e), "--no-backup"])
            self.assertIn("Pandoc", str(cm.exception.code))

    def test_check_lists_ebook_tools(self):
        ids = [c["id"] for c in eb.status_checks()]
        self.assertEqual(ids, ["pandoc", "ebook-convert"])
        self.assertTrue(all(not c["required"] for c in eb.status_checks()))


if __name__ == "__main__":
    unittest.main()
