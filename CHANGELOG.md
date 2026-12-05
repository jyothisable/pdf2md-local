# Changelog

## 0.9.1

Fixes from inspecting a 49-book batch.

- **Back matter without its own bookmark** (a bibliography, an index, an epilogue, lists of figures) is cut out of the last chapter or another back-matter note into its own `90+` note. In the last chapter a bibliography counts only when it is long, so a chapter's own short reference list stays.
- **Books without usable bookmarks:** numbered chapter headings may skip a number (OCR lost it); chapters found by their sections or printed labels are merged with the numbered ones; a chapter without numbered sections between two found ones is found at its title; a bare `# 13` heading takes the title that follows; a title OCR left as plain text is used; front-matter headings (Acknowledgments, Preface) are never chapter titles.
- **Part opener bookmarks** with no sections between chapters fold into the next chapter and cut at the Part title (their bookmark may point a page early).
- **Links:** a citation inside brackets is no longer written as `[[[...]]` (the bracket is escaped); PDF links with an empty label or overlapping another link are skipped, so links are no longer nested.
- Page markers in the middle of a line are removed; `OceanofPDF.com` watermarks and Taylor & Francis blank-page filler lines are dropped; a paper written as one note keeps a single H1.

## 0.9.0

- **Markdown notes:** `pdf2md note.md` runs every finishing step without the conversion: chapter notes at the shallowest repeated heading level, contents note and navigation, front/back matter, callouts, cross-reference links, footnotes moved to the chapter that cites them, maths check. Links to headings (also `[[#Chapter#Section]]` paths and `[text](#anchor)`) and block ids are retargeted to the note that now holds them; maths and embeds are left exactly as written; the source note is never modified and its frontmatter is kept in the index. Plugin: **Split into chapter notes** on a Markdown note.
- E-books and Markdown: Citing, Contributing, License and Changelog sections after the last chapter are back matter.

## 0.8.1

Tested on samples of 35 PDFs and 6 e-books.

**PDF chapter splitting**
- Bookmarks whose chapters are not numbered now split too (Understanding Deep Learning, High-Dimensional Probability, Patterns, Predictions, and Actions ...). Parts and untitled groupings ("Core Material") are opened up and their page opens the first chapter; a chapter-level "Exercises" or "Notes" bookmark stays with its chapter; preface, contents and cover bookmarks go to front matter; references, index, hints and appendices after the last chapter become back matter.
- Mixed levels: a numbered chapter beside Parts (Probabilistic ML's "1 Introduction") and a Part with a single chapter (Ensemble Methods) keep chapter 1.
- Chapters whose sections have subsections are no longer mistaken for Parts (The Hundred-Page ML Book, Learning Theory from First Principles, Elements of Differentiable Programming).
- Not split: short papers (sections a page or two apart), broken bookmark nesting, file-name or repeated bookmark titles; the heading split is used instead.
- Without bookmarks: when OCR loses a chapter's big numeral, the heading before the first "N.1" section is chapter N.
- Unnumbered chapters take the number printed next to the title ("1" on its own line), and notes are numbered by their place in the whole book (also for page selections). A Part title left in a chapter note no longer makes a second H1.

**E-books**
- Escaped brackets (`\[0, 1\]`, `[1]`) are text, no longer `$$` maths blocks.
- `<figure>`, `<div>` and `<h6>` caption wrappers are removed so embedded figures render in Obsidian; tables stay HTML.
- Headings wrapped in italics are unwrapped, so links to them work.
- Section titles styled as plain or quoted paragraphs (MOBI/AZW3 through Calibre) become headings when the table of contents lists them.
- A numbered chapter is never treated as a Part; Parts with a page of introduction still open their first chapter (Kohavi's Trustworthy Online Controlled Experiments now has its 23 chapters).
- Contents, reviews, title and imprint pages go to front matter; after the last numbered chapter everything (epilogue, lettered appendices) is back matter; front matter has a single H1.

## 0.8.0

- **E-books:** `pdf2md book.epub` converts EPUB with Pandoc (no model, no GPU); MOBI, AZW3, AZW and FB2 go through Calibre's `ebook-convert` first. Chapter notes follow the book's table of contents (half-title and Part wrappers expanded, boilerplate grouped as front matter, notes/index/appendices as back matter, numbered chapters keep their numbers); MathML becomes LaTeX (the author's TeX annotation first); links between the book's files, endnotes and back-links become links between notes; in-document footnotes become Markdown footnotes; figures go to `assets/`. DRM-protected books are refused. Same output layout, flavours, callouts, cross-references, backup and never-overwrite rules as PDFs.
- `pdf2md check` lists Pandoc and Calibre (optional). New optional extra `pdf2md-local[ebook]` bundles Pandoc.
- Plugin: **Convert to Markdown** on EPUB, MOBI, AZW3 and FB2 files, folders and multi-selections; e-books skip the model check, time estimate and chapter picker, and only need Pandoc (and Calibre for Kindle formats).

## 0.7.2

**Fixes**
- **Chapter splitting uses the PDF's bookmarks.** Books whose bookmarks number their chapters (`1 Title`, `1. Title`, `Chapter 1: Title`, `Chapter 1 - Title`, `1_Title`) are cut at those chapters, so a book now splits even when its chapter headings came out as `##` (Parts above chapters, as in *Mathematics for Machine Learning*), lost their numbers, or chapter 1 was not converted. A Part's title page opens its first chapter; unnumbered bookmarks at chapter level (Exercises) stay with their chapter; References, Index and appendices after the last chapter become back-matter notes. The cut moves to the chapter title on the bookmarked page (or at the top of the next page, for bookmarks that point one page early), and sections are raised so each note's shallowest heading is `##`.
- Without numbered bookmarks (or with none), the heading-based split now also accepts `## N Title` chapters when there is no `# N Title` sequence, and a sequence may start after chapter 1 (page selections).

## 0.7.1

- Plugin: **Convert to Markdown** on a PDF with bookmarks now opens the chapter picker first, with everything selected, **Convert whole PDF**, **Convert selected** and **Pages…**. The setting **Choose chapters before converting** (on by default) turns this step off.

## 0.7.0

- **Choose chapters:** `pdf2md outline [--json]` lists the PDF's bookmarks with page ranges; `--pages` (and `pdf2md info --pages`) accepts lists such as `10-40,60-80,95`. Plugin: **Convert chapters…** shows the bookmark tree with checkboxes, page ranges and estimated times.
- **Equation numbers kept:** display equations keep their printed number as `\tag{1.2}`.
- **Cross-reference links** (`--cross-links`, default on for Obsidian output): numbered equations, figures, tables and theorem-like statements get block anchors, and references such as "Figure 1.2", "(1.2)", "Eq. (3.4)", "Theorem 2.1", "Section 1.2" and "Chapter 3" link to them, across chapter notes.
- **The PDF's own links** (`--pdf-links`) are used first where the PDF has them, with text-pattern matching for the rest; the PDF's web links are kept as Markdown links.
- **Theorem callouts** (`--callouts`, default on for Obsidian output): Theorem, Lemma, Proposition, Corollary, Definition, Example, Remark, Exercise and Proof become callouts.
- Plugin: settings for callouts and cross-reference links; the finished-job report shows how many callouts and links were made.

## 0.6.0

**Fixes**
- Cancelling (plugin, Ctrl-C or SIGTERM) now stops the page worker and any model server the run started; the plugin follows up with SIGKILL after 10 s (`taskkill /T` on Windows) and cancels on quit.
- Pages that could not be read are no longer cached as done: they are marked, listed in `pages_failed` (also in `00 Index.md`), the checkpoint is kept, and running the same command again re-reads only those pages.
- Safe unpacking of the llama.cpp archive also rejects symlinks and hard links that point outside the install folder.
- Pinned downloads: the model comes from a fixed Hugging Face revision checked by size and SHA-256; llama.cpp is the tested release `b12606` (`PDF2MD_LLAMA_TAG` overrides) and an asset without a published digest is refused unless `--allow-unverified`. Interrupted downloads resume only if the file is unchanged, and truncated downloads are refused.
- The worker uses only its own environment's packages and reads/writes UTF-8; a failing worker's last output lines are shown.
- The backup runs before anything (including figures) is written; frontmatter titles are escaped for any characters; `--no-cache` temp folders are removed on failure; two runs of the same PDF can no longer share a checkpoint (lock file); the server log moved to `~/.local/share/pdf2md-local/logs/`.
- Plugin: a second conversion can no longer start while the first is being prepared; results open in symlinked vaults (or a notice says where they were written); folder-creation errors are shown; the output folder cannot be inside `.obsidian`; the progress window no longer rebuilds every second; sentence-case labels.

**New**
- `pdf2md --version`, `version` in `check --json`, and a plugin warning when the tool and plugin versions differ.
- One `RESULT <json>` line per converted PDF.
- Plugin: a needs-review report (unread pages, formulas kept as pictures, math warnings, with links to the note and PDF page), clickable results for batches, and **Retry failed pages**.
- Docs: hardware and CPU-only speed, disk use, where files live, update, uninstall, Flatpak/Snap note.

**Internal:** `convert.py` split into `latex`, `guards`, `outline`, `notes` and `runner` modules.

## 0.5.0

- **One-command setup:** `pdf2md setup` also downloads a prebuilt, checksum-verified llama.cpp (`llama-server`) for your system when none is found (`--llama auto|cuda|vulkan|cpu|skip`, `--llama-only`).
- **`pdf2md selftest`:** converts a bundled CC0 two-page sample and checks the result. `examples/` has its source and the expected output.
- **Estimates before converting:** `pdf2md info [--json]` reports pages and estimated time, learning your machine's speed from past runs. The plugin shows it (and asks to confirm above a threshold, default 5 minutes) before every conversion.
- **Plugin setup window:** **Check** lists what is ready or missing, with copyable commands.

## 0.4.4

- The hidden `<!-- pdf2md:page=N -->` comments are no longer written to notes. `--page-markers` (plugin: **Keep hidden page markers**) restores them.
- `scripts/strip_page_markers.py` removes them from notes converted earlier (dry run by default; `--apply` backs up first).

## 0.4.3

- Policy self-check with `eslint-plugin-obsidianmd`: type-safe parsing of the setup report, window timers, no inline styles, and no top-level settings heading.
- The output folder is created through the Obsidian API, normalised, and must stay inside the vault (`..` and absolute paths are rejected).
- `minAppVersion` is 1.5.7 (the oldest version with every API the plugin uses).
- README lists the files the tool touches outside the vault.

## 0.4.2

- Progress window: the Details section stays open (and keeps its scroll position) while the view refreshes.

## 0.4.1

- Fix: the page count was read with a library that only the worker environment has, so conversions without `--pages` (the plugin default) reported no progress or ETA and the whole PDF ran as one unbounded slice. It now uses `pypdf`.

## 0.4.0

- Renamed to **pdf2md-local**; general command-line tool first, Obsidian plugin second.
- New `pdf2md setup`, `pdf2md check [--json]` and `pdf2md serve`; installation is now an explicit terminal step.
- **The plugin no longer installs anything**: it calls the installed `pdf2md` and reports what is missing.
- New `--flavor plain|obsidian|auto` output.
- PaddleOCR-VL-1.6 with source-backed safeguards and PDF-bookmark heading repair.
- **Removed** the Docling + Ollama engine and its settings (`--engine`, `--api`, `--model`, `--clean`, …).
- Plugin id is now `pdf2md-local`; old settings are not imported automatically.

## 0.3.0 and earlier

Docling + Ollama and PaddleOCR-VL engines, progress window, batch conversion and page ranges.
