"""An extension can say something about a project, on its page and beside its chats. Without one there is no empty gap."""

from __future__ import annotations

import pytest

ADD = """(window.M2LabExt = window.M2LabExt || []).push((studio) => {
  studio.registerProject((box, p) => { box.textContent = `Note about ${p.name}, ${studio.modelName("x/y")}`; });
});"""


@pytest.fixture(scope="module")
def project(studio):
    return studio.api("/projects", {"name": "Bridge survey"})["id"]


@pytest.mark.parametrize("view, box", [("projects", "#pj-notes"), ("ask", "#ws-notes")])
def test_project_notes(open_page, project, view, box):
    page = open_page("inbox", 1000)
    page.evaluate("(p) => localStorage.setItem('m2lab.project', p)", project)
    url = page.url.split("#")[0] + f"#/{view}" + (f"/{project}" if view == "projects" else "")
    page.goto(url)
    page.reload()
    page.wait_for_selector(box, state="attached")
    assert not page.locator(box).is_visible()
    page.add_init_script(ADD)
    page.reload()
    page.wait_for_selector(box)
    assert page.locator(box).inner_text().strip() == "Note about Bridge survey, x/y"


OPTION = """(window.M2LabExt = window.M2LabExt || []).push((studio) => {
  studio.registerProjectOption("Mark it", "A hint", async (p) => { if (p.name === "Fails") throw new Error("No mark."); window.marked = p.name; });
});"""


def test_a_new_project_can_be_marked_before_anything_is_in_it(open_page, studio):
    page = open_page("projects", 1000)
    page.add_init_script(OPTION)
    page.reload()

    def make(name, tick):
        page.click("#pj-new")
        page.fill(".sheet input[type=text]", name)
        if tick:
            page.check(".sheet-tick input")
        page.click(".sheet [type=submit]")

    make("Plain", False)
    page.wait_for_selector("h1:text('Plain')")
    assert page.evaluate("window.marked") is None
    page.goto(page.url.split("#")[0] + "#/projects")
    make("Marked", True)
    page.wait_for_selector("h1:text('Marked')")
    assert page.evaluate("window.marked") == "Marked"
    page.goto(page.url.split("#")[0] + "#/projects")
    make("Fails", True)
    page.wait_for_selector("#toast.show:text('not created. No mark.')")
    assert "Fails" not in [p["name"] for p in studio.api("/projects")]
