"""The spend ring in the menu: a circle for each thing that can cost money now, and no ring without any."""

from __future__ import annotations

import json

import pytest

OWN = {"month": "2026-12", "studio_spent": 1.2, "cap": 4, "cap_source": "studio", "stop_at_cap": True, "openrouter": None, "openrouter_note": "",
       "spent": 1.2, "spent_source": "studio", "provider": "openrouter", "pct": 30, "level": 0, "active": True, "others": []}
OTHER = {"id": "other", "name": "Other", "spent": 48, "cap": 90, "pct": 53.3, "level": 50, "renews": "5 January", "open": "other"}


@pytest.mark.parametrize("own, others, circles, words", [
    (True, [], 1, ["$1.20 of $4.00", "this month"]),
    (True, [OTHER], 2, ["OpenRouter", "$1.20", "Other", "$48"]),
    (False, [OTHER], 1, ["$48 of $90", "Other, approx."]),
    (False, [], 0, []),
])
def test_ring(open_page, own, others, circles, words):
    page = open_page("inbox", 1000)
    page.route("**/api/studio/spend", lambda r: r.fulfill(content_type="application/json", body=json.dumps({**OWN, "active": own, "others": others})))
    page.reload()
    page.wait_for_load_state("networkidle")
    link = page.locator("#spend-link")
    assert link.is_visible() is bool(circles)
    if not circles:
        return
    assert link.locator(".fill").count() == circles
    text = link.inner_text()
    assert all(w in text for w in words), text
    assert link.evaluate("(e) => [...e.querySelectorAll('span, b')].every((x) => x.scrollWidth <= x.clientWidth + 1 || getComputedStyle(x).display === 'inline')")
    box, switch = link.locator(":scope > span").bounding_box(), page.locator("[data-theme-flip]").bounding_box()
    assert box["x"] + box["width"] <= switch["x"] - 9  # clear of the line before the theme switch
    assert link.get_attribute("href") == ("#/settings?open=other" if others and not own else "#/settings?spend=1")
    if others:  # its own notice, once
        assert "half of your Other limit" in page.wait_for_selector("#toast.show").inner_text()
        page.reload()
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(900)
        assert not page.locator("#toast.show").count()
