"""The graph knows what is in a document (people, sections, figures, formulas, references), each
project is its own cluster, the agent's links agree with Studio's names, and the graph page can show
one project or all of them."""

from __future__ import annotations

import json

from m2lab import graph_build as gb
from m2lab.graph_store import GraphStore, node_id

from tests.test_eyes import H, openrouter, web  # noqa: F401  (fixtures)


def _paper(name="cold-case.pdf"):
    ev = lambda i, text, role=None, page=1: {"id": f"F1:T{i}", "kind": "text", "text": f"[{role}] {text}" if role else text,  # noqa: E731
                                             "role": role, "loc": f"page {page}", "page": page}
    return {
        "name": name, "doc_type": "report",
        "metadata": {"Title": "Cold case: The death of common guillemots in the Barents Sea"},
        "title_block": {"title": {"value": "Cold case: The death of common guillemots in the Barents Sea", "loc": "page 1"},
                        "author": {"value": "Michel d. S. Mesquita and Kjell Einar Erikstad", "loc": "page 1"},
                        "journal": {"value": "Significance", "loc": "page 1"}, "year": {"value": "2016"}},
        "evidence": [
            ev(1, "Case details", "heading"),
            ev(2, "Let us start with the basics. Common guillemots weigh about a kilogram and", "heading"),
            ev(3, "Michel d. S. Mesquita", "heading"),
            ev(9, "Figure 1, below, and Figure 2, page 30), only about 20% of the", "caption", 1),
            ev(4, "FIGURE 1 An example of a monitoring plot for the common guillemot.", "caption", 2),
            ev(5, "Table 2: Model comparison by AICc", "caption", 5),
            ev(6, "lnN_{t+1} = lnN_t + r + ε_t", "equation", 6),
            ev(7, "References", "heading", 6),
            ev(8, "1. Erikstad, K. E., Reiertsen, T. K., Barrett, R. T., & Sandvik, H. (2013) Seabird–fish interactions. "
                  "Marine Ecology Progress Series, 475, 267–276. 2. Wilks, D. (2011) Statistical Methods in the Atmospheric "
                  "Sciences. Oxford: Academic Press.", "paragraph", 6),
        ],
        "tables": [],
    }


def test_a_paper_brings_its_people_sections_figures_formulas_and_references():
    facts = gb.document_facts(_paper())
    got = {(f["rel"], f["dst_type"], f["dst"]) for f in facts}
    title = "Cold case: The death of common guillemots in the Barents Sea"
    assert all(f["src"] == title or f["src_type"] == "section" for f in facts)  # sections hold their figures
    assert ("authored_by", "person", "Michel d. S. Mesquita") in got
    assert ("authored_by", "person", "Kjell Einar Erikstad") in got
    assert ("published_in", "journal", "Significance") in got
    assert ("has_section", "section", "Case details") in got
    # an author's name set as a heading, and a long sentence flagged as a heading, are not sections
    assert not any(r == "has_section" and d in {"Michel d. S. Mesquita"} or d.startswith("Let us") for r, _, d in got)
    assert ("cites", "reference", "Erikstad et al. 2013") in got and ("cites", "reference", "Wilks 2011") in got
    fig = next(f for f in facts if f["dst_type"] == "figure")
    assert fig["dst"].endswith("Figure 1") and fig["loc"] == "page 2" and fig["props"]["caption"].startswith("An example")
    assert any(f["dst_type"] == "table" and f["dst"].endswith("Table 2") for f in facts)
    formula = next(f for f in facts if f["dst_type"] == "formula")
    assert formula["props"]["latex"].startswith("lnN") and formula["loc"] == "page 6"
    assert ("stored_as", "file", "cold-case.pdf") in got


def test_drawings_keep_their_own_facts():
    assert gb.document_facts({"name": "AC-1042.pdf", "doc_type": "engineering_drawing", "title_block": {}, "evidence": []}) == []


def test_agent_links_are_tidied_to_match():
    files = [_paper()]
    tidy = gb.tidy_agent_facts([
        {"src_type": "document", "src": "cold-case.pdf", "rel": "authored_by", "dst_type": "concept", "dst": "Kjell Einar Erikstad"},
        {"src_type": "drawing", "src": "AC-1042", "rel": "has_revision", "dst_type": "revision", "dst": "B"},
        {"src_type": "document", "src": "cold-case.pdf", "rel": "cites", "dst_type": "document", "dst": "Wilks, D. (2011) Statistical Methods"},
    ], files)
    assert tidy[0]["src"].startswith("Cold case") and tidy[0]["dst_type"] == "person"
    assert tidy[1]["dst"] == "AC-1042 rev B"
    assert (tidy[2]["dst_type"], tidy[2]["dst"]) == ("reference", "Wilks 2011")


def test_tidy_merges_older_duplicates(tmp_path):
    g = GraphStore(tmp_path / "g.db")
    g.add_fact(("drawing", "AC-1042"), "has_revision", ("revision", "B"), file="a.pdf", origin="agent")
    g.add_fact(("drawing", "AC-1042"), "has_revision", ("revision", "AC-1042 rev B"), file="b.pdf")
    g.add_fact(("document", "paper"), "authored_by", ("concept", "Kjell Einar Erikstad"), file="p.pdf", origin="agent")
    assert g.tidy() == 2
    ids = {n["id"] for n in g.export()["nodes"]}
    assert node_id("revision", "B") not in ids and node_id("revision", "AC-1042 rev B") in ids
    assert node_id("person", "Kjell Einar Erikstad") in ids and node_id("concept", "Kjell Einar Erikstad") not in ids
    assert len(g.revisions_of("AC-1042")) == 2  # both files' links now meet on one revision


def test_export_for_some_jobs_only(tmp_path):
    g = GraphStore(tmp_path / "g.db")
    g.add_facts([{"src_type": "project", "src": "Seabirds", "rel": "contains", "dst_type": "document", "dst": "Cold case"}], job_id="j1")
    g.add_facts([{"src_type": "drawing", "src": "AC-1042", "rel": "made_of", "dst_type": "material", "dst": "S355"}], job_id="j2")
    one = g.export(job_ids={"j1"})
    assert {n["label"] for n in one["nodes"]} == {"Seabirds", "Cold case"}
    assert len(g.export()["nodes"]) == 4


def test_graph_page_shows_one_project_and_fills_in_older_files(web, env):  # noqa: F811
    from m2lab.ledger import Ledger
    from m2lab.settings import load_settings

    s = load_settings()
    proj = web.post("/api/studio/projects", headers=H, json={"name": "Seabirds"}).get_json()
    led = Ledger(s.ledger_db)
    folder = s.inbox / proj["folder"]
    for jid, src in (("j-paper", folder / "cold-case.pdf"), ("j-other", s.inbox / "AC-1042.pdf")):
        led.create_job(jid, str(src), jid, "fp-" + jid)
        d = s.outbox / jid
        d.mkdir(parents=True, exist_ok=True)
        files = [_paper()] if jid == "j-paper" else [{"name": "AC-1042.pdf", "doc_type": "engineering_drawing",
                                                        "title_block": {}, "evidence": []}]
        (d / "result.json").write_text(json.dumps({"job_id": jid, "status": "done", "files": files}))
    GraphStore(s.graph_db).add_facts([{"src_type": "drawing", "src": "AC-1042", "rel": "made_of",
                                       "dst_type": "material", "dst": "S355", "file": "AC-1042.pdf"}], job_id="j-other")
    everything = web.get("/api/studio/graph").get_json()
    kinds = {n["type"] for n in everything["nodes"]}
    assert {"person", "figure", "formula", "reference", "section", "drawing"} <= kinds
    mine = web.get(f"/api/studio/graph?project={proj['id']}").get_json()
    labels = {n["label"] for n in mine["nodes"]}
    assert "Seabirds" in labels and "Michel d. S. Mesquita" in labels and "AC-1042" not in labels
    assert (s.state_dir / gb.MARK).exists()
    # once only: a second visit adds nothing new
    n = len(everything["edges"])
    assert len(web.get("/api/studio/graph").get_json()["edges"]) == n


def test_graph_page_has_the_new_tools():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "client" / "static" / "studio" / "studio.js").read_text()
    for bit in ('id="gproj"', 'id="gchips"', "How is it connected to", "function graphUsed", "Open in Graph",
                "data-layout", "id=\"grange\"", "function saveGraphPicture", "linkDirectionalArrowLength"):
        assert bit in src


def _paper2():
    ev = [
        {"id": "F1:T1", "role": "heading", "page": 1, "text": "[heading] Introduction"},
        {"id": "F1:T2", "role": "paragraph", "page": 1, "text": "Colonies collapsed (see Figure 1), as Erikstad et al. (2013) showed.3"},
        {"id": "F1:T3", "role": "caption", "page": 1, "text": "[caption] FIGURE 1 Counts of birds on Hornøya."},
        {"id": "F1:T4", "role": "heading", "page": 2, "text": "[heading] Methods"},
        {"id": "F1:T5", "role": "equation", "page": 2, "text": "[equation] N_{t+1} = N_t + r"},
        {"id": "F1:T6", "role": "heading", "page": 2, "text": "[heading] References"},
        {"id": "F1:T7", "role": "paragraph", "page": 2, "text": "1. Erikstad, K. E., Reiertsen, T. K. & Barrett, R. T. (2013) Seabird-fish interactions. "
                                                                  "2. Wilks, D. (2011) Statistical methods. 3. Mesquita, M. d. S., Erikstad, K. E. & Sandvik, H. (2015) Climate."},
    ]
    return {"name": "paper.pdf", "doc_type": "general_document", "evidence": ev,
            "title_block": {"title": {"value": "Cold case of the guillemots"}}}


def test_sections_hold_their_figures_and_point_to_what_they_cite():
    from m2lab.graph_build import document_facts

    facts = {(f["src_type"], f["src"].split(" · ")[-1], f["rel"], f["dst_type"], f["dst"].split(" · ")[-1]) for f in document_facts(_paper2())}
    assert ("section", "Introduction", "has_figure", "figure", "Figure 1") in facts
    assert ("section", "Methods", "has_formula", "formula", "Formula 1") in facts
    assert ("section", "Introduction", "cites", "reference", "Erikstad et al. 2013") in facts
    assert ("section", "Introduction", "cites", "reference", "Mesquita et al. 2015") in facts  # the ".3" after "showed"
    assert not any(f[0] == "document" and f[2] == "has_figure" for f in facts)


def test_deepen_turns_the_answer_into_linked_facts():
    from m2lab.graph_deep import _parse, facts_from

    answer = _parse('''Here: {"claims": [{"text": "Climate, not only food, drove the 1986-7 collapse", "section": "Introduction",
        "evidence": ["F1:T2"], "backed_by": ["Figure 1", "Erikstad et al. 2013", "Nobody 1999"]}],
      "numbers": [{"value": "20%", "meaning": "share of the colony that survived", "section": "Introduction", "evidence": ["F1:T2"]}],
      "concepts": [{"name": "teleconnections", "sections": ["Methods", "Nowhere"]}]}''')
    facts = facts_from(_paper2(), answer)
    rows = {(f["src_type"], f["rel"], f["dst_type"], f["dst"].split(" · ")[-1]) for f in facts}
    assert ("section", "makes_claim", "claim", "Climate, not only food, drove the 1986-7 collapse") in rows
    assert ("claim", "backed_by", "figure", "Figure 1") in rows
    assert ("claim", "backed_by", "reference", "Erikstad et al. 2013") in rows
    assert not any("Nobody" in f["dst"] for f in facts)
    assert ("section", "reports", "number", "20%: share of the colony that survived") in rows
    assert ("document", "about", "concept", "Teleconnections") in rows and ("section", "discusses", "concept", "Teleconnections") in rows
    assert all(f["origin"] == "ai-deep" for f in facts)
    # a broken answer still gives what can be read from it
    broken = _parse('{"claims": [{"text": "Sea ice acts as a lid on the heat", "section": "Methods", "evidence": []},'
                    ' {"text": "bad "quote" here"}], "numbers": [{"value": "95%", "meaning": "adult survival", "section": "x"}]')
    assert [c["text"] for c in broken["claims"]] == ["Sea ice acts as a lid on the heat"] and broken["numbers"][0]["value"] == "95%"
    assert next(f for f in facts if f["rel"] == "makes_claim")["props"]["page"] == 1


def test_deepen_can_be_stopped_between_papers(monkeypatch, tmp_path):
    import threading
    from types import SimpleNamespace

    from m2lab import graph_deep as gd

    gate, seen = threading.Event(), []
    docs = [{"job": f"j{i}", "file": "p.pdf", "title": f"Paper {i}", "chars": 2000, "created": i} for i in range(3)]
    monkeypatch.setattr(gd, "candidates", lambda *a, **k: docs)
    monkeypatch.setattr(gd, "deepen_one", lambda s, p, g, d: (seen.append(d["job"]), gate.wait(5), 4)[2])
    settings = SimpleNamespace(state_dir=tmp_path, model="m")
    ledger = SimpleNamespace(event=lambda *a, **k: None)
    gd.start(settings, {}, None, ledger, None)
    for _ in range(100):  # the first paper is being read
        if seen:
            break
        threading.Event().wait(0.02)
    gd.stop()
    gate.set()
    for _ in range(100):
        if not gd.RUN["running"]:
            break
        threading.Event().wait(0.05)
    assert seen == ["j0"] and gd.RUN["stopped"] and gd.RUN["added"] == 4
    assert list(gd._state(settings)) == ["j0/p.pdf"]  # what was read is kept


def test_deepen_retries_once_when_the_model_thinks_its_room_away(monkeypatch, tmp_path):
    import json as _json
    from types import SimpleNamespace

    from m2lab import graph_deep as gd
    from m2lab import llm

    job = tmp_path / "out" / "j1"
    job.mkdir(parents=True)
    (job / "result.json").write_text(_json.dumps({"files": [_paper2()]}))
    answers = iter(["", '{"claims": [{"text": "Climate drove the collapse of the colony", "section": "Introduction"}]}'])
    budgets = []

    def fake(settings, policy, msgs, **kw):
        budgets.append(kw["max_tokens"])
        return SimpleNamespace(content=next(answers))

    monkeypatch.setattr(llm, "gated_invoke", fake)
    g = GraphStore(tmp_path / "g.db")
    gd.RUN.clear()
    n = gd.deepen_one(SimpleNamespace(outbox=tmp_path / "out", provider="openrouter"), {}, g,
                      {"job": "j1", "file": "paper.pdf"})
    assert n >= 1 and budgets == [gd.OUT_TOKENS * 3, gd.OUT_TOKENS * 6] and gd.RUN["retries"] == 1


def test_deepen_offers_the_cheaper_of_your_models_first(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from m2lab import eyes
    from m2lab import graph_deep as gd

    prices = {"big/pro": (2.0, 8.0), "small/flash": (0.1, 0.4)}
    monkeypatch.setattr(eyes, "model_price", lambda s, m: prices.get(m, (None, None)))
    monkeypatch.setattr(gd, "candidates", lambda *a, **k: [{"job": "j", "file": "p.pdf", "title": "P", "chars": 20000, "created": 1}])
    s = SimpleNamespace(state_dir=tmp_path, agent_enabled=True, model="big/pro", vision_model="small/flash",
                        provider="openrouter", outbox=tmp_path)
    p = gd.plan(s, None, None)
    assert p["model"] == "small/flash" and [m["id"] for m in p["models"]] == ["small/flash", "big/pro"]
    assert p["models"][0]["est_usd"] < p["models"][1]["est_usd"]
    assert gd.plan(s, None, None, model="big/pro")["model"] == "big/pro"
    monkeypatch.setattr("m2lab.models.list_models", lambda outbox: ([{"id": "other/model"}], "cache"))
    assert gd.plan(s, None, None, model="other/model")["model"] == "other/model"
    assert gd.plan(s, None, None, model="made/up")["model"] == "small/flash"  # only models Studio knows


def test_graph_never_draws_from_a_bad_position():
    """A position that is not a number once blanked the whole map (a tree layout with a loop in it)."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "client" / "static" / "studio" / "studio.js").read_text()
    assert "if (!Number.isFinite(n.x) || !Number.isFinite(n.y)) return;" in src
    assert 'fg.d3Force("finite", finite)' in src and ".dagNodeFilter((n) => !inLoop.has(n.id))" in src


def test_graph_search_suggests_and_asks():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "client" / "static" / "studio"
    src = (root / "studio.js").read_text()
    for bit in ('id="gsugg" role="listbox"', "function suggest()", "function pick(r)", "const isQuestion",
                'location.hash = `#/ask?q=${enc(r.q)}`', 'e.key === "/"', "g.select(r.n.id)"):
        assert bit in src, bit
    css = (root / "studio.css").read_text()
    assert ".g-search:focus-within" in css and ".g-sugg-r[aria-selected=\"true\"]" in css


def test_pages_grow_and_kinds_have_all_and_none():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "client" / "static" / "studio"
    src, css = (root / "studio.js").read_text(), (root / "studio.css").read_text()
    assert 'data-kinds="all"' in src and 'data-kinds="none"' in src and 'main.classList.add("is-wide")' in src
    assert "main.is-wide { max-width: none; }" in css
    # styles other features rely on must not be lost again in a rewrite
    for rule in (".pair-link {", ".pair-code svg", ".pair-phones li", ".g-search:focus-within", ".g-chips-all"):
        assert rule in css, rule


def test_recipes_page_is_friendly():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "client" / "static" / "studio" / "studio.js").read_text()
    for bit in ('class="card rc-hero" id="draft-form"', "function patternWords", 'class="rc-flow"', 'class="rc-tl"',
                'class="rc-who"', "Uses your AI model", '/rerun`, { method: "POST", body: { recipe_id: recipe.id } }',
                "Advanced: which files use it"):
        assert bit in src, bit
