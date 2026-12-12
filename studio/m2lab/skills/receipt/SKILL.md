---
name: receipt
description: Playbook for receipts, bills and tickets photographed with a phone (meals, hotels, taxis, trains, flights) - read the fields an expense report needs and check them.
---
# Receipt

People use these fields to claim money back, so a wrong total is worse than a missing one.

1. Compare the fields read so far (merchant, date, total, currency, tax, category, payment, trip) with the
   photo and the text lines. Fix any that are wrong with `set_field`, citing the evidence of the line you read
   it from (the `RC…` or `T…` IDs, or the image's `I…` ID if you read it only from the photo).
2. **total**: the amount actually paid: "TOTAL", "AMOUNT DUE", "TOTAL A PAGAR", "TOTAL TTC", "SUMME",
   "TOTALE". Not the subtotal, not the tax, not "cash tendered" or "change". Write it as `123.45`.
3. **date**: the date the receipt was issued, as `YYYY-MM-DD`. Most of the world writes day first (03/12/2026
   is 3 December); US receipts write month first. For hotels, use the check-out or bill date.
4. **currency**: ISO code (EUR, GBP, USD, NOK, …). `kr` is ambiguous: use the address or language to decide
   between DKK, NOK, SEK and ISK, and lower the confidence.
5. **tax**: VAT/IVA/TVA/MwSt included in the total, as an amount (not the rate). City or tourist tax is part
   of the total, not VAT.
6. **category**: one of Lodging, Meals, Transport, Conference, Supplies, Communication, Other.
7. Do not change **trip**: the person chose it when scanning.
8. Findings (category `receipt`): unreadable total or date, a total that does not match the sum of the lines,
   a handwritten change to the amount, a receipt that looks like a duplicate, a receipt from a card statement
   instead of the merchant. Never guess a value you cannot read; say it is illegible.
9. The summary is one line: "Receipt from <merchant>, <total> <currency> on <date>, <category>."
