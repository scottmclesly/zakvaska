"""The jars pages in a real browser: nothing pushes the page sideways.

tests/test_layout_css.py checks stylesheet facts without a browser. This
file loads the pages in headless Chromium, because what makes a page wider
than its window is the layout as a whole, and only a browser does that.

Playwright is not one of the project's dependencies, so this skips where it
is not installed (or has no browser). To run it:

    pip install playwright && python -m playwright install chromium
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

import uvicorn  # noqa: E402

from app.db import get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.services import demo  # noqa: E402

PAGES = ["/", "/jars/1", "/jars/2"]
WIDTHS = [390, 1440]

#: How far past the last drawn mark a chart's scroller may run: the card's
#: own padding and the edge of a label, not hours of empty chart.
SCROLLER_SLACK_PX = 64


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("the test server did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser() -> Iterator[object]:
    with sync_api.sync_playwright() as p:
        try:
            chromium = p.chromium.launch()
        except Exception as exc:  # no browser downloaded
            pytest.skip(f"no Chromium for Playwright: {exc}")
        yield chromium
        chromium.close()


@pytest.fixture
def notebook():
    """Two jars with feedings, recipes and a loaf, through the services."""
    with get_sessionmaker()() as s:
        assert demo.load(s, datetime.now(UTC))
        s.commit()


#: Every element that scrolls sideways and is wider than its box, with how
#: far right its drawn content actually reaches.
_SCROLLERS = r"""
() => [...document.querySelectorAll('body *')].filter(el => {
  const x = getComputedStyle(el).overflowX;
  return (x === 'auto' || x === 'scroll') && el.getClientRects().length
      && el.scrollWidth > el.clientWidth + 1;
}).map(el => {
  const box = el.getBoundingClientRect();
  let reach = 0;
  for (const mark of el.querySelectorAll('text, rect, line, path, circle, img')) {
    if (!mark.getClientRects().length) continue;
    const r = mark.getBoundingClientRect();
    if (r.width || r.height) reach = Math.max(reach, r.right - box.left + el.scrollLeft);
  }
  return {name: el.className, scroll: el.scrollWidth, reach: Math.round(reach)};
})
"""


def _check(page) -> None:
    width = page.evaluate("[document.documentElement.scrollWidth, document.documentElement.clientWidth]")
    assert width[0] <= width[1], f"{page.url} is {width[0]}px wide in a {width[1]}px window"
    for scroller in page.evaluate(_SCROLLERS):
        assert scroller["scroll"] <= scroller["reach"] + SCROLLER_SLACK_PX, (
            f"{page.url}: {scroller['name']!r} scrolls to {scroller['scroll']}px "
            f"but its content ends at {scroller['reach']}px"
        )


@pytest.mark.parametrize("width", WIDTHS)
def test_the_jars_pages_never_scroll_sideways(base_url, browser, notebook, width):
    context = browser.new_context(viewport={"width": width, "height": 900})
    page = context.new_page()
    try:
        for path in PAGES:
            page.goto(base_url + path, wait_until="networkidle")
            _check(page)
            # Each chart opened to fill the window: it may pan, the page may not.
            for key in page.eval_on_selector_all("[data-chart]", "els => els.map(e => e.dataset.chart)"):
                page.click(f'[data-chart="{key}"] .chart-zoom')
                _check(page)
                page.keyboard.press("Escape")
    finally:
        context.close()


#: Every width between a phone held sideways and a laptop where the shelf
#: has its own column beside the list (the 1009-1100 band is where the old
#: window-sized jars pushed the empty slot off a shelf of three).
SHELF_WIDTHS = [390, 600, 768, 1009, 1048, 1280, 1440]


def test_three_jars_and_the_empty_slot_fit_without_scrolling(base_url, browser, notebook):
    from app.models.jar import JarOrigin
    from app.services import jars

    with get_sessionmaker()() as s:
        jars.create_jar(s, name="Third rye", origin=JarOrigin.HOMEMADE, flour_type="whole rye")
        s.commit()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        page.goto(base_url + "/", wait_until="networkidle")
        assert page.locator("section.shelf .shelf-slot").count() == 4  # three and the ghost
        for width in SHELF_WIDTHS:
            page.set_viewport_size({"width": width, "height": 900})
            scroll, client = page.evaluate(
                "(() => { const s = document.querySelector('section.shelf');"
                " return [s.scrollWidth, s.clientWidth]; })()"
            )
            assert scroll <= client, f"at {width}px the shelf scrolls: {scroll} in {client}"
    finally:
        context.close()


def test_the_enlarge_button_stays_beside_the_title_on_a_phone(base_url, browser, notebook):
    """On a jar's page "This jar's cycle" is long enough that, left in the
    flex row, the button wrapped to a line of its own under the title."""
    context = browser.new_context(viewport={"width": 375, "height": 812})
    page = context.new_page()
    try:
        page.goto(base_url + "/jars/1", wait_until="networkidle")
        title, button = page.evaluate(
            "(() => { const h = document.querySelector('[data-chart] .chart-head');"
            " const t = h.querySelector('.section-title').getBoundingClientRect();"
            " const b = h.querySelector('.chart-zoom').getBoundingClientRect();"
            " return [[t.top, t.bottom, t.right], [b.top, b.bottom, b.left]]; })()"
        )
        assert button[0] < title[1], "the button dropped below the title"
        assert button[2] >= title[2], "the button sits over the title"
    finally:
        context.close()
