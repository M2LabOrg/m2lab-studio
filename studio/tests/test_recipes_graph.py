from m2lab import recipes
from m2lab.graph_store import GraphStore


def test_normalize_keeps_recipes_runnable():
    r = recipes.normalize({"name": "x", "steps": [{"id": "graph"}, {"id": "approval"}, {"id": "bogus"}, {"id": "agent"}]})
    ids = [s["id"] for s in r["steps"]]
    assert ids[0] == "read" and "bogus" not in ids and "export" in ids
    assert ids.index("graph") > ids.index("approval")  # publishing only after approval


def test_offline_draft_from_goal():
    r = recipes.draft_offline("Check supplier drawings and let me approve before anything is saved")
    ids = [s["id"] for s in r["steps"]]
    assert "approval" in ids and "agent" in ids and "drawings/**" in r["match"]
    r2 = recipes.draft_offline("Index private HR files, no AI")
    assert "agent" not in [s["id"] for s in r2["steps"]]


def test_recipe_book_matching(tmp_path):
    book = recipes.RecipeBook(tmp_path)
    assert book.for_path("random.pdf")["id"] == "smart-inbox"
    assert book.for_path("drawings/a.pdf")["id"] == "drawing-review"
    assert book.for_path("forecast")["id"] == "forecast"
    assert book.for_path("forecast/sales.csv")["id"] == "forecast"
    book.save({"name": "Supplier docs", "match": ["suppliers/**"], "steps": [{"id": "read"}, {"id": "checks"}]})
    assert book.for_path("suppliers/x.pdf")["id"] == "supplier-docs"


def test_graph_search_and_citations(tmp_path):
    g = GraphStore(tmp_path / "g.db")
    g.add_fact(("drawing", "AC-2000"), "contains_part", ("part", "AC-1042"), file="asm.pdf", loc="page 1", snippet="qty 2")
    g.add_fact(("drawing", "AC-1042"), "made_of", ("material", "S355JR"), file="bracket.pdf", loc="page 1")
    g.add_fact(("part", "AC-1042"), "supplied_by", ("supplier", "In-house"), file="bom.xlsx", loc="sheet BOM, row 3")
    res = g.search("Where is AC-1042 used?")
    facts = " ".join(f["fact"] for f in res["facts"])
    assert "AC-2000" in facts and all(f["source"] for f in res["facts"])
    assert g.where_used("dv-1042")[0]["file"] == "asm.pdf"
