---
name: scanned-pages
description: Playbook for pages scanned with a phone - book pages, articles, printed or handwritten notes, whiteboards, letters - read, summarise and make them easy to find again.
---
# Scanned pages

The text was read from photos by OCR on the person's computer. It is usually good for print and patchy for
handwriting.

1. Read the text evidence page by page (`read_section` text). If a page has little or no text, look at its image.
2. Say what it is: which book or article (title, author, chapter, page numbers if printed), or what the notes
   are about. Record these as key facts with `add_items` (section `key_facts`), citing the page's evidence.
3. Record the main ideas, definitions, figures and any quotes worth keeping as key facts, one per item, each
   with its page.
4. Handwriting or poor photos: when OCR text looks garbled, say so in a finding (category `data_quality`)
   naming the page, and transcribe from the image only what you can read with confidence.
5. Link entities to the knowledge graph (book, author, topic) so the person can find them later from Ask.
6. The summary is two or three sentences: what was scanned and what it says.
