"""The Inbox asks for its list every few seconds. The pictures on it must not be drawn, or fetched, again each time."""

import json


def _watch(page):
    """Mark every row and picture on the page, and count the pictures that are fetched from now on."""
    page.wait_for_function("() => { const p = [...document.querySelectorAll('.rj-thumb img')].filter((i) => i.getBoundingClientRect().top < innerHeight); return p.length && p.every((i) => i.complete && i.naturalWidth); }")
    page.evaluate("() => document.querySelectorAll('.rj, .rj-thumb img').forEach((e) => { e.dataset.same = 1; })")
    fetched = []
    page.on("request", lambda r: r.resource_type == "image" and "/files/" in r.url and fetched.append(r.url))
    return fetched


def _polls(page, n: int = 2):
    for _ in range(n):
        with page.expect_response(lambda r: r.url.endswith("/api/studio/jobs"), timeout=8_000):
            pass
    page.wait_for_timeout(300)


def test_pictures_stay_when_nothing_changed(open_page):
    page = open_page("inbox", 1440)
    fetched = _watch(page)
    _polls(page)
    assert page.locator(".rj:not([data-same])").count() == 0, "the rows were drawn again"
    assert page.locator(".rj-thumb img:not([data-same])").count() == 0
    assert not fetched


def test_pictures_stay_when_another_row_changes(open_page):
    page = open_page("inbox", 1440)
    fetched = _watch(page)

    def newer(route):
        jobs = route.fetch().json()
        jobs[0]["counts"] = {"critical": 77}
        route.fulfill(body=json.dumps(jobs), content_type="application/json")

    page.route("**/api/studio/jobs", newer)
    page.locator(".rj", has_text="77 critical").wait_for()
    assert page.locator(".rj:not([data-same])").count(), "the change is not on the page"
    assert page.locator(".rj-thumb img:not([data-same])").count() == 0, "a picture was replaced, so it blinks"
    assert not fetched
    page.unroute_all(behavior="ignoreErrors")


def test_a_button_that_asks_first_waits_for_the_answer(open_page):
    """"Dismiss it?" stays for its three and a half seconds, and comes back to "Dismiss" after that."""
    page = open_page("inbox", 1440)
    b = page.locator("[data-dismiss]").first
    _polls(page, 1)
    b.click()
    _polls(page, 1)
    assert b.inner_text() == "Dismiss it?"
    page.wait_for_timeout(1500)
    assert b.inner_text() == "Dismiss"


def test_a_dismiss_that_did_nothing_can_be_tried_again(open_page):
    page = open_page("inbox", 1440)
    page.route("**/decision", lambda r: r.fulfill(body="{}", content_type="application/json"))
    b = page.locator("[data-dismiss]").first
    b.click()
    b.click()
    page.wait_for_timeout(600)
    assert b.is_enabled() and b.inner_text() == "Dismiss"
