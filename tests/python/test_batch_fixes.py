"""Fixes found by inspecting a 49-book batch (shapes taken from real books, text shortened)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pdf2md_local import notes as n  # noqa: E402


def page(no, text):
    return f"<!-- pdf2md:page={no} -->\n\n{text}\n"


def e(level, title, page_no):
    return {"level": level, "title": title, "page": page_no}


class TidyTests(unittest.TestCase):
    def test_citation_bracket_watermarks_and_code(self):
        md = ("POMDP [[[91 Bib#^p223|KLC98]]; [[91 Bib#^p224|Cob+19]]].\n"
              "[*OceanofPDF.com*](https://oceanofpdf.com)\n\nTaylor & Francis\nTaylor & Francis Group\n"
              "http://taylorandfrancis.com\n\n```python\nx = [[[1]]]\n```\nand `[[[a]]]`")
        out = n.tidy_body(md)
        self.assertIn(r"POMDP \[[[91 Bib#^p223|KLC98]]", out)
        self.assertNotIn("Oceanof", out)
        self.assertNotIn("Taylor", out)
        self.assertIn("x = [[[1]]]", out)                 # code untouched
        self.assertIn("`[[[a]]]`", out)
        self.assertEqual(n.tidy_body(out), out)            # idempotent

    def test_inline_page_marker(self):
        self.assertEqual(n.strip_page_markers("weak convergence, <!-- pdf2md:page=93 -->\nnext"),
                         "weak convergence,\nnext")

    def test_single_note_keeps_one_h1(self):
        md = "# Paper Title\n\n## Abstract\n\n# 1 Introduction\n\n```\n# code\n```\n\n# REFERENCES\n"
        out = n.single_title_only(md)
        self.assertTrue(out.startswith("# Paper Title\n"))
        self.assertIn("## REFERENCES", out)
        self.assertIn("## 1 Introduction", out)
        self.assertIn("### Abstract", out)
        self.assertIn("# code", out)


class BackMatterTests(unittest.TestCase):
    def note(self, title, kind, body):
        return {"title": title, "kind": kind, "chapter": None, "body": body}

    def test_long_bibliography_and_index_leave_the_last_chapter(self):
        bib = "\n".join(f"[{k}] Author. Title of a paper about something. Venue, 2020." for k in range(400))
        notes = [self.note("Earlier", "chapter", "x"),
                 self.note("Acknowledgements", "chapter", "Thanks to all.\n\n## Bibliography\n\n" + bib)]
        out = n._split_back_matter(notes)
        self.assertEqual([(x["kind"], x["title"]) for x in out],
                         [("chapter", "Earlier"), ("chapter", "Acknowledgements"), ("back", "Bibliography")])

    def test_short_chapter_bibliography_stays_but_index_goes(self):
        # Applied Causal Inference ch17: its own short bibliography, then the book's index
        body = ("Chapter text. " * 400 + "\n\n## Bibliography\n\n[1] One.\n[2] Two.\n\n## Index\n\nabc, 12\n")
        out = n._split_back_matter([self.note("Regression Discontinuity", "chapter", body)])
        self.assertEqual([x["title"] for x in out], ["Regression Discontinuity", "Index"])
        self.assertIn("## Bibliography", out[0]["body"])

    def test_back_note_holding_more_back_matter(self):
        # Probabilistic ML: the Index note also holds the bibliography; Computer Age: Subject Index in References
        out = n._split_back_matter([self.note("Last", "chapter", "x"),
                                    self.note("Index", "back", "#### Index\n\na, 1\n\n## Bibliography\n\n[1] B.")])
        self.assertEqual([x["title"] for x in out], ["Last", "Index", "Bibliography"])
        out = n._split_back_matter([self.note("Last", "chapter", "x\n\n# Epilogue\n\nE."),
                                    self.note("References", "back", "R.\n\n# SUBJECT INDEX\n\nz, 2")])
        self.assertEqual([x["title"] for x in out], ["Last", "Epilogue", "References", "Subject Index"])


class HeadingSplitTests(unittest.TestCase):
    def test_gap_in_numbers_and_unnumbered_chapter_with_sections(self):
        # Optimization for Data Analysis: "# 7" lost its number, chapters 8.. are numbered
        md = ("# 1 Introduction\n\na\n\n# 2 Foundations\n\nb\n\n# 3 Descent\n\nc\n\n"
              "# First Order Methods for Constrained Optimization\n\n## 4.1 Optimality\n\nd\n\n"
              "# 5 Nonsmooth\n\n## 5.1 Sub\n\ne\n")
        self.assertEqual([(k, t) for _, k, t in n.find_chapters(md.split("\n"))],
                         [(1, "Introduction"), (2, "Foundations"), (3, "Descent"),
                          (4, "First Order Methods for Constrained Optimization"), (5, "Nonsmooth")])

    def test_chapter_without_sections_between_two_found(self):
        # MacKay ch7 / Computer Age ch14: no numbered sections, starts at the top of a page
        md = (page(1, "# Stream Codes\n\n## 6.1 Arithmetic\n\nx\n\n## Notes\n\ny")
              + page(2, "## Codes for Integers\n\nz") + page(3, "# Correlated Variables\n\n## 8.1 More\n\nw"))
        found = [(k, t) for _, k, t in n.find_chapters(md.split("\n"))]
        self.assertEqual(found, [(6, "Stream Codes"), (7, "Codes for Integers"), (8, "Correlated Variables")])

    def test_bare_number_heading_and_plain_title(self):
        # Computer Age: "# 13" then the title; MacKay ch28: the title as a plain line before 28.1
        md = ("# Twelve\n\n## 12.1 a\n\nx\n\n# 13\n\n# Objective Bayes Inference\n\n## 13.1 Priors\n\ny\n\n"
              "(See MacKay for further reading.)\n\nModel Comparison and Occam's Razor\n\n![[fig.png]]\n\n"
              "## 14.1 Occam's razor\n\nz\n")
        found = [(k, t) for _, k, t in n.find_chapters(md.split("\n"))]
        self.assertEqual(found, [(12, "Twelve"), (13, "Objective Bayes Inference"),
                                 (14, "Model Comparison and Occam's Razor")])

    def test_part_opener_bookmark_folds_into_the_next_chapter(self):
        # Introduction to ML Systems: "Foundation Principles" (no sections) points at the previous chapter's last page
        sec = lambda p: [e(2, "Section", p)]
        ol = [e(1, "Preface", 1), e(1, "Introduction", 10), *sec(11), e(1, "Foundation Principles", 30),
              e(1, "System Paradigms", 34), *sec(35), e(1, "ML Lifecycle", 60), *sec(61)]
        cuts = n.outline_cuts(ol)
        self.assertEqual([c["title"] for c in cuts], ["Introduction", "System Paradigms", "ML Lifecycle"])
        md = (page(10, "# Introduction\n\nIntro.") + page(30, "End of the introduction.\n\n# Foundation Principles\n\n"
              "Part opener.") + page(34, "# System Paradigms\n\nBody.") + page(60, "# ML Lifecycle\n\nL."))
        notes = n.split_book_outline(md, "B", ol)
        self.assertIn("End of the introduction.", notes[0]["body"])
        self.assertIn("Part opener.", notes[1]["body"])
        self.assertNotIn("End of the introduction.", notes[1]["body"])


if __name__ == "__main__":
    unittest.main()
