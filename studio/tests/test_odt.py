"""OpenDocument text files (.odt): headings, paragraphs and tables, and files built to do harm."""

from __future__ import annotations

import zipfile

import pytest

from m2lab.extract import extract_file, odt

from .conftest import odt_table, write_odt


def read(tmp_path, body, head=""):
    path = tmp_path / "spec.odt"
    write_odt(path, body, head)
    return extract_file(path, "F1", tmp_path / "out", render_previews=False)


def text(fx):
    return "\n".join(e["text"] for e in fx["evidence"])


def test_headings_paragraphs_and_tables(tmp_path):
    fx = read(tmp_path, "<text:h>Pump specification</text:h><text:p>Rated flow<text:s/>40 <text:span>m3/h</text:span>"
                        "<text:line-break/>at 12 bar.</text:p>" + odt_table([["Part", "Qty"], ["Bolt M8", "4"], ["Washer", "8"]]))
    assert fx["kind"] == "word" and not fx["warnings"]
    assert "Pump specification\nRated flow 40 m3/h at 12 bar." in text(fx)
    table = fx["tables"][0]
    assert table["columns"] == ["Part", "Qty"] and table["rows"] == [["Bolt M8", "4"], ["Washer", "8"]]
    assert any(e["loc"] == "table 1" and "Bolt M8 | 4" in e["text"] for e in fx["evidence"])


def test_notes_and_text_boxes_follow_their_paragraph(tmp_path):
    body = ("<text:p>Main<text:note><text:note-citation>1</text:note-citation><text:note-body><text:p>The footnote</text:p>"
            "</text:note-body></text:note> text</text:p><text:p><draw:frame><draw:text-box><text:p>In a box</text:p></draw:text-box></draw:frame></text:p>")
    assert text(read(tmp_path, body)) == "Main text\nThe footnote\nIn a box"


def test_deleted_text_and_comments_are_left_out(tmp_path):
    body = ("<text:tracked-changes><text:changed-region><text:deletion><text:p>Old price</text:p></text:deletion></text:changed-region>"
            "</text:tracked-changes><text:p>New price<office:annotation><text:p>Too low?</text:p></office:annotation></text:p>")
    assert text(read(tmp_path, body)) == "New price"


def test_merged_repeated_and_nested_cells_keep_the_columns(tmp_path):
    p = "<text:p>{}</text:p>"
    body = ('<table:table><table:table-row><table:table-cell table:number-columns-spanned="2">' + p.format("Wide") + "</table:table-cell>"
            "<table:covered-table-cell/><table:table-cell>" + p.format("C") + '</table:table-cell></table:table-row>'
            '<table:table-row table:number-rows-repeated="2"><table:table-cell table:number-columns-repeated="2">' + p.format("x")
            + "</table:table-cell><table:table-cell>" + p.format("in") + odt_table([["deep"]]) + "</table:table-cell></table:table-row></table:table>")
    t = read(tmp_path, body)["tables"]
    assert len(t) == 1 and t[0]["columns"] == ["Wide", "", "C"] and t[0]["rows"] == [["x", "x", "in deep"]] * 2


def test_a_small_file_cannot_become_a_huge_one(tmp_path):
    body = ('<table:table><table:table-row table:number-rows-repeated="999999999"><table:table-cell table:number-columns-repeated="999999999">'
            f"<text:p>{'a' * 500}</text:p></table:table-cell></table:table-row></table:table>")
    write_odt(tmp_path / "bomb.odt", body)
    _, tables, whole = odt.read(tmp_path / "bomb.odt", 400_000, 50_000)
    assert not whole and sum(len(c) for t in tables for r in t for c in r) <= 400_000


def test_a_very_long_document_is_cut_and_says_so(tmp_path):
    fx = read(tmp_path, f"<text:p>{'word ' * 100}</text:p>" * 2000)
    assert "only the first part was read" in fx["warnings"][0] and 300_000 < len(text(fx)) < 401_000  # and a line break per chunk


def test_entities_are_refused(tmp_path):
    fx = read(tmp_path, "<text:p>&a;</text:p>", '<!DOCTYPE x [<!ENTITY a "boom">]>')
    assert "code that Studio does not run" in fx["warnings"][0] and "boom" not in text(fx)


@pytest.mark.parametrize("content", [None, b"\x8f\x01 locked with a password"])
def test_a_damaged_or_locked_file_gets_a_plain_message(tmp_path, content):
    path = tmp_path / "locked.odt"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        if content:
            z.writestr("content.xml", content)
    fx = extract_file(path, "F1", tmp_path / "out", render_previews=False)
    assert "damaged or locked with a password" in fx["warnings"][0]
