"""Find personal data in tables and text, so it can be hidden from a cloud model or left out of a package.

Text on its own does not say that "Maria Silva" is a person, but a table often does: its column is called "First name", or
it sits beside an email address. So the inbox writes the cells of such a column with a label ("Person's name: Maria Silva"),
and the hiding patterns look for the label. The person who uses Studio still sees the value on their own computer.

Rules only: nothing is sent anywhere. They catch common formats, not everything: a name in the middle of a sentence is
not recognised.
"""

from __future__ import annotations

import re

from .sheets import text

_AREAS = ("AB|AL|BA|BB|BD|BH|BL|BN|BR|BS|BT|B|CA|CB|CF|CH|CM|CO|CR|CT|CV|CW|DA|DD|DE|DG|DH|DL|DN|DT|DY|EC|EH|EN|EX|E|FK|FY|GL|GU|G|HA|HD|HG|HP|HR|HS|HU|HX|IG|IP|IV|"
          "KA|KT|KW|KY|LA|LD|LE|LL|LN|LS|LU|L|ME|MK|ML|M|NE|NG|NN|NP|NR|NW|N|OL|OX|PA|PE|PH|PL|PO|PR|RG|RH|RM|SA|SE|SG|SK|SL|SM|SN|SO|SP|SR|SS|ST|SW|SY|S|"
          "TA|TD|TF|TN|TQ|TR|TS|TW|UB|WA|WC|WD|WF|WN|WR|WS|WV|W|YO|ZE")
_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_DATE = rf"(?:\d{{1,2}}[/.\-]\d{{1,2}}[/.\-]\d{{2,4}}|\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTHS},?\s+\d{{4}})"

# The same patterns are in the Guardrail MCP server (PII_PATTERNS), which must run without this package. A test keeps them equal.
PATTERNS: dict[str, tuple[str, str]] = {
    "person_name": (r"(?i)\b((?:person(?:'s|al)? name|(?:first|last|full|middle|maiden|given|family) names?|fore ?names?|surname|next of kin|"
                    r"(?:patient|respondent|participant)(?:'s)? name)[\"']?\s*[:=]\s*[\"']?)[^\s|,;\"\n][^|,;\"\n]{0,80}", r"\g<1>[REDACTED-NAME]"),
    "person_address": (r"(?i)\b((?:person's address|(?:home|postal) address)[\"']?\s*[:=]\s*[\"']?)[^\s|\"\n][^|\"\n]{0,200}", r"\g<1>[REDACTED-ADDRESS]"),
    "phone_uk": (r"(?<![\d.+/\-])(?:\+44\s?\(0\)\s?\d(?:[\s\-]?\d){8,9}|07\d{3}[\s\-]?\d{3}[\s\-]?\d{3}|\(?0(?:1\d{2,4}|2\d{1,2}|3\d{2}|8\d{2})\)?[\s\-]\d{3,4}[\s\-]?\d{3,4})(?![\d/\-]|\.\d)",
                 "[REDACTED-PHONE]"),
    "postcode_uk": (rf"\b(?:{_AREAS})\d[A-Z\d]? \d[ABD-HJLNP-UW-Z]{{2}}\b|(?i:\bpostcode[\"']?\s*[:=]\s*[\"']?)[A-Za-z]{{1,2}}\d[A-Za-z\d]? ?\d[A-Za-z]{{2}}\b", "[REDACTED-POSTCODE]"),
    "national_insurance": (r"\b(?!BG|GB|KN|NK|NT|TN|ZZ)[A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z] ?\d{2} ?\d{2} ?\d{2} ?[A-D]\b", "[REDACTED-NATIONAL-ID]"),
    "nhs_number": (r"(?i)\b(nhs (?:number|no\.?)[\"']?\s*[:=]?\s*[\"']?)\d{3}[\s\-]?\d{3}[\s\-]?\d{4}\b", r"\g<1>[REDACTED-MEDICAL-ID]"),
    "date_of_birth": (rf"(?i)\b((?:d\.?o\.?b\.?|date[\s_\-]of[\s_\-]birth|birth[\s_\-]?date|born(?: on)?)[\"']?[\s:=]+[\"']?){_DATE}", r"\g<1>[REDACTED-DOB]"),
}

# ── personal columns in a table ─────────────────────────────────────────────
_SURE = [
    ("name", r"(?:first|last|full|middle|maiden|given|family|preferred|known) (?:names?|as)|fore ?names?|surname|next of kin|"
             r"(?:patient|respondent|participant|volunteer|member|donor|beneficiary|resident|tenant|parent|guardian|carer|child|pupil|student|"
             r"employee|staff|applicant|guest|emergency contact|person)s?(?:'?s)? names?"),
    ("email", r"(?:.* )?e ?mails?(?: address(?:es)?)?"),
    ("phone", r"(?:.* )?(?:phone|telephone|mobile)(?: (?:number|no\.?))?|tel(?: no\.?)?"),
    ("address", r"(?:home|postal) address|address(?: line)? ?1"),
    ("postcode", r"(?:home )?post ?code"),
    ("birth date", r"d\.?o\.?b\.?|date of birth|birth ?da(?:te|y)"),
    ("identity number", r"nhs (?:number|no\.?)|ni ?no\.?|(?:ni|national insurance|passport)(?: (?:number|no\.?))"),
]
_LIKELY = [("name", r"names?|(?:client|customer|contact|visitor)(?:'?s)?(?: names?)?|person"), ("address", r"address(?:es)?|street|address(?: line)? ?[2-4]")]
LABELS = {"name": "Person's name", "address": "Person's address", "birth date": "Date of birth", "postcode": "Postcode"}
# Special kinds of data under UK GDPR article 9. A column about one of these needs care even with every name taken out.
_SENSITIVE = re.compile(r"\b(?:health|medical|diagnos\w+|disabilit\w+|condition|medication|mental|ethnic\w*|race|religio\w+|faith|belief|sexual\w*|"
                        r"orientation|gender identity|pregnan\w+|trade union|political|biometric|offen[cs]es?|convictions?|immigration)\b", re.I)
_VALUES = {"email": re.compile(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}"), "phone": re.compile(r"(?:\+44|0)[\d\s()\-]{9,14}"),
           "postcode": re.compile(rf"(?:{_AREAS})\d[A-Z\d]? ?\d[ABD-HJLNP-UW-Z]{{2}}", re.I), "identity number": re.compile(PATTERNS["national_insurance"][0])}


def _plain(name) -> str:
    said = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(name or ""))  # firstName, first_name
    return " ".join(re.sub(r"[_\-/:*]+|\(.*?\)", " ", said).lower().split())


def columns(header: list, rows: list[list]) -> dict[int, str]:
    """{column position: kind} for the columns that seem to hold personal data, from their names and their values."""
    out: dict[int, str] = {}
    names = [_plain(c) for c in header]
    for i, n in enumerate(names):
        kind = next((k for k, rx in _SURE if re.fullmatch(rx, n)), "")
        if not kind:
            vals = [v for v in (text(r[i]) for r in rows[:500] if i < len(r)) if v]
            kind = next((k for k, rx in _VALUES.items() if vals and sum(bool(rx.fullmatch(v)) for v in vals) >= .5 * len(vals)), "")
        if kind:
            out[i] = kind
    if out:  # "Name" in a parts list is a part; beside an email address it is a person
        for i, n in enumerate(names):
            kind = next((k for k, rx in _LIKELY if re.fullmatch(rx, n)), "")
            if kind and i not in out:
                out[i] = kind
    return out


def sensitive(header: list) -> list[str]:
    """Columns about health, ethnicity, religion and the like."""
    return [str(c) for c in header if _SENSITIVE.search(_plain(c))]


def label(cells: list[str], found: dict[int, str], shift: list[int] | None = None) -> list[str]:
    """A row as text, with the label that the hiding patterns look for in front of names, addresses, postcodes and birth dates."""
    at = {(shift[i] if shift else i): LABELS[k] for i, k in found.items() if k in LABELS}
    return [f"{at[i]}: {re.sub('[|]', '/', c)}" if i in at and c else c for i, c in enumerate(cells)]
