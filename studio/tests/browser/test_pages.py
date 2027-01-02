"""Open every page the way people see it: on a phone, in a 1000 px window and on a desktop."""

from __future__ import annotations

import pytest

WIDTHS = {"phone": 390, "window": 1000, "desktop": 1440}
PAGES = {  # page: something that is only there once the page has loaded
    "inbox": ".rj",
    "scan": "h1",
    "projects": "h1",
    "ask": "textarea",
    "graph": "#main svg, #main canvas",
    "recipes": "h1",
    "settings": "h1",
}

# Names people gave their files, which may be any length: shortened on purpose, in full one click away.
NAMES = ".st-name h1, .st-sub > span, .st-files button, .rj-name, .job-title, .job-file, .pf-name, .pj-file strong, .ws-jname, .ws-chat span, .g-sugg-t, .cite, .src-q, .rc-desc, select"

CUT_OFF = """(names) => {
  const out = [], W = document.documentElement.clientWidth;
  const label = (e) => `${e.tagName.toLowerCase()}.${String(e.className.baseVal ?? e.className).trim().replace(/\\s+/g, ".")} "${(e.innerText || e.value || e.getAttribute("aria-label") || "").trim().slice(0, 60)}"`;
  if (document.documentElement.scrollWidth > W + 1) out.push(`the page scrolls sideways: ${document.documentElement.scrollWidth} px in ${W}`);
  // inside something that is meant to scroll or pan, being out of view is fine
  const scrolls = (e) => { for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) if (/auto|scroll/.test(getComputedStyle(p).overflowX) && p.scrollWidth > p.clientWidth + 1) return true; return false; };
  for (const e of document.querySelectorAll("body *")) {
    if (e.closest("svg, .sr-only, .skip, [hidden], [aria-hidden=true]") || !e.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
    const words = [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    if (!words && !e.matches("button, a, input, select, textarea, img")) continue;
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    if (r.width < 2 || r.height < 2 || scrolls(e)) continue;
    if (r.right > W + 1 || r.left < -1) out.push(`off the edge: ${label(e)}`);
    else if (words && !e.closest(names) && s.display !== "inline" && s.overflowX !== "visible" && !/auto|scroll/.test(s.overflowX)
             && (e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 3)) out.push(`cut off: ${label(e)}`);
  }
  return out;
}"""


def check(page, where: str):
    found = page.evaluate(CUT_OFF, NAMES)
    assert not found, f"{where}:\n" + "\n".join(found)


@pytest.mark.parametrize("width", WIDTHS.values(), ids=WIDTHS.keys())
@pytest.mark.parametrize("route", PAGES)
def test_page_opens_and_nothing_is_cut_off(open_page, route, width):
    page = open_page(route, width)
    page.wait_for_selector(PAGES[route])
    check(page, f"{route} at {width} px")


@pytest.mark.parametrize("width", WIDTHS.values(), ids=WIDTHS.keys())
def test_review_page_opens_and_nothing_is_cut_off(open_page, studio, width):
    page = open_page(f"job/{studio.job('AC-1042')['id']}", width)
    page.wait_for_selector("#approve")
    check(page, f"review at {width} px")


@pytest.mark.parametrize("width", WIDTHS.values(), ids=WIDTHS.keys())
def test_every_page_can_be_reached_from_the_menu(open_page, width):
    page = open_page("inbox", width)
    for name in ("Scan", "Projects", "Ask", "Graph", "Recipes", "Settings", "Inbox"):
        link = page.locator(".rail a:visible", has_text=name)
        if not link.count():
            page.click("#nav-more")
        link.first.click()
        page.wait_for_function("(n) => location.hash.startsWith('#/' + n)", arg=name.lower())


@pytest.mark.parametrize("width", [WIDTHS["phone"], WIDTHS["desktop"]], ids=["phone", "desktop"])
def test_approve_a_sample_file(open_page, studio, width):
    """The whole point of Studio: read a waiting file, approve it, and get the report."""
    skip = ("AC-1042", "forecast")  # one is for the review page test, the other takes minutes to compute
    job = next(j["id"] for j in studio.api("/jobs") if j["status"] == "needs_review" and not j["name"].startswith(skip))
    page = open_page("inbox", width)
    page.locator(f'a[href^="#/job/{job}"]').first.click()
    page.click("#approve")
    page.wait_for_selector("#approve", state="detached", timeout=30_000)
    page.locator("#main", has_text="Done").wait_for(timeout=30_000)
    page.wait_for_load_state("networkidle")
    check(page, f"finished file at {width} px")
    assert page.request.get(f"{studio.url}/api/studio/jobs/{job}/files/report.md").ok


@pytest.mark.parametrize("width", WIDTHS.values(), ids=WIDTHS.keys())
def test_missing_details_are_one_card(open_page, studio, width):
    job = studio.job("AC-1042")["id"]
    page = open_page(f"job/{job}", width)
    remarks = [{"id": f"A{i}", "severity": "major", "origin": "agent", "category": "missing_information", "title": t,
                "detail": "Why it matters.", "evidence": [], "recommendation": "", "gap": gap}
               for i, (t, gap) in enumerate([("Plate height is not dimensioned", True), ("The bore will close up", False),
                                             ("Parts list omits the material", True)], 1)]

    def add(route):
        r = route.fetch()
        body = r.json()
        body["result"]["findings"] = remarks + body["result"]["findings"]
        route.fulfill(response=r, json=body)

    page.route(f"**/api/studio/jobs/{job}", add)
    page.reload()
    group = page.locator(".st-gaps")
    group.locator("summary", has_text="2 remarks").wait_for()
    assert group.locator(".st-gaplist span:visible").all_inner_texts() == [remarks[0]["title"], remarks[2]["title"]]
    check(page, f"missing details at {width} px")
    group.locator("summary").click()
    group.locator("[data-verdict=dismiss]").first.click()  # one remark at a time, and the group stays open
    assert group.locator(".st-icard.is-dismiss").count() == 1 and group.locator(".st-icard:visible").count() == 2
    check(page, f"missing details, open, at {width} px")


def test_the_checks_notice_a_broken_page(open_page):
    """The checks above are only worth having if they fail when something is wrong."""
    page = open_page("inbox", 390)
    check(page, "before")
    page.evaluate("""() => {
      const add = (text, css) => { const p = document.createElement('p'); p.textContent = text; Object.assign(p.style, css); document.querySelector('#main').append(p); };
      add('Shortened with dots', { width: '60px', overflow: 'hidden', whiteSpace: 'nowrap', textOverflow: 'ellipsis' });
      add('Off to the side', { position: 'fixed', left: '360px', top: '100px', width: '200px' });
    }""")
    found = "\n".join(page.evaluate(CUT_OFF, NAMES))
    assert "cut off" in found and "off the edge" in found
