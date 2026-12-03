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
        outline = [e(1, "Chapter 1: Basics", 1), e(1, "Chapter 2: More", 11)]
        md = page(1, "# 1 Basics\n\nA.") + page(11, "# 2 More\n\nB.")
        notes = n.split_book_outline(md, "B", outline)
        self.assertEqual([x["file"] for x in notes], ["01 Basics", "02 More"])
        self.assertNotIn("# 1 Basics", notes[0]["body"])

    def test_mid_page_plain_title_starts_the_chapter(self):
        # The Elements of Statistical Learning: chapter 1 ends on the page where chapter 2's title appears as text
        outline = [e(1, "1. Introduction", 1), e(1, "2. Overview of Supervised Learning", 11)]
        md = page(1, "# 1 Introduction\n\nA.") + page(11, "End of chapter one.\n\nOverview of Supervised Learning\n\n"
                                                       "## 2.1 Introduction\n\nB.")
        notes = n.split_book_outline(md, "B", outline)
        self.assertIn("End of chapter one.", notes[0]["body"])
        self.assertTrue(notes[1]["body"].startswith("## 2.1 Introduction"))
        # bookmark one page early: the title is at the top of the next page
        md = page(1, "# 1 Introduction\n\nA.") + page(11, "End of chapter one.") + page(12, "Overview of Supervised Learning"
                                                                                       "\n\n## 2.1 Introduction\n\nB.")
        notes = n.split_book_outline(md, "B", outline)
        self.assertIn("End of chapter one.", notes[0]["body"])
        self.assertEqual(notes[1]["body"].split("\n")[0], "## 2.1 Introduction")
        # a running header repeating the title further down the next page is not the chapter start
        md = page(1, "# 1 Introduction\n\nA.") + page(11, "Chapter two text.") + page(12, "More text.\n\n"
                                                                                     "Overview of Supervised Learning\n\nC.")
        notes = n.split_book_outline(md, "B", outline)
        self.assertIn("Chapter two text.", notes[1]["body"])
        # a sentence that merely contains the title does not count
        md = page(1, "# 1 Introduction\n\nA.") + page(11, "An overview of supervised learning follows.\n\nB.")
        self.assertIn("An overview", n.split_book_outline(md, "B", outline)[1]["body"])

    def test_unnumbered_bookmarks_fall_back(self):
        outline = [e(1, "Preface", 1), e(1, "Introduction", 2), e(1, "Supervised learning", 12),
                   e(1, "Shallow networks", 22)]
        md = (page(1, "Preface") + page(2, "# 1 Introduction\n\na") + page(12, "# 2 Supervised learning\n\nb")
              + page(22, "# 3 Shallow networks\n\nc"))
        notes = n.split_book_outline(md, "B", outline)                    # unnumbered bookmarks split too
        self.assertEqual([x["chapter"] for x in notes], [None, 1, 2, 3])   # numbers from the OCR headings
        self.assertEqual([x["file"] for x in notes][1:], ["01 Introduction", "02 Supervised learning", "03 Shallow networks"])
        notes = n.split_book_paged(md, "B", False, [])                     # no bookmarks: heading-based split
        self.assertEqual([x["file"] for x in notes], ["00 Front matter", "01 Introduction", "02 Supervised learning",
                                                      "03 Shallow networks"])

    def test_sections_numbered_out_of_order_are_not_chapters(self):
        outline = [e(1, "3 C", 1), e(1, "1 A", 2), e(1, "2 B", 3)]
        self.assertIsNone(n.split_book_outline(page(1, "x") + page(2, "y") + page(3, "z"), "B", outline))

    def test_one_converted_chapter_is_not_split(self):
        md = page(6, "## 2 Linear Algebra\n\nVectors.") + page(7, "more")
        self.assertIsNone(n.split_book_outline(md, "mml", MML_OUTLINE))


def titles(cuts, kind="chapter"):
    return [(c["chapter"], c["title"], c["start"]) for c in cuts if c["kind"] == kind]


class OutlineCutsTests(unittest.TestCase):
    """Chapter detection on bookmark shapes taken from real books (titles shortened)."""

    def test_unnumbered_chapters_with_exercises_siblings(self):
        # High-Dimensional Probability: unnumbered chapters, an "Exercises" bookmark after each, preface pieces
        ol = [e(1, "Preface", 6), e(1, "Who is this book for?", 6), e(1, "Acknowledgements", 7),
              e(1, "Appetizer", 9), e(2, "Notes", 13), e(1, "Exercises", 13),
              e(1, "A Quick Refresher", 16), e(2, "Norms", 16), e(1, "Exercises", 28),
              e(1, "Concentration of Sums", 33), e(2, "Hoeffding", 36), e(1, "Exercises", 58),
              e(1, "Hints for the exercises", 308), e(1, "References", 322), e(1, "Index", 337)]
        cuts = n.outline_cuts(ol)
        self.assertEqual(titles(cuts), [(None, "Appetizer", 9), (None, "A Quick Refresher", 16),
                                        (None, "Concentration of Sums", 33)])
        self.assertEqual([c["title"] for c in cuts if c["kind"] == "back"],
                         ["Hints for the exercises", "References", "Index"])

    def test_untitled_groupings_and_roman_parts_are_expanded_once(self):
        # Applied Causal Inference: "Core Material" / "Advanced Topics" group chapters; Bach: "I Preliminaries"
        sec = lambda p: [e(3, "Section", p), e(4, "Sub", p)]
        ol = [e(1, "Contents", 3), e(1, "Preface", 12), e(1, "Core Material", 21),
              e(2, "Linear Regression", 22), *sec(23), e(2, "Randomized Experiments", 51), *sec(52),
              e(2, "Lasso", 79), *sec(80), e(1, "Advanced Topics", 326), e(2, "Instruments", 327), *sec(328),
              e(2, "Diff in Diff", 461), *sec(462)]
        self.assertEqual([t for _, t, _ in titles(n.outline_cuts(ol))],
                         ["Linear Regression", "Randomized Experiments", "Lasso", "Instruments", "Diff in Diff"])
        self.assertEqual(titles(n.outline_cuts(ol))[0][2], 21)          # the grouping's page opens chapter one
        ol = [e(1, "Preface", 11), e(1, "I Preliminaries", 15), e(2, "Mathematical preliminaries", 17),
              e(3, "Linear algebra", 17), e(4, "Minimax", 18), e(3, "Concentration", 21), e(4, "Hoeffding", 22),
              e(2, "Supervised learning", 35), e(3, "Decision theory", 36), e(4, "Loss", 36),
              e(1, "II Generalization", 81), e(2, "Empirical risk", 83), e(3, "Risk", 84), e(4, "Bound", 85)]
        self.assertEqual([t for _, t, _ in titles(n.outline_cuts(ol))],
                         ["Mathematical preliminaries", "Supervised learning", "Empirical risk"])

    def test_chapters_whose_sections_have_subsections_stay_chapters(self):
        # The Hundred-Page ML Book: top-level chapters with short sections that have subsections
        ol = [e(1, "Foreword", 16), e(1, "Preface", 18), e(2, "Who This Book is For", 18),
              e(1, "Introduction", 20), e(2, "What is ML", 20), e(1, "Fundamental Algorithms", 40),
              e(2, "Linear Regression", 40), e(3, "Problem", 40), e(2, "Logistic Regression", 44), e(3, "Problem", 44),
              e(2, "Decision Trees", 46), e(3, "Problem", 46), e(1, "Basic Practice", 62), e(2, "Features", 62),
              e(1, "Index", 150)]
        self.assertEqual([t for _, t, _ in titles(n.outline_cuts(ol))],
                         ["Introduction", "Fundamental Algorithms", "Basic Practice"])

    def test_mixed_levels_keep_chapter_one(self):
        # Probabilistic ML: "1 Introduction" at the top, chapters 2.. inside Parts; Ensemble Methods: one chapter
        # in Part 1
        ol = [e(1, "Preface", 27), e(1, "1 Introduction", 31), e(2, "1.1 What is ML?", 31),
              e(1, "I Foundations", 61), e(2, "2 Probability", 61), e(3, "2.1 Intro", 61),
              e(2, "3 Statistics", 107), e(1, "II Models", 351), e(2, "4 Linear models", 353),
              e(1, "A Notation", 800), e(1, "Index", 820)]
        cuts = n.outline_cuts(ol)
        self.assertEqual([c for c, _, _ in titles(cuts)], [1, 2, 3, 4])
        self.assertEqual([c["title"] for c in cuts if c["kind"] == "back"], ["A Notation", "Index"])
        ol = [e(1, "preface", 13), e(1, "Part 1 The basics", 23), e(2, "1 Hype or hallelujah?", 25),
              e(1, "Part 2 Essentials", 45), e(2, "2 Bagging", 47), e(2, "3 Stacking", 73), e(1, "index", 341)]
        self.assertEqual(titles(n.outline_cuts(ol)), [(1, "Hype or hallelujah?", 23), (2, "Bagging", 45),
                                                      (3, "Stacking", 73)])

    def test_front_pages_are_not_chapters(self):
        # Numerical Linear Algebra: covers, notation, title page ... before Part I
        ol = [e(1, "Front Cover", 1), e(1, "Back Cover", 2), e(1, "Notation", 3), e(1, "Title Page", 6),
              e(1, "Preface", 12), e(1, "I. Fundamentals", 16), e(2, "1. Matrix-Vector Multiplication", 18),
              e(2, "2. Orthogonal Vectors", 26), e(1, "Bibliography", 360)]
        cuts = n.outline_cuts(ol)
        self.assertEqual(titles(cuts), [(1, "Matrix-Vector Multiplication", 16), (2, "Orthogonal Vectors", 26)])

    def test_not_a_book(self):
        # a 14-page paper's sections, hash-named file bookmarks, a broken nesting, repeated titles
        paper = [e(1, "Abstract", 1), e(1, "Introduction", 1), e(2, "a", 1), e(1, "Framework", 2), e(2, "b", 3),
                 e(1, "Variance", 5), e(2, "c", 5), e(1, "Comparing", 6), e(2, "d", 7), e(1, "Conclusion", 11)]
        self.assertIsNone(n.outline_cuts(paper))
        junk = [e(1, "d1b549e34f97cc8832adda5104ece78ea37574ff55ea267cb807d2887fc95be5.pdf", 1),
                e(1, "06af94da22e9e4ade454001eabafc982cb1c720857f907f5595f0904a5d0a96a.pdf", 72),
                e(1, "3a024e6168632ce2a148b11b3637403c3a5fe1608e9fd17a9426f4ded74b8d77.pdf", 200)]
        self.assertIsNone(n.outline_cuts(junk))
        broken = [e(1, "Introduction", 9), e(2, "Regular Expressions", 10), e(3, "Words", 19), e(3, "N-grams", 37),
                  e(3, "Question Answering", 402), e(2, "Advanced Dialog", 446), e(3, "Acts", 447),
                  e(2, "Speech", 461), e(3, "Appendix", 461)]
        self.assertIsNone(n.outline_cuts(broken))
        same = [e(1, "Pattern Recognition", 1), e(2, "x", 2), e(1, "Pattern Recognition", 300), e(2, "y", 301),
                e(1, "Pattern Recognition", 704), e(2, "z", 705)]
        self.assertIsNone(n.outline_cuts(same))

    def test_part_title_demoted_and_number_line_used(self):
        # Applied Causal Inference: the chapter number on its own line, the Part title as an extra H1
        ol = [e(1, "Core Material", 1), e(2, "Linear Regression", 2), e(3, "s", 3), e(2, "Experiments", 12),
              e(3, "s", 13), e(2, "Lasso", 22), e(3, "s", 23)]
        md = (page(1, "# CORE MATERIAL") + page(2, "# Linear Regression\n\n1\n\nText one.\n\n## 1.1 Sec")
              + page(12, "# Experiments\n\n2\n\nText two.") + page(22, "# Lasso\n\n3\n\nText three."))
        notes = n.split_book_outline(md, "B", ol)
        self.assertEqual([x["file"] for x in notes], ["01 Linear Regression", "02 Experiments", "03 Lasso"])
        self.assertEqual([x["chapter"] for x in notes], [1, 2, 3])
        self.assertIn("## CORE MATERIAL", notes[0]["body"])
        self.assertNotIn("\n1\n", "\n" + notes[0]["body"] + "\n")
        self.assertIn("### 1.1 Sec", notes[0]["body"])

    def test_lecture_label_and_repeated_title(self):
        # Twenty Lectures / Numerical Linear Algebra: "Lecture 2" above the title, the title repeated as a heading
        ol = [e(1, "1 Introduction", 1), e(1, "2 Mechanism Design", 11), e(1, "3 Myerson", 21)]
        md = (page(1, "## Lecture 1\n\n# Introduction\n\nA.") + page(10, "End of one.") + page(11, "## Lecture 2\n\n"
              "# Mechanism Design\n\n### Lecture 2. Mechanism Design\n\nB.") + page(21, "# Myerson\n\nC."))
        notes = n.split_book_outline(md, "B", ol)
        self.assertNotIn("Lecture 2", notes[0]["body"])
        self.assertIn("End of one.", notes[0]["body"])
        self.assertNotIn("Lecture 2", notes[1]["body"])
        self.assertIn("B.", notes[1]["body"])

    def test_chapter_numbers_from_numbered_sections(self):
        # High-Dimensional Probability: unnumbered bookmarks, chapters 0, 1, 2 by their sections
        ol = [e(1, "Appetizer", 1), e(2, "Notes", 5), e(1, "A Quick Refresher", 11), e(2, "Norms", 11),
              e(1, "Concentration", 21), e(2, "Hoeffding", 22)]
        md = (page(1, "# Appetizer\n\nA.") + page(11, "# A Quick Refresher\n\n1\n\n## 1.1 Norms\n\nB.")
              + page(21, "# Concentration\n\n## 2.1 Hoeffding\n\nC."))
        notes = n.split_book_outline(md, "B", ol)
        self.assertEqual([x["chapter"] for x in notes], [0, 1, 2])
        self.assertEqual([x["file"] for x in notes], ["00 Appetizer", "01 A Quick Refresher", "02 Concentration"])
        self.assertFalse(notes[1]["body"].startswith("1"))

    def test_untitled_grouping_must_start_before_its_first_child(self):
        # Pretrained Transformers: a chapter whose first section starts on its own page is a chapter
        sec = lambda p: [e(3, "Sub", p)]
        ol = [e(1, "Introduction", 19), e(2, "a", 20), *sec(20), e(1, "Multi-Stage Architectures", 81),
              e(2, "Overview of BERT", 81), *sec(82), e(2, "Relevance Classification", 89), *sec(90),
              e(2, "Passage to Document", 112), *sec(113), e(1, "Dense Representations", 213), e(2, "b", 214), *sec(214)]
        self.assertEqual([t for _, t, _ in titles(n.outline_cuts(ol))],
                         ["Introduction", "Multi-Stage Architectures", "Dense Representations"])


if __name__ == "__main__":
    unittest.main()
