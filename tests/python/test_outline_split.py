"""Splitting a book at the PDF's own chapter bookmarks (no models needed)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pdf2md_local import notes as n  # noqa: E402


def page(no, text):
    return f"<!-- pdf2md:page={no} -->\n\n{text}\n"


def e(level, title, page_no):
    return {"level": level, "title": title, "page": page_no}


# Shaped like Mathematics for Machine Learning: Parts above chapters, unnumbered "Exercises" at chapter level,
# OCR chapter headings at level 2, and Part II chapters whose OCR heading lost its number.
MML_OUTLINE = [
    e(1, "Foreword", 1),
    e(1, "Part I Mathematical Foundations", 3),
    e(2, "1 Introduction and Motivation", 4),
    e(3, "1.1 Finding Words for Intuitions", 4),
    e(2, "2 Linear Algebra", 6),
    e(3, "2.1 Systems of Linear Equations", 6),
    e(2, "Exercises", 8),
    e(1, "Part II Central Machine Learning Problems", 9),
    e(2, "3 When Models Meet Data", 10),
    e(2, "References", 12),
    e(2, "Index", 13),
]
MML = "".join([
    page(1, "## Foreword\n\nWhy another book."),
    page(2, "Table of contents 1 Introduction 4"),
    page(3, "# Part I Mathematical Foundations"),
    page(4, "## 1 Introduction and Motivation\n\nIntro text.\n\n### 1.1 Finding Words for Intuitions\n\nWords."),
    page(5, "More intro."),
    page(6, "## 2 Linear Algebra\n\nVectors.\n\n### 2.1 Systems of Linear Equations\n\n$Ax=b$"),
    page(7, "```python\n# 9 not a chapter\n```"),
    page(8, "## Exercises\n\n2.1 Solve it."),
    page(9, "# Part II Central Machine Learning Problems"),
    page(10, "# When Models Meet Data\n\nData text."),
    page(11, "### 3.1 Data, Models, and Learning\n\nMore."),
    page(12, "## References\n\nAbadi 2016."),
    page(13, "## Index\n\naffine, 61"),
])


class OutlineSplitTests(unittest.TestCase):
    def test_mml_shape_splits_at_bookmarks(self):
        notes = n.split_book_outline(MML, "mml", MML_OUTLINE)
        self.assertEqual([x["file"] for x in notes], [
            "00 Front matter", "01 Introduction and Motivation", "02 Linear Algebra", "03 When Models Meet Data",
            "90 References", "91 Index"])
        self.assertEqual([x["chapter"] for x in notes], [None, 1, 2, 3, None, None])
        front, ch1, ch2, ch3, refs, index = (x["body"] for x in notes)
        self.assertIn("Why another book.", front)
        self.assertIn("# Part I Mathematical Foundations", ch1)          # the Part page opens chapter 1
        self.assertNotIn("## 1 Introduction and Motivation", ch1)        # becomes the note's own H1
        self.assertIn("## 1.1 Finding Words for Intuitions", ch1)       # sections raised to ##
        self.assertIn("## Exercises", ch2)                              # unnumbered: stays with its chapter
        self.assertIn("# 9 not a chapter", ch2)                         # code untouched
        self.assertIn("Part II", ch3)
        self.assertNotIn("# When Models Meet Data", ch3)                # unnumbered OCR heading still matched
        self.assertIn("Abadi 2016.", refs)
        self.assertIn("affine, 61", index)

    def test_lossless_apart_from_chapter_headings(self):
        notes = n.split_book_outline(MML, "mml", MML_OUTLINE)
        text = "\n".join(x["body"] for x in notes)
        for word in ("Why another book.", "Table of contents", "More intro.", "$Ax=b$", "2.1 Solve it.",
                     "Data text.", "More."):
            self.assertIn(word, text)
        self.assertEqual(text.count("<!-- pdf2md:page="), 13)

    def test_paged_split_prefers_bookmarks_and_assigns_pages(self):
        notes = n.split_book_paged(MML, "mml", False, MML_OUTLINE)
        self.assertEqual([x["pages"] for x in notes], [[1, 2], [3, 4, 5], [6, 7, 8], [9, 10, 11], [12], [13]])
        self.assertNotIn("pdf2md:page", notes[1]["body"])

    def test_page_selection_skips_missing_chapters(self):
        part = "".join(MML.split("<!-- pdf2md:page=6 -->", 1)[1:])
        part = "<!-- pdf2md:page=6 -->" + part                          # converted from page 6 on
        notes = n.split_book_outline(part, "mml", MML_OUTLINE)
        self.assertEqual([x["file"] for x in notes],
                         ["02 Linear Algebra", "03 When Models Meet Data", "90 References", "91 Index"])

    def test_chapter_title_styles(self):
        for title, num, rest in [("Chapter 1: Machine Learning Algorithms", 1, "Machine Learning Algorithms"),
                                 ("Chapter 12. Neural Networks", 12, "Neural Networks"),
                                 ("Chapter 3 - K Nearest Neighbours", 3, "K Nearest Neighbours"),
                                 ("1. Introduction", 1, "Introduction"),
                                 ("10 Training pipelines", 10, "Training pipelines"),
                                 ("2_Tokens_of_thought_(natural_language_words)", 2,
                                  "Tokens of thought (natural language words)")]:
            m = n.OUTLINE_CHAPTER.match(n._outline_title(title))
            self.assertEqual((int(m.group(1)), m.group(2)), (num, rest), title)
        for title in ("2.1 Systems of Linear Equations", "1.0 Introduction", "Part 1 Preparations", "Preface"):
            self.assertIsNone(n.OUTLINE_CHAPTER.match(n._outline_title(title)), title)

    def test_chapter_n_heading_pair_is_matched(self):
        outline = [e(1, "Chapter 1: Basics", 1), e(1, "Chapter 2: More", 2)]
        md = page(1, "# 1 Basics\n\nA.") + page(2, "# 2 More\n\nB.")
        notes = n.split_book_outline(md, "B", outline)
        self.assertEqual([x["file"] for x in notes], ["01 Basics", "02 More"])
        self.assertNotIn("# 1 Basics", notes[0]["body"])

    def test_mid_page_plain_title_starts_the_chapter(self):
        # The Elements of Statistical Learning: chapter 1 ends on the page where chapter 2's title appears as text
        outline = [e(1, "1. Introduction", 1), e(1, "2. Overview of Supervised Learning", 2)]
        md = page(1, "# 1 Introduction\n\nA.") + page(2, "End of chapter one.\n\nOverview of Supervised Learning\n\n"
                                                       "## 2.1 Introduction\n\nB.")
        notes = n.split_book_outline(md, "B", outline)
        self.assertIn("End of chapter one.", notes[0]["body"])
        self.assertTrue(notes[1]["body"].startswith("## 2.1 Introduction"))
        # bookmark one page early: the title is at the top of the next page
        md = page(1, "# 1 Introduction\n\nA.") + page(2, "End of chapter one.") + page(3, "Overview of Supervised Learning"
                                                                                       "\n\n## 2.1 Introduction\n\nB.")
        notes = n.split_book_outline(md, "B", outline)
        self.assertIn("End of chapter one.", notes[0]["body"])
        self.assertEqual(notes[1]["body"].split("\n")[0], "## 2.1 Introduction")
        # a running header repeating the title further down the next page is not the chapter start
        md = page(1, "# 1 Introduction\n\nA.") + page(2, "Chapter two text.") + page(3, "More text.\n\n"
                                                                                     "Overview of Supervised Learning\n\nC.")
        notes = n.split_book_outline(md, "B", outline)
        self.assertIn("Chapter two text.", notes[1]["body"])
        # a sentence that merely contains the title does not count
        md = page(1, "# 1 Introduction\n\nA.") + page(2, "An overview of supervised learning follows.\n\nB.")
        self.assertIn("An overview", n.split_book_outline(md, "B", outline)[1]["body"])

    def test_unnumbered_bookmarks_fall_back(self):
        outline = [e(1, "Preface", 1), e(1, "Introduction", 2), e(1, "Supervised learning", 3)]
        md = page(1, "Preface") + page(2, "# 1 Introduction\n\na") + page(3, "# 2 Supervised learning\n\nb")
        self.assertIsNone(n.split_book_outline(md, "B", outline))
        notes = n.split_book_paged(md, "B", False, outline)               # heading-based split still works
        self.assertEqual([x["file"] for x in notes], ["00 Front matter", "01 Introduction", "02 Supervised learning"])

    def test_sections_numbered_out_of_order_are_not_chapters(self):
        outline = [e(1, "3 C", 1), e(1, "1 A", 2), e(1, "2 B", 3)]
        self.assertIsNone(n.split_book_outline(page(1, "x") + page(2, "y") + page(3, "z"), "B", outline))

    def test_one_converted_chapter_is_not_split(self):
        md = page(6, "## 2 Linear Algebra\n\nVectors.") + page(7, "more")
        self.assertIsNone(n.split_book_outline(md, "mml", MML_OUTLINE))


if __name__ == "__main__":
    unittest.main()
