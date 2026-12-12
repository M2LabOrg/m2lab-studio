"""Receipt fields from text lines (no OCR or image libraries needed)."""

from __future__ import annotations

import pytest

from m2lab.extract import receipts as rc
from m2lab.extract import scan_info


# ── receipt fields from text (no OCR needed) ────────────────────────────────
@pytest.mark.parametrize("text,value", [("1.234,56", 1234.56), ("1,234.56", 1234.56), ("23,50", 23.5),
                                        ("EUR 23.50", 23.5), ("12", 12.0), ("abc", None)])
def test_amounts(text, value):
    assert rc.parse_amount(text) == value


@pytest.mark.parametrize("text,us,iso", [
    ("Data: 03/12/2026 08:41", False, "2026-12-03"),
    ("Data: 03/12/202608:41", False, "2026-12-03"),      # OCR glued the time on
    ("12/31/26", False, "2026-12-31"),                   # unambiguous month-first
    ("03/12/2026", True, "2026-03-12"),                  # US receipt
    ("2026-12-05", False, "2026-12-05"),
    ("Arrival 02 Dec 2026", False, "2026-12-02"),
    ("Dez. 7, 2026", False, "2026-12-07"),
    ("05 de setembro 2026", False, None),                # "de" between: not claimed
])
def test_dates(text, us, iso):
    d = rc.parse_date(text, us)
    assert (d.isoformat() if d else None) == iso


def _fields(lines):
    r = rc.parse_receipt([(t, "page 1") for t in lines])
    return r, {k: v["value"] for k, v in r["fields"].items()}


def test_total_is_not_subtotal_tax_or_change():
    r, f = _fields(["CAFE CENTRAL", "Wien", "Melange 4,80", "Sachertorte 7,90", "Zwischensumme 12,70",
                    "MwSt 10% 1,15", "SUMME EUR 12,70", "Bar 20,00", "Rückgeld 7,30", "Danke!"])
    assert f["total"] == "12.70" and f["currency"] == "EUR" and f["tax"] == "1.15"
    assert f["merchant"] == "CAFE CENTRAL" and f["category"] == "Meals" and f["payment"] == "Cash"
    assert r["score"] >= 0.6


def test_city_tax_is_not_vat_and_merchant_decides_category():
    _, f = _fields(["CIDADE TAXI LISBOA", "Hotel Miradouro -> Aeroporto", "TOTAL A PAGAR EUR 15,90", "IVA 6% incl. 0,90"])
    assert f["category"] == "Transport" and f["total"] == "15.90" and f["tax"] == "0.90"
    _, f = _fields(["HOTEL MIRADOURO", "City tax 3 x 4.00  12.00", "VAT 6% incl.  16.30", "AMOUNT DUE EUR  300.00"])
    assert f["merchant"] == "HOTEL MIRADOURO" and f["tax"] == "16.30" and f["total"] == "300.00"


def test_kroner_is_flagged_as_ambiguous():
    _, f = _fields(["NARVESEN", "Kaffe 39,00", "TOTALT kr 39,00", "Takk!"])
    assert f["currency"] == "DKK/NOK/SEK"


def test_a_spec_is_not_a_receipt():
    r, _ = _fields(["Pump specification TS-2000", "The pump shall deliver 12.50 m3/h", "Total head 32.00 m"] * 10)
    assert r["score"] < 0.6


def test_scan_names():
    assert scan_info("receipt--lisbon-trip--20261212-084100.jpg") == {"kind": "receipt", "group": "lisbon-trip"}
    assert scan_info("Oslo March/IMG_0012.jpg") == {"group": "oslo-march", "group_name": "Oslo March"}
    assert scan_info("plain.pdf") == {}
