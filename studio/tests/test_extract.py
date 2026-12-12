from pathlib import Path

from m2lab.extract import extract_file, sniff_kind
from m2lab.extract.parsers import parse_dimensions


def test_bracket_drawing(samples, tmp_path):
    fx = extract_file(samples / "AC-1042_mounting-bracket.pdf", "F1", tmp_path)
    tb = {k: v["value"] for k, v in fx["title_block"].items()}
    assert tb["drawing_number"] == "AC-1042"
    assert tb["revision"] == "B"
    assert tb["material"] == "S355JR"
    assert "approved_by" not in tb  # "-" means not approved
    assert [r["rev"] for r in fx["revisions"]] == ["A", "B", "C"]
    assert len(fx["notes"]) == 4
    texts = {d["text"] for d in fx["dimensions"]}
    assert {"240 ±0.2", "Ø12 ±0.1", "Ø40 H7"} <= texts
    assert fx["signals"]["drawing_score"] > 0.6
    assert fx["previews"] and (tmp_path / fx["previews"][0]).exists()
    # every structured row is citable
    ids = {e["id"] for e in fx["evidence"]}
    assert all(d["id"] in ids for d in fx["dimensions"])


def test_assembly_bom_with_balloons_on_same_line(samples, tmp_path):
    fx = extract_file(samples / "pump-assembly" / "AC-2000_pump-assembly.pdf", "F1", tmp_path)
    assert [r["part_number"] for r in fx["bom"]] == ["AC-2001", "AC-1042", "AC-1050", "ISO-4017-M8x30", "SKF-6205-2RS"]
    assert fx["bom"][1]["qty"] == 2


def test_spreadsheet_bom_and_profile(samples, tmp_path):
    fx = extract_file(samples / "pump-assembly" / "AC-2000_purchasing-BOM.xlsx", "F2", tmp_path)
    assert fx["kind"] == "spreadsheet"
    assert {r["part_number"]: r["qty"] for r in fx["bom"]}["AC-1042"] == 4
    prof = fx["tables"][0]["profile"]
    assert prof["Qty"]["type"] == "number"
    assert fx["title_block"] == {}


def test_dxf(samples, tmp_path):
    fx = extract_file(samples / "AC-1050_drive-shaft.dxf", "F1", tmp_path)
    assert fx["kind"] == "dxf"
    assert fx["metadata"]["units"] == "mm"
    assert fx["title_block"]["drawing_number"]["value"] == "AC-1050"
    assert any(d["nominal"] == 240 for d in fx["dimensions"])


def test_docx_and_text(samples, tmp_path):
    fx = extract_file(samples / "pump-assembly" / "TS-2000_pump-specification.docx", "F3", tmp_path)
    assert "ISO 2768-m" in fx["entities"]["standards"]
    assert not any(d["type"] == "angle" for d in fx["dimensions"])  # "80 °C" is a temperature
    note = extract_file(samples / "supplier-note.txt", "F1", tmp_path)
    assert note["kind"] == "text"


def test_sniff_ignores_extension(tmp_path):
    p = tmp_path / "fake.pdf"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    assert sniff_kind(p) == "image"
    z = tmp_path / "archive.xlsx.zip"
    z.write_bytes(b"PK\x03\x04" + b"0" * 64)
    assert sniff_kind(z) == "binary"  # archives are never opened


def test_dimension_parser():
    dims = parse_dimensions([("Ø25 H7  M8x1.25  R3  12 +0.1/-0.05  30°", "page 1")])
    kinds = {d["type"] for d in dims}
    assert {"diameter", "thread", "radius", "linear", "angle"} <= kinds
    thread = next(d for d in dims if d["type"] == "thread")
    assert thread["pitch"] == 1.25


def test_pdf_values_get_boxes_on_the_page(samples, tmp_path):
    """The review studio draws a box where each value was read: fractions of the page, top-left origin."""
    fx = extract_file(samples / "AC-1042_mounting-bracket.pdf", "F1", tmp_path)
    tb = fx["title_block"]
    for k in ("drawing_number", "revision", "material"):
        box = tb[k]["box"]
        assert box["page"] == 1
        assert all(0 <= box[c] <= 1 for c in ("x", "y", "w", "h"))
    # the title block sits bottom right; "MATERIAL: S355JR" there, not the revision row near the top
    assert tb["material"]["box"]["x"] > 0.5 and tb["material"]["box"]["y"] > 0.7
    assert tb["drawing_number"]["box"]["y"] < tb["material"]["box"]["y"]
    by_id = {e["id"]: e for e in fx["evidence"]}
    assert by_id[tb["revision"]["evidence"]]["box"] == tb["revision"]["box"]
    assert any(e.get("box") for e in fx["evidence"] if e["kind"] == "dimension")


def test_non_pdf_has_no_boxes(samples, tmp_path):
    fx = extract_file(samples / "AC-1050_drive-shaft.dxf", "F1", tmp_path)
    assert not any(e.get("box") for e in fx["evidence"])
