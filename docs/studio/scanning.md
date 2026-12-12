# Scan receipts, book pages and notes with your phone

Open M2Lab Studio on your phone (turn on phone access, then open the pairing link from **Settings, Phone**
on your phone, same Wi-Fi), tap **Scan**,
and take photos. The Studio does what a document scanner app does, on your own computer:

1. **Finds the page** in the photo and flattens it, so a receipt shot at an angle on a café table
   becomes a straight, white page. Small tilts are straightened and shadows are evened out.
2. **Shows it back to you** before anything is filed. Rotate a page, keep the photo as taken if the
   crop went wrong, or remove it.
3. **Reads the text** on your computer with OCR (no cloud service needed), so it works offline and
   nothing leaves the machine unless your AI model is a cloud model.
4. **Files it**: each receipt becomes its own file, book pages and notes become one PDF.

The photo's metadata (EXIF, including the GPS location) is dropped when the page is saved.

## Receipts and travel expense reports

Pick **Receipts**, type the trip ("Lisbon, December"), and snap each receipt. The *Travel expenses*
recipe reads the merchant, date, total, currency, VAT/IVA/MwSt, category (lodging, meals, transport, …)
and how it was paid, in English, Portuguese, Spanish, French, German, Italian, Dutch and the Nordic
languages. If an AI model is connected, the agent checks the values against the photo and fixes them.

You always check a receipt before it counts: the review screen shows the photo with a box on the line
each value was read from. Quick checks flag a missing total or date, an ambiguous currency (`kr`), tax
that is not smaller than the total, and a receipt you already added (same merchant, date and total).

Approved receipts go to **Expenses**, one page per trip, with totals per currency and category.
Download the report as **Excel**, **CSV** or a short **report**. If the trip has several currencies,
type the rates your employer uses and the report adds a total in your home currency. No exchange-rate
service is called.

A folder of receipts dropped on the computer works too: the folder name becomes the trip.

## Book pages and notes

Pick **Book pages** or **Notes**, give it a title, and snap the pages in order. They become one PDF.
The *Scanned pages* recipe reads the text, writes a short summary with the key ideas per page, and
adds everything to the knowledge base, so later you can ask "what did chapter 2 say about feedback
loops?" in **Ask** and get the page as a citation. Printed text reads well; handwriting is patchy,
and the agent says which pages it could not read.

## Install

The scanner needs the optional `scan` extra (all Apache-2.0, MIT or BSD licensed; the OCR models are
bundled, so nothing is downloaded at run time):

```bash
pip install -e "./studio[scan]"
```

The Docker image includes it. Without it, photos are still filed, but pages are not flattened and the
text is read by your AI model's vision instead (when one is connected).

Try it without a receipt at hand: **Scan, Try a sample receipt**, or **Expenses, Try sample receipts**
(three fictional receipts from a Lisbon trip).
