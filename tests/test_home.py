def test_home_renders(client):
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "zakvaska" in response.text


def test_home_is_mobile_first(client):
    html = client.get("/").text

    assert 'name="viewport"' in html
    assert "width=device-width" in html


def test_home_has_no_jars_yet(client):
    assert "No jars yet" in client.get("/").text


def test_home_links_the_vendored_htmx_not_a_cdn(client):
    html = client.get("/").text

    assert "/static/js/htmx.min.js" in html
    for cdn in ("unpkg.com", "cdn.jsdelivr.net", "cdnjs.cloudflare.com"):
        assert cdn not in html


# --- The section in the header is the page's heading ----------------------


def test_a_section_page_has_no_visible_title_of_its_own(client):
    """The highlighted section says where you are, so a title under it only
    said it twice. The heading is still there for a screen reader."""
    for path, heading in (
        ("/", "Starter jars"), ("/recipes", "Recipes"), ("/bakes", "Bakes"),
    ):
        page = client.get(path).text
        assert f'<h1 class="sr-only">{heading}</h1>' in page, path
        assert page.count("<h1") == 1, path


def test_a_page_the_header_does_not_name_says_its_own_name(client):
    """Planning is reached from Bakes and equipment is a tab of Settings, so
    neither has a menu item to be its heading."""
    assert "<h1>Plan a bake</h1>" in client.get("/plan").text
    for path in ("/settings", "/equipment"):
        assert "<h1>Settings</h1>" in client.get(path).text, path


def test_the_header_has_five_sections_and_settings(client):
    """Jars, recipes, bakes, kvas, cheese: what the notebook is. Settings stands apart."""
    page = client.get("/").text
    nav = page.split('<nav class="sectionnav"')[1].split("</nav>")[0]

    assert [
        part.split('"')[0] for part in nav.split('href="')[1:]
    ] == ["/", "/recipes", "/bakes", "/kvas", "/cheese", "/settings"]
    assert nav.count('class="navlink') == 6
    assert 'class="navlink nav-settings' in nav


def test_each_section_explains_itself_in_its_tooltip(client):
    """What used to be the line under the title."""
    page = client.get("/").text
    for blurb in (
        "logged properly",
        "Baker&#39;s percentages, versioned",
        "how it turned out",
        "the bread maker's programs",
    ):
        assert blurb in page, blurb


def test_the_section_you_are_in_is_marked(client):
    for path, label in (
        ("/", "Jars"), ("/recipes", "Recipes"), ("/bakes", "Bakes"),
        ("/kvas", "Kvas"), ("/cheese", "Cheese"),
        # Planning is part of baking; equipment is part of settings.
        ("/plan", "Bakes"), ("/equipment", "Settings"), ("/settings", "Settings"),
    ):
        page = client.get(path).text
        marked = page.split(" is-here\"")[1].split("</a>")[0]
        assert 'aria-current="page"' in marked, path
        assert f"<span>{label}</span>" in marked, path
        assert page.count(" is-here\"") == 1, path


def test_the_header_is_set_in_one_typeface():
    """Two faces side by side in one bar is what this was changed to stop:
    the section you are in is bigger and bolder, never a different font."""
    import re
    from pathlib import Path

    css = re.sub(r"/\*.*?\*/", "", Path("app/static/css/app.css").read_text(), flags=re.S)

    def block(selector):
        found = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
        assert found, selector
        return found.group(1)

    assert "font-family: var(--display)" in block("\n.navlink")
    assert "font-family" not in block(".navlink.is-here")
    assert "font-family" not in block(".nav-settings.is-here")


def test_settings_and_equipment_are_tabs_of_one_another(client):
    for path, current in (
        ("/settings", "General"), ("/equipment", "Equipment"), ("/backup", "Backup"),
    ):
        page = client.get(path).text
        tabs = page.split('<nav class="tabs"')[1].split("</nav>")[0]
        for href in ("/settings", "/equipment", "/backup"):
            assert f'href="{href}"' in tabs, (path, href)
        on = tabs.split('class="tab is-current"')[1].split("</a>")[0]
        assert on.rstrip().endswith(current), path


def test_the_planner_is_a_button_on_the_bakes_page(client):
    page = client.get("/bakes").text
    top = page.split('class="bakes-top"')[1].split("</div>")[0]
    assert 'class="form card filters"' in top
    assert 'class="card plan-cta" href="/plan"' in page


# --- The kitchen clock ----------------------------------------------------


def _bake_underway(client, session, *, with_a_jar=True):
    from app.models.enums import JarOrigin
    from app.services import jars as jar_service
    from tests.test_bake_routes import seed_recipe, start

    if with_a_jar:
        jar_service.create_jar(session, name="Rye", origin=JarOrigin.HOMEMADE)
        session.commit()
    return start(client, seed_recipe(session))


def test_the_clock_is_always_up(client, session):
    from app.models.enums import JarOrigin
    from app.services import jars as jar_service

    assert "Nothing coming up" in client.get("/").text  # not even a jar

    jar_service.create_jar(session, name="Rye", origin=JarOrigin.HOMEMADE)
    session.commit()
    side = client.get("/").text.split('id="dash-now"')[1]

    assert side.index("kitchen-clock") < side.index('class="chalkboard"')


def test_a_loaf_underway_has_a_line_by_the_clock(client, session):
    """With no jars too: a yeasted loaf has no starter behind it."""
    bake_id = _bake_underway(client, session, with_a_jar=False)

    page = client.get("/").text
    clock = page.split('kitchen-clock"')[1].split("</section>")[0]
    assert f'<a href="/bakes/{bake_id}">' in clock

    client.post(f"/bakes/{bake_id}/finish", data={"status": "done"})
    assert f'<a href="/bakes/{bake_id}">' not in client.get("/").text.split('kitchen-clock"')[1].split("</section>")[0]


def test_the_clock_refreshes_with_the_rest_of_right_now(client, session):
    """Its hands are worked out by the server, so it has to be inside the
    region that asks the server again. The timer's form must not be: a
    refresh would take it away half filled in."""
    _bake_underway(client, session)

    page = client.get("/").text
    region = page.split('id="dash-now"')[1].split('<div class="dash-charts"')[0]

    assert 'hx-select="#dash-now"' in page
    assert "kitchen-clock" in region
    assert 'id="timer-form"' not in region and 'id="timer-form"' in page


def test_the_sections_stand_centre_in_one_group():
    """Wider than a phone the header is the five sections between two equal
    tracks, which is what keeps the group in the middle, always in order."""
    from pathlib import Path

    css = (
        Path(__file__).resolve().parent.parent / "app/static/css/app.css"
    ).read_text(encoding="utf-8")
    assert "minmax(0, 1fr) repeat(5, auto) minmax(0, 1fr)" in css


def test_every_header_glyph_is_one_size():
    """The section you are in is told by its name and its bar; a glyph that
    grew with it made the row look uneven (Scott, 2026-12-25)."""
    import re
    from pathlib import Path

    css = (
        Path(__file__).resolve().parent.parent / "app/static/css/app.css"
    ).read_text(encoding="utf-8")
    assert re.findall(r"\.nav-icon \{[^}]*width: (\d+)px", css) == ["24"]


def test_nav_links_keep_their_order_in_the_page(client):
    for path in ("/", "/recipes", "/bakes", "/kvas", "/cheese", "/settings"):
        nav = client.get(path).text.split('<nav class="sectionnav"')[1].split("</nav>")[0]
        order = [nav.index(f"<span>{label}</span>")
                 for label in ("Jars", "Recipes", "Bakes", "Kvas", "Cheese", "Settings")]
        assert order == sorted(order), path


def test_a_jar_is_edited_from_the_jar_itself_not_the_header(client):
    """Settings has the far end of the header to itself. The way to a jar's
    edit page is the jar: a link around the drawing, with a pencil and a
    caption that the stylesheet shows when it is pointed at."""
    made = client.post(
        "/jars/new",
        data={"name": "Old Rye", "origin": "homemade", "state": "active"},
        follow_redirects=False,
    )
    jar_url = made.headers["location"]
    page = client.get(jar_url).text

    header = page.split('<header class="topbar">')[1].split("</header>")[0]
    assert "/edit" not in header

    link = page.split('<a class="jar-edit"')[1].split("</a>")[0]
    assert f'href="{jar_url}/edit"' in link
    assert 'aria-label="Edit Old Rye"' in link
    assert 'data-tip="Edit this jar"' in link
    assert "jar-edit-pencil" in link and "<svg" in link


def test_settings_is_an_icon_that_names_itself_when_pointed_at():
    from pathlib import Path

    css = (
        Path(__file__).resolve().parent.parent / "app/static/css/app.css"
    ).read_text(encoding="utf-8")
    assert ".nav-settings > span {\n    max-width: 0;" in css
    assert ".nav-settings:focus-visible > span { max-width: 6rem; opacity: 1; }" in css


def test_the_chalkboard_says_right_meow(client):
    """Not a typo. Leave it."""
    client.post(
        "/jars/new", data={"name": "Old Rye", "origin": "homemade", "state": "active"}
    )
    page = client.get("/").text
    board = page.split('<aside class="chalkboard"')[1].split("</aside>")[0]
    assert '<h2 class="section-title">Right meow</h2>' in board
    assert 'aria-label="Right now"' in page


def test_the_whole_clock_sets_a_timer_when_no_task_is_under_way(client):
    clock = client.get("/").text.split('class="card kitchen-clock"')[1].split("</section>")[0]
    assert 'class="clock-open" type="button" popovertarget="timer-form"' in clock
    assert "</button>" in clock and clock.count("popovertarget") == 1
