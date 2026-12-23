"""One reader for every table: CSV, Excel and ODS (m2lab/sheets.py), and personal data in tables (m2lab/personal.py)."""

import zipfile
from datetime import datetime

import pytest

from m2lab import personal, sheets
from m2lab import policy as pol
from m2lab.extract import extract_file, sniff_kind
from m2lab.forecast import data

NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
      'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"')


def words(s):
    return f'<table:table-cell office:value-type="string"><text:p>{s}</text:p></table:table-cell>'


def num(v, kind="float", shown=""):
    return f'<table:table-cell office:value-type="{kind}" office:value="{v}"><text:p>{shown or v}</text:p></table:table-cell>'


def ods(path, *tables, prolog=""):
    body = "".join(f'<table:table table:name="{n}"{extra}>{rows}</table:table>' for n, rows, extra in tables)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
        z.writestr("content.xml", f'<?xml version="1.0"?>{prolog}<office:document-content {NS}><office:automatic-styles><style:style style:name="off" style:family="table">'
                                  f'<style:table-properties table:display="false"/></style:style></office:automatic-styles><office:body><office:spreadsheet>{body}'
                                  '</office:spreadsheet></office:body></office:document-content>')
    return path


def row(*cells, times=1):
    return f'<table:table-row table:number-rows-repeated="{times}">{"".join(cells)}</table:table-row>'


EMPTY = '<table:table-cell table:number-columns-repeated="16380"/>'


@pytest.fixture()
def official(tmp_path):
    """Laid out as government statistics are: title, notes, names on row 6, hidden values, and thousands of empty cells."""
    note = '<table:table-cell office:value-type="string"><office:annotation><text:p>a comment</text:p></office:annotation><text:p>North</text:p></table:table-cell>'
    return ods(tmp_path / "official.ods",
               ("Table_1", row(words("Table 1: Searches by area, England, year ending March 2025"), EMPTY) + row(words("Source: Home Office")) + row(EMPTY, times=3)
                + row(words("Area"), words("Searches"), words("Arrest rate"), words("Rate"), EMPTY)
                + row(note, num("1035", shown="1,035"), num("0.037037037037037035", "percentage", "3.7%"), num("12.930398649526", shown="12.9"), EMPTY)
                + row(words("South"), num("590"), words("[c]"), num("8.5")) + row(EMPTY, times=1000) + row(words("1. Counts are rounded.")) + row(EMPTY, times=1_000_000), ""),
               ("Working", row(words("A"), words("B")) + row(words("x"), num(1)), ' table:style-name="off"'))


def test_ods_tables_keep_their_cell_addresses_exact_values_and_notes(official):
    t, hidden = sheets.tables(official)
    assert (t.header, t.header_row, t.numbers) == (["Area", "Searches", "Arrest rate", "Rate"], 6, [7, 8]) and hidden.hidden and not t.hidden
    assert [sheets.text(c) for c in t.rows[0]] == ["North", "1035", "3.7037037037%", "12.930398649526"] and t.rows[1][2] == "[c]"
    assert t.cell(0, 1) == "B7" and t.cell(1, 3) == "D8" and sheets.column_letter(27) == "AB"
    assert t.notes[0].startswith("Table 1: Searches by area") and t.after == ["1. Counts are rounded."]


def test_the_same_table_reads_the_same_in_every_format(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "V"
    for r in (["Our charity: visits 2025"], [], ["Month", "Visits", "Share"], [datetime(2025, 1, 1), 127, 0.25], [datetime(2025, 2, 1), 1147, 0.3]):
        ws.append(r)
    ws["C4"].number_format = ws["C5"].number_format = "0%"
    wb.save(tmp_path / "v.xlsx")
    date_ = lambda d: f'<table:table-cell office:value-type="date" office:date-value="{d}"><text:p>x</text:p></table:table-cell>'
    ods(tmp_path / "v.ods", ("V", row(words("Our charity: visits 2025")) + row(EMPTY) + row(words("Month"), words("Visits"), words("Share"))
                             + row(date_("2025-01-01"), num(127), num(.25, "percentage")) + row(date_("2025-02-01"), num(1147), num(.3, "percentage")), ""))
    (tmp_path / "v.csv").write_text("Our charity: visits 2025\n\nMonth,Visits,Share\n2025-01-01,127,25%\n2025-02-01,1147,30%\n")
    (tmp_path / "semi.csv").write_text("Month;Visits;Share\n2025-01-01;127;25%\n2025-02-01;1147;30%\n")
    (tmp_path / "utf16.csv").write_bytes("Month\tVisits\tShare\n2025-01-01\t127\t25%\n2025-02-01\t1147\t30%\n".encode("utf-16"))
    for name in ("v.xlsx", "v.ods", "v.csv", "semi.csv", "utf16.csv"):
        t = sheets.tables(tmp_path / name)[0]
        assert t.header == ["Month", "Visits", "Share"], name
        assert [[sheets.text(c) for c in r] for r in t.rows] == [["2025-01-01", "127", "25%"], ["2025-02-01", "1147", "30%"]], name
        assert data.read_tables(tmp_path / name)[0].columns == ["Month", "Visits", "Share"], name


def test_numbers_as_europe_writes_them_and_words_with_commas(tmp_path):
    (tmp_path / "eu.csv").write_text("Site;Cost;Total\nLisbon;3,5;1.234,50\nPorto;12,25;900,00\n")
    assert sheets.tables(tmp_path / "eu.csv")[0].rows == [["Lisbon", "3.5", "1234.50"], ["Porto", "12.25", "900.00"]]
    (tmp_path / "uk.csv").write_text("Site,Note,Cost\nLeeds,\"small, old\",\"1,234\"\nYork,new,5\n")
    t = sheets.tables(tmp_path / "uk.csv")[0]
    assert t.rows[0] == ["Leeds", "small, old", "1,234"] and sheets.number(t.rows[0][2]) == 1234


def test_two_tables_in_a_sheet_and_names_that_repeat(tmp_path):
    (tmp_path / "two.csv").write_text("Area,Count\nNorth,5\nSouth,6\n\nGroup,People\nA,7\nB,8\n")
    assert [(t.header, t.header_row, len(t.rows)) for t in sheets.tables(tmp_path / "two.csv")] == [(["Area", "Count"], 1, 2), (["Group", "People"], 5, 2)]
    (tmp_path / "years.csv").write_text(",,2023/24,,2024/25,\nLaw,Area,Black,White,Black,White\ns1,Met,5,6,7,8\ns2,Met,5,6,7,8\n")
    t = sheets.tables(tmp_path / "years.csv")[0]
    assert t.header == ["Law", "Area", "Black", "White", "Black (2)", "White (2)"] and t.repeated == ["Black", "White"]
    (tmp_path / "wide.csv").write_text("Area,2023,2024\nNorth,5,6\nSouth,7,8\n")
    assert sheets.tables(tmp_path / "wide.csv")[0].header == ["Area", "2023", "2024"]
    (tmp_path / "one.csv").write_text("just a line of words\nand another\n")
    assert sheets.tables(tmp_path / "one.csv") == []


def test_long_files_are_counted_and_only_partly_kept(tmp_path):
    (tmp_path / "big.csv").write_text("id,service\n" + "\n".join(f"{i},{'Food' if i % 3 else 'Advice'}" for i in range(25_000)))
    t = sheets.tables(tmp_path / "big.csv", keep=100)[0]
    assert (t.count, len(t.rows), t.truncated) == (25_000, 99, True)
    fx = extract_file(tmp_path / "big.csv", "F1", tmp_path / "out", render_previews=False)
    assert fx["tables"][0]["row_count"] == 25_000 and len(fx["tables"][0]["rows"]) == 200
    assert any("service: Food 16,666 rows, Advice 8,334 rows" in e["text"] and "all 25,000 rows" in e["text"] for e in fx["evidence"])


def test_traps_are_refused(tmp_path, official):
    bomb = '<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]>'
    with pytest.raises(sheets.SheetError, match="does not run"):
        sheets.tables(ods(tmp_path / "bomb.ods", ("A", row(words("&b;")), ""), prolog=bomb))
    with pytest.raises(sheets.SheetError, match="does not run"):  # out of sight of a quick look at the start
        sheets.tables(ods(tmp_path / "late.ods", ("A", row(words("x")), ""), prolog=f"<!--{'x' * 9000}-->{bomb}"))
    (tmp_path / "broken.ods").write_bytes(official.read_bytes()[:400])
    (tmp_path / "not.xlsx").write_text("a,b\n1,2\n")
    (tmp_path / "zip.csv").write_bytes(official.read_bytes())
    (tmp_path / "link.ods").symlink_to(official)
    for name in ("broken.ods", "not.xlsx", "zip.csv", "link.ods"):
        with pytest.raises(sheets.SheetError):
            sheets.tables(tmp_path / name)


def test_the_inbox_opens_ods_and_a_title_is_not_the_column_names(official, tmp_path):
    assert sniff_kind(official) == "spreadsheet"
    fx = extract_file(official, "F1", tmp_path / "out", render_previews=False)
    assert fx["tables"][0]["columns"] == ["Area", "Searches", "Arrest rate", "Rate"] and fx["tables"][0]["header_row"] == 6
    assert any("North | 1035 | 3.7037037037%" in e["text"] for e in fx["evidence"]) and not any("a comment" in e["text"] for e in fx["evidence"])


# ── personal data ────────────────────────────────────────────────────────────
CLIENT = ("Name,Email,Postcode,Phone,Date of birth,Condition,Visits\nMaria Silva,maria@example.org,SW1A 1AA,07700 900123,03/04/1988,diabetes,4\n"
          "John O'Neill,john@example.org,M1 1AE,020 7946 0958,12/11/1990,none,2\n")


def test_what_a_cloud_model_sees_of_a_clients_records(tmp_path):
    (tmp_path / "clients.csv").write_text(CLIENT)
    fx = extract_file(tmp_path / "clients.csv", "F1", tmp_path / "out", render_previews=False)
    assert fx["tables"][0]["personal"] == {"Name": "name", "Email": "email", "Postcode": "postcode", "Phone": "phone", "Date of birth": "birth date"}
    seen = pol.redact_text("\n".join(e["text"] for e in fx["evidence"]), pol.load_policy())[0]
    for private in ("Maria", "Silva", "John", "Neill", "SW1A", "1AE", "900123", "7946", "1988", "1990", "example.org"):
        assert private not in seen, private
    assert "diabetes" in seen and "Visits" in seen  # the rest of the table can still be used
    assert "Maria Silva" in "\n".join(e["text"] for e in fx["evidence"])  # and nothing is lost on this computer


def test_labels_survive_a_long_table(tmp_path):
    (tmp_path / "many.csv").write_text("First name,Surname,Visits\n" + "\n".join(f"Personne{i},Famille{i},{i}" for i in range(290)))
    fx = extract_file(tmp_path / "many.csv", "F1", tmp_path / "out", render_previews=False)
    for e in fx["evidence"]:  # each piece on its own, because Ask sends pieces
        out = pol.redact_text(e["text"], pol.load_policy())[0]
        assert "Personne" not in out and "Famille" not in out


def test_parts_are_not_people():
    assert personal.columns(["Item", "Name", "Qty", "Material"], [["1", "Pump Housing", "2", "Steel"]]) == {}
    assert personal.columns(["firstName", "tel_no", "NHS number"], []) == {0: "name", 1: "phone", 2: "identity number"}
    assert personal.columns(["Who", "Where"], [["a@b.org", "LS1 4AP"], ["c@d.org", "YO1 7HH"]]) == {0: "email", 1: "postcode"}
    assert personal.sensitive(["Ethnic group", "Service", "Health condition"]) == ["Ethnic group", "Health condition"]


KEEP = ["Shaft Ø25 H7, M8 x 1.25, R3, 12 +0.1/-0.05", "ISO 4017 M8x30", "Drawing 0123456789 rev B dated 03/04/2025", "Total 1,035 in 2024/25", "part name: Bearing", "0800 is a price band",
        "E23000036 Avon and Somerset", "SKF 6205 2RS", "tolerance 0.0251 0.0345", "born to run"]
HIDE = ["Call 07700 900123 now", "Call 07700900123", "(020) 7946 0958", "0161 496 0000", "+44 (0)7700 900123", "+44 7700 900123", "lives at SW1A 1AA", "postcode: sw1a1aa", "NI QQ123456C is not valid, AB123456C is",
        "Surname: Silva", '"First name": "Maria"', "DOB 03/04/1988", "born on 3 April 1988", "NHS number: 943 476 5919", "Person's address: 12 High St, Leeds"]


@pytest.mark.parametrize("local", [True, False])
def test_hiding_catches_people_and_leaves_drawings_alone(monkeypatch, local):
    if local:
        monkeypatch.setattr(pol, "_guardrail_module", lambda: None)
    monkeypatch.setattr(pol, "_PATTERN_CACHE", {})
    policy = pol.load_policy()
    for s in KEEP:
        assert pol.redact_text(s, policy)[0] == s
    for s in HIDE:
        assert "[REDACTED" in pol.redact_text(s, policy)[0], s


def test_the_guardrail_server_has_the_same_patterns():
    mod = pol._guardrail_module()
    if mod is None:
        pytest.skip("the servers are not in this checkout")
    assert {k: (mod.PII_PATTERNS[k]["pattern"], mod.PII_PATTERNS[k]["redact_with"]) for k in personal.PATTERNS} == personal.PATTERNS
