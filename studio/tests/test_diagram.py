"""The README's agent diagram is drawn from the real compiled LangGraph and must stay in step with it."""
from pathlib import Path

from m2lab import diagram, recipes

README = Path(__file__).resolve().parents[2] / "README.md"


def test_compiled_order_follows_the_default_recipe(env):
    order = diagram.compiled_order()
    assert order[0] == "extract" and order[-1] == "finalize"
    assert order.index("agent") < order.index("review_gate") < order.index("export")


def test_recipe_without_approval_still_gets_the_gate(env):
    no_gate = next(t for t in recipes.TEMPLATES if not any(s["id"] == "approval" for s in t["steps"]))
    assert "review_gate" in diagram.compiled_order(no_gate)


def test_readme_diagram_is_up_to_date(env):
    assert diagram.block() in README.read_text(), "Run: cd studio && python -m m2lab.diagram"
