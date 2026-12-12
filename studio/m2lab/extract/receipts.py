"""Read the fields of a receipt (merchant, date, total, currency, tax, payment, category) from its text lines.

Deterministic and multilingual enough for travel: English, Portuguese, Spanish, French, German, Italian,
Dutch and the Nordic languages. It never invents a value: a field that is not printed is left out, and
the agent (when connected) or the reviewer fills it in. Each value remembers the line it came from, so
the review studio can show it on the photo.
"""

from __future__ import annotations

import re
from datetime import date

# ── amounts and currencies ──────────────────────────────────────────────────
_AMOUNT = re.compile(r"(?<![\d.,])(-?\d{1,3}(?:[ .,’']\d{3})*(?:[.,]\d{2})|-?\d+[.,]\d{2})(?![\d])")
SYMBOLS = {"€": "EUR", "£": "GBP", "R$": "BRL", "US$": "USD", "$": "USD", "¥": "JPY", "₹": "INR", "₩": "KRW",
           "zł": "PLN", "CHF": "CHF", "Fr.": "CHF", "Kč": "CZK", "₺": "TRY"}
CODES = {"EUR", "GBP", "USD", "BRL", "JPY", "CHF", "NOK", "SEK", "DKK", "CAD", "AUD", "NZD", "PLN", "CZK", "HUF",
         "INR", "CNY", "HKD", "SGD", "ZAR", "MXN", "TRY", "AED", "ISK", "KRW", "THB"}
_CODE_RE = re.compile(r"\b(" + "|".join(sorted(CODES)) + r")\b")


def parse_amount(text: str) -> float | None:
    """'1.234,56' → 1234.56, '1,234.56' → 1234.56, '23,50' → 23.5, '23.50 EUR' → 23.5."""
    if text is None:
        return None
    m = _AMOUNT.search(str(text).replace(" ", " "))
    if not m:
        s = re.sub(r"[^\d.,-]", "", str(text))
        if re.fullmatch(r"-?\d+", s or "x"):
            return float(s)
        return None
    s = m.group(1).replace(" ", "").replace("’", "").replace("'", "")
    dec = s[-3]
    whole, frac = s[:-3], s[-2:]
    whole = re.sub(r"[.,]", "", whole)
    try:
        return round(float(f"{whole}.{frac}"), 2) if dec in ".," else float(s)
    except ValueError:
        return None


def amounts(line: str) -> list[float]:
    out = []
    for m in _AMOUNT.finditer(line.replace(" ", " ")):
        # skip percentages ("VAT 23%") and times ("12:30")
        tail = line[m.end():m.end() + 2]
        if tail.strip().startswith("%"):
            continue
        v = parse_amount(m.group(1))
        if v is not None:
            out.append(v)
    return out


def currency_of(text: str) -> str | None:
    counts: dict[str, int] = {}
    for code in _CODE_RE.findall(text.upper()):
        counts[code] = counts.get(code, 0) + 2
    for sym, code in sorted(SYMBOLS.items(), key=lambda kv: -len(kv[0])):
        n = text.count(sym)
        if n:
            counts[code] = counts.get(code, 0) + n
            text = text.replace(sym, " ")
    if not counts:
        return None
    return max(counts.items(), key=lambda kv: kv[1])[0]


# ── dates ───────────────────────────────────────────────────────────────────
MONTHS = {m: i for i, names in enumerate([
    ("jan", "janv", "januar", "janeiro", "enero", "gennaio", "januari", "janvier"),
    ("feb", "fev", "fév", "févr", "februar", "fevereiro", "febrero", "febbraio", "februari", "février"),
    ("mar", "mär", "märz", "mars", "março", "marzo", "maart", "marco"),
    ("apr", "abr", "avr", "april", "abril", "aprile", "avril"),
    ("may", "mai", "maio", "mayo", "maggio", "mei"),
    ("jun", "juin", "juni", "junho", "junio", "giugno"),
    ("jul", "juil", "juli", "julho", "julio", "luglio", "juillet"),
    ("aug", "ago", "août", "aout", "august", "agosto", "augustus"),
    ("sep", "sept", "set", "september", "setembro", "septiembre", "settembre", "septembre"),
    ("oct", "out", "okt", "oktober", "outubro", "octubre", "ottobre", "octobre", "october"),
    ("nov", "november", "novembro", "noviembre", "novembre"),
    ("dec", "dez", "dic", "déc", "december", "dezember", "dezembro", "diciembre", "dicembre", "décembre"),
], start=1) for m in names}
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
_D_NUM = re.compile(r"(?<!\d)(\d{1,4})[./-](\d{1,2})[./-](\d{4}|\d{2})")  # OCR may glue the time on
_D_TXT1 = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[ .-]*({_MON})[a-zç]*\.?[ ,.-]*(\d{{2,4}})\b", re.I)
_D_TXT2 = re.compile(rf"\b({_MON})[a-zç]*\.?[ .-]*(\d{{1,2}})(?:st|nd|rd|th)?,?[ .-]*(\d{{4}})\b", re.I)


def _year(y: int) -> int:
    return y + 2000 if y < 100 else y


def _mk(y: int, m: int, d: int) -> date | None:
    try:
        dt = date(_year(y), m, d)
    except ValueError:
        return None
    return dt if 1990 <= dt.year <= 2100 else None


def parse_date(text: str, us_first: bool = False) -> date | None:
    """First plausible date in a line. Day-first unless ``us_first`` (US receipts) or unambiguous."""
    m = _D_TXT1.search(text)
    if m and m.group(2).lower() in MONTHS:
        return _mk(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
    m = _D_TXT2.search(text)
    if m and m.group(1).lower() in MONTHS:
        return _mk(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
    m = _D_NUM.search(text)
    if not m:
        return None
    a, b, c = (int(x) for x in m.groups())
    if len(m.group(1)) == 4:                      # 2026-12-12
        return _mk(a, b, c)
    if a > 12:                                    # 31/12/26
        return _mk(c, b, a)
    if b > 12:                                    # 12/31/26
        return _mk(c, a, b)
    return _mk(c, a, b) if us_first else _mk(c, b, a)


# ── field keywords ──────────────────────────────────────────────────────────
_TOTAL_STRONG = re.compile(r"(?i)\b(grand\s*total|amount\s*due|balance\s*due|total\s*(a|à)?\s*pagar|to\s*pay|"
                           r"total\s*ttc|net\s*à\s*payer|zu\s*zahlen|gesamtbetrag|totale\s*complessivo|"
                           r"importe\s*total|totaal|å\s*betale|att\s*betala|i\s*alt|summa|summe)\b")
_TOTAL = re.compile(r"(?i)\b(total|totale|totaal|summe|gesamt|montant|importe|valor|sum|amount|pagar)\b")
_NOT_TOTAL = re.compile(r"(?i)(sub\s*-?\s*total|subtotal|total\s*(vat|tax|iva|tva|mwst|mva)|\b(vat|tax|iva|tva|mwst|mva|moms)\b|"
                        r"total\s*(items|qty|quantity|artigos|art[ií]culos)|tip|gorjeta|pourboire|trinkgeld|"
                        r"change|troco|cambio|rendu|rückgeld|cash\s*tendered|tendered|discount|desconto|saving)")
_VAT = re.compile(r"(?i)(\b(vat|iva|tva|mwst|ust|mva|moms|gst|hst|btw)|\biva\d|\bvat\d)")
_TAX = re.compile(r"(?i)\b(vat|tax|iva|tva|mwst|ust|mva|moms|gst|hst|btw)\b|\biva\d")
_NOT_VAT = re.compile(r"(?i)\b(city|tourist|tourism|occupancy|municipal|taxa\s*tur|no|nr|number|reg|id|nif)\b")
_PAY = [("Apple Pay", r"apple\s*pay"), ("Google Pay", r"google\s*pay"), ("American Express", r"\bamex\b|american\s*express"),
        ("Visa", r"\bvisa\b"), ("Mastercard", r"master\s*card|\bmc\b|maestro"), ("Cash", r"\bcash\b|dinheiro|efectivo|esp[eè]ces|\bbar\b"),
        ("Card", r"\bcard\b|cart[aã]o|tarjeta|carte|karte|contactless|debit|credit|multibanco")]
CATEGORIES = {
    "Lodging": r"hotel|hostel|\binn\b|airbnb|booking\.com|room\s*(charge|rate)|accommodation|alojamento|nights?\b|pousada|motel",
    "Transport": r"taxi|uber|bolt|lyft|cab\b|train|rail|metro|subway|bus\b|tram|airline|airways|flight|boarding|parking|"
                 r"fuel|petrol|gasoline|diesel|toll|car\s*rental|hertz|avis|europcar|ferry|cp\s*-|comboios|tfl|oyster",
    "Meals": r"restaurant|restaurante|ristorante|caf[eé]|coffee|bistro|brasserie|\bbar\b|\bpub\b|pastelaria|pizza|burger|sushi|bakery|"
             r"padaria|pastelaria|breakfast|lunch|dinner|food|menu|table\s*\d|cover|couvert|espresso|cappuccino|wine|beer",
    "Conference": r"conference|registration|congress|summit|workshop|ticket\s*fee",
    "Supplies": r"office\s*supp|stationery|papelaria|pharmacy|farm[aá]cia|supermarket|supermercado|mini\s*market",
    "Communication": r"sim\s*card|roaming|\bwi-?fi\b|internet|telecom|vodafone|\besim\b",
}
_RECEIPT_WORDS = re.compile(r"(?i)\b(receipt|recibo|re[cç]u|quittung|ricevuta|kvittering|kvitto|bon|invoice|fatura|factura|"
                            r"facture|rechnung|nif|vat|iva|tva|mwst|subtotal|total|cash|change|card|thank\s*you|obrigad|gracias|"
                            r"merci|danke|grazie|table|server|cashier|operador|caixa|summe|r[uü]ckgeld|troco|change)\b")
_ADDRESS_OR_JUNK = re.compile(r"(?i)(^\W*$|receipt|recibo|invoice|fatura|factura|\btel\b|phone|tlf|www\.|https?:|@|\bnif\b|"
                              r"\bvat\s*(no|nr|number|reg)|\bcnpj\b|\bstreet\b|\brua\b|\bavenida\b|\bav\.|\bstr\.|\bst\b\.?|"
                              r"\d{4,}-\d{3}|\d{3,}\s*\w+\s*\d{3,}|^\d+[\d\s/.,:-]*$)")


def parse_receipt(lines: list[tuple[str, str]], ocr: list[dict] | None = None) -> dict:
    """``{"score": 0..1, "fields": {name: {"value", "line", "index", "confidence"}}}`` from text lines.

    ``lines`` are ``(text, loc)`` pairs in reading order. ``ocr`` (optional) is the matching list of OCR lines
    with boxes, used only to attach a box to each value.
    """
    texts = [t for t, _ in lines][:400]
    full = "\n".join(texts)
    fields: dict[str, dict] = {}

    def put(name: str, value, i: int, confidence: float):
        if value in (None, "") or name in fields:
            return
        fields[name] = {"value": value, "line": texts[i].strip()[:160], "index": i, "loc": lines[i][1],
                        "confidence": round(confidence, 2)}

    currency = currency_of(full)

    # total: strong keywords first, then plain "total", the biggest wins among equals; never sub-totals or tax
    best = None
    for i, t in enumerate(texts):
        strong = bool(_TOTAL_STRONG.search(t))
        if not (strong or _TOTAL.search(t)) or (_NOT_TOTAL.search(t) and not strong):
            continue
        vals = amounts(t)
        j = i
        if not vals and i + 1 < len(texts):  # amount printed on the next line
            vals, j = amounts(texts[i + 1]), i + 1
        if not vals:
            continue
        cand = (2 if strong else 1, vals[-1], j)
        if best is None or cand[:2] > best[:2]:
            best = cand
    if best:
        put("total", f"{best[1]:.2f}", best[2], 0.9 if best[0] == 2 else 0.8)
    else:
        allv = [(v, i) for i, t in enumerate(texts) for v in amounts(t) if not _TAX.search(t)]
        if allv:
            v, i = max(allv)
            put("total", f"{v:.2f}", i, 0.4)

    if currency:
        idx = next((i for i, t in enumerate(texts) if currency in t.upper() or
                    any(s in t for s, c in SYMBOLS.items() if c == currency)), 0)
        put("currency", currency, idx, 0.85)
    elif re.search(r"(?i)\bkr\.?\b", full):
        idx = next(i for i, t in enumerate(texts) if re.search(r"(?i)\bkr\.?\b", t))
        put("currency", "DKK/NOK/SEK", idx, 0.3)

    us_first = currency == "USD"
    for i, t in enumerate(texts):
        d = parse_date(t, us_first)
        if d:
            put("date", d.isoformat(), i, 0.85)
            break

    total_v = parse_amount(fields.get("total", {}).get("value"))
    for pat, conf in ((_VAT, 0.75), (_TAX, 0.55)):  # VAT/IVA/MwSt first, then a plain "tax" (US sales tax)
        for i, t in enumerate(texts):
            if pat.search(t) and not _NOT_VAT.search(t):
                vals = amounts(t)
                if vals and (total_v is None or vals[-1] < total_v):
                    put("tax", f"{vals[-1]:.2f}", i, conf)
                    break

    for i, t in enumerate(texts[:8]):
        s = t.strip()
        letters = sum(ch.isalpha() for ch in s)
        if len(s) >= 3 and letters >= 0.6 * len(s.replace(" ", "")) and not _ADDRESS_OR_JUNK.search(s) \
                and not _TOTAL.search(s) and not parse_date(s):
            put("merchant", re.sub(r"\s{2,}", " ", s)[:80], i, 0.6)
            break

    for name, pat in _PAY:
        for i, t in enumerate(texts):
            if re.search(r"(?i)" + pat, t):
                put("payment", name, i, 0.7)
                break
        if "payment" in fields:
            break

    # the merchant's own name says most ("CIDADE TAXI" driving to a hotel is transport), then the top, then all
    mi = fields.get("merchant", {}).get("index")
    for scope, conf in (([mi] if mi is not None else [], 0.75), (range(min(len(texts), 6)), 0.6), (range(len(texts)), 0.45)):
        hit = next(((cat, i) for i in scope for cat, pat in CATEGORIES.items() if re.search(r"(?i)" + pat, texts[i])), None)
        if hit:
            put("category", hit[0], hit[1], conf)
            break

    if ocr:
        for f in fields.values():
            if f["index"] < len(ocr):
                f["box"] = ocr[f["index"]]["box"] | {"page": ocr[f["index"]].get("page", 1)}

    words = len({w.lower() for w in _RECEIPT_WORDS.findall(full)})  # distinct words: a spec saying "total" ten times is not a receipt
    score = 0.0
    if "total" in fields:
        score += {0.9: 0.4, 0.8: 0.3}.get(fields["total"]["confidence"], 0.1)
    score += 0.15 if "date" in fields else 0
    score += 0.15 if "currency" in fields else 0
    score += min(words, 6) * 0.05
    if len(texts) > 150:  # long documents are rarely receipts
        score *= 0.5
    return {"score": round(min(score, 1.0), 2), "fields": fields}


FIELD_ORDER = ["merchant", "date", "total", "currency", "tax", "category", "payment", "trip"]
