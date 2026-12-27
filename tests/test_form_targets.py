"""Every button and form on the kvas and the cheese pages leads somewhere.

A page is read as the browser reads it: a target is resolved against the
page's own address, and has to be a route that takes that method.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import pytest
from jinja2 import meta, nodes
from starlette.routing import Match

from app.main import app
from app.models.brew import Brew
from app.models.cheese import Cheese
from app.services import bakeplan, cheese, cheese_recipes, kvas
from app.templates_env import templates


class Targets(HTMLParser):
    """(method, address) of every form, submit button and htmx call, and what
    the planner's form would send."""

    def __init__(self, page: str):
        super().__init__()
        self.found: list[tuple[str, str]] = []
        self.start: tuple[str, str] | None = None
        self.fields: dict[str, str] = {}
        self._in_plan, self._select = False, None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self._in_plan = a.get("id") == "plan-form"
            if "action" in a:
                self.found.append((a.get("method", "get").upper(), a["action"]))
        if "formaction" in a:
            one = (a.get("formmethod", "post").upper(), a["formaction"])
            self.found.append(one)
            if a.get("form") == "plan-form":
                self.start = one
        self.found += [(m.upper(), a[f"hx-{m}"]) for m in ("get", "post") if f"hx-{m}" in a]
        if not self._in_plan:
            return
        if tag == "input" and a.get("name") and (a.get("type") not in ("checkbox", "radio") or "checked" in a):
            self.fields[a["name"]] = a.get("value") or ""
        elif tag == "select":
            self._select = a.get("name")
        elif tag == "option" and self._select and ("selected" in a or self._select not in self.fields):
            self.fields[self._select] = a.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "form":
            self._in_plan = False
        elif tag == "select":
            self._select = None


#: Every route by itself: an included router only says that one of its own fits.
ROUTES = [
    route for one in app.routes for route in (one.original_router.routes if hasattr(one, "original_router") else [one])
]


def leads_somewhere(method: str, address: str) -> bool:
    for route in ROUTES:
        match, scope = route.matches({"type": "http", "method": method, "path": address, "root_path": "", "headers": []})
        if match is Match.FULL:
            ids = {k: v for k, v in scope.get("path_params", {}).items() if k.endswith("_id") and k != "hint_id"}
            return all(str(one).isdigit() for one in ids.values())
    return False


def dead_ends(client, address: str, *, seen_at: str | None = None) -> list[tuple[str, str]]:
    """`seen_at` is the page a partial is swapped into: its address stays."""
    reply = client.get(address)
    assert reply.status_code == 200, address
    found = Targets(reply.text).found
    assert found, address
    paths = [(method, urlsplit(urljoin(f"http://testserver{seen_at or address}", to)).path) for method, to in found]
    return [one for one in paths if not leads_somewhere(*one)]


def test_a_dead_end_is_told_from_a_way_on():
    assert leads_somewhere("POST", "/cheese/start") and leads_somewhere("POST", "/kvas/7/replan")
    assert not leads_somewhere("POST", "/cheese/settings/start")
    assert not leads_somewhere("POST", "/kvas/settings/replan")
    assert not leads_somewhere("GET", "/kvas/start")


@pytest.fixture
def recipe(session):
    cheese_recipes.seed(session)
    session.commit()
    return cheese_recipes.list_recipes(session)[0].id


@pytest.mark.parametrize(("page", "model", "kind"), [
    ("/kvas/new", Brew, None),
    ("/cheese/new", Cheese, "cheese"),
    ("/cheese/new?recipe={recipe}", Cheese, "cheese"),
    ("/cheese/new?kind=kefir", Cheese, "kefir"),
])
def test_start_on_a_freshly_opened_planner_starts_it(client, session, recipe, page, model, kind):
    page = page.format(recipe=recipe)
    read = Targets(client.get(page).text)
    method, to = read.start
    assert method == "POST"
    reply = client.post(urljoin(f"http://testserver{page}", to), data=read.fields, follow_redirects=False)
    assert reply.status_code == 303
    made = session.query(model).one()
    assert reply.headers["location"].endswith(f"/{made.id}") and made.stage_logs
    assert client.get(reply.headers["location"]).status_code == 200
    if kind:
        assert made.kind == kind
    if "recipe=" in page:
        assert made.recipe_version.recipe_id == recipe


@pytest.mark.parametrize("at", ["/kvas/new", "/cheese/new", "/cheese/new?recipe={recipe}", "/cheese/new?kind=kefir"])
def test_the_planners_lead_somewhere(client, recipe, at):
    at = at.format(recipe=recipe)
    path, _, query = at.partition("?")
    assert dead_ends(client, at) == []
    assert dead_ends(client, f"{path}/form?{query}", seen_at=at) == []
    assert dead_ends(client, f"{path}/steps?{query}", seen_at=at) == []


def _walked(session, service, mix):
    """The same batch at every step, and with every step done."""
    began = datetime.now(UTC) - timedelta(hours=1)
    batch = service.start_from_plan(session, mix, bakeplan.forward(service.specs(mix), began), now=began)
    for step in batch.stage_logs:
        step.actual_start = datetime.now(UTC)
        session.commit()
        yield batch
        step.actual_end = datetime.now(UTC)
    session.commit()
    yield batch


def test_a_brews_pages_lead_somewhere(client, session):
    mix = kvas.Mix(grist_per_l=144, sugar_per_l=50, culture_per_l=1, bread_g=700)
    for brew in _walked(session, kvas, mix):
        assert dead_ends(client, f"/kvas/{brew.id}") == []
    for other in _walked(session, kvas, mix):
        break
    client.post(f"/kvas/{other.id}/checks", data={"bread": "500"})
    client.post(f"/kvas/{other.id}/pour", data={"into": brew.id})
    for page in ("", "/result"):
        assert dead_ends(client, f"/kvas/{brew.id}{page}") == []
        assert dead_ends(client, f"/kvas/{other.id}{page}") == []
    client.post(f"/kvas/{brew.id}/finish", data={"status": "done"})
    assert dead_ends(client, f"/kvas/{brew.id}") == [] and dead_ends(client, "/kvas") == []


@pytest.mark.parametrize("kind", ["cheese", "kefir"])
def test_a_cheeses_pages_lead_somewhere(client, session, recipe, kind):
    mix = cheese.Mix(salt_pct=1.0) if kind == "cheese" else cheese.Mix(
        kind="kefir", culture="grains", culture_per_l=60.0, litres=1.0)
    batches = []
    for _ in range(2):
        for batch in _walked(session, cheese, mix):
            assert dead_ends(client, f"/cheese/{batch.id}") == []
        client.post(f"/cheese/{batch.id}/finish", data={"status": "done"})
        assert dead_ends(client, f"/cheese/{batch.id}") == []
        assert dead_ends(client, f"/cheese/{batch.id}/result") == []
        batches.append(batch.id)
    assert dead_ends(client, "/cheese/compare?a={}&b={}".format(*batches)) == []
    assert dead_ends(client, "/cheese") == []
    for page in (f"/recipes/cheese/{recipe}", f"/recipes/cheese/{recipe}/edit", "/recipes/cheese/new"):
        assert dead_ends(client, page) == []


def test_no_page_reads_a_name_the_frame_around_it_sets():
    """`base.html` sets names of its own for the header, and a page's block
    sees those over what its route passed. That is how the planners' Start
    came to post to "settings/start"."""
    env = templates.env

    def tree(name: str) -> nodes.Template:
        return env.parse(env.loader.get_source(env, name)[0])

    def names(target: nodes.Node) -> set[str]:
        return {one.name for one in ([target] if isinstance(target, nodes.Name) else target.find_all(nodes.Name))}

    taken = {
        name
        for one in tree("base.html").find_all((nodes.Assign, nodes.AssignBlock))
        for name in names(one.target)
    }
    assert "here" in taken
    clashes = {
        name: both
        for name in env.list_templates()
        if name.endswith(".html") and name != "base.html"
        and (both := meta.find_undeclared_variables(tree(name)) & taken)
    }
    assert clashes == {}
