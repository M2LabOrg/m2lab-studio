# How Studio reads PDFs

A PDF's text layer is a set of glyphs with positions, not a document. Reading it line by line across the
page interleaves two-column articles, breaks equations into loose sub- and superscripts, keeps ligatures
and hyphens at line ends, and cuts text into chunks in the middle of words. Studio rebuilds the page from
the glyphs instead (`studio/m2lab/extract/pdf_layout.py`).

## What it does

| Problem | What Studio does |
|---|---|
| Two columns read across the page | Finds the column gutter on each page and reads the left column, then the right. Full-width parts (title, wide figures) stay in place. |
| Headings, captions, boxes, tables | Each block gets a role: title, heading, paragraph, caption, equation or table. Framed boxes ("Box 1") are detected from their border. Tables are read from their ruling lines, or as rows and columns after a "Table N" caption. |
| Garbled equations | Display equations are rebuilt as linear, LaTeX-like text from glyph sizes and baselines, fraction bars and operator limits: `ln N_{t+1} = ln N_t + r − \frac{σ_d^2}{2} + ∑_{i=1}^2 β_i X_{i,t} + ε_t`. Inline maths keeps its subscripts (`X_{i,t}`). |
| Ligatures, hyphens, accents | `ﬁ ﬂ ﬀ ﬃ` become plain letters, words split at a line, column or page end are joined, accents set as separate glyphs (`na¨ıve`) are combined. |
| Running headers, footers, page numbers | Dropped when they repeat near the page edge. |
| Fonts with no character map | Pages whose text layer can't be decoded are read with local OCR (when the `scan` extra is installed); otherwise the vision model reads the page image. |
| Internal IDs such as `F1:T27` | Every evidence entry carries `page`, `box` (fractions of the page, top-left origin) and a readable `label` such as "Page 3 · Box 1", "Page 5 · Figure 5 caption" or "Page 2 · Methods". People see the label; the agent still cites the ID. |

Engineering drawings keep the old line reading for their title blocks and dimensions (one printed row
stays one line); only the text people and the agent read comes from the layout reader.

## Measured on test PDFs (12 Dec 2026)

| PDF | Measure | Before | After |
|---|---|---|---|
| Two-column article with a boxed population model (`studio/tests/data/two-column-article.pdf`, built with pdflatex) | Sentences recovered intact | 2 of 19 | 18 of 19 (the 19th has an equation in the middle) |
| | Display equations exactly right | 0 of 2 | 2 of 2 |
| | Text chunks cut in the middle of a word | 2 | 0 |
| | Words left split by a hyphen | 6 | 0 |
| | Table read as rows and columns | no | yes (`Covariate \| Estimate \| SE \| p`) |
| Two-column ACM paper, 14 pages (pdf.js test file `tracemonkey.pdf`, Apache-2.0) | Sentences recovered intact (10 checked) | 0 of 10 | 10 of 10 |
| | Text chunks cut in the middle of a word | 75 | 12 (all inside figures) |
| | Ligature glyphs left in the text | 159 | 0 |
| | Words left split by a hyphen | 121 | 8 (inside figures) |
| | Section headings found | none | 35, with page numbers |
| Working paper whose fonts have no character map (pdf.js `TAMReview.pdf`) | Pages with readable text | 1 of 23 | 23 of 23 (22 by OCR, about 3 s a page) |

Reading speed is about 0.3 s a page on one CPU core.

## Limits

- Text inside vector figures (axis labels, legends) is read as text and can be messy. It is labelled with
  the figure's page.
- Equations are rebuilt from the text layer. Matrices, multi-line alignments and unusual maths fonts can
  still come out imperfect; the agent is told to compare with the page image when it has one.
- Tables without any ruling lines and without a "Table N" caption are read as paragraphs.

## Why not Docling by default

Docling (MIT) gives excellent layout and formula recognition, and its models are permissively licensed, but it
needs PyTorch and about 0.5 to 1 GB of models downloaded from Hugging Face, which roughly doubles the
Docker image and needs the network on first use. The reader above uses only `pdfplumber` and
`pdfminer.six` (both MIT), runs offline and handles the common cases. Docling could become an optional
extra for people who want formula OCR from page images, tested on Kaggle or Colab first.
