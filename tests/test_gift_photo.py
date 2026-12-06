"""A gift loaf's photo, published beside its page on Netlify.

Netlify is a fake here (`gift_photo.http` replaced): nothing in the suite
reaches the network."""

from __future__ import annotations

import hashlib
import io
import json
from datetime import timedelta

import pytest
from PIL import Image

from app.models.base import utcnow
from app.models.enums import PhotoOwner
from app.models.gift_photo import GiftPhoto
from app.services import backup, gift, gift_photo, jar_ident, settings_store
from app.services import bakes as bake_service
from app.services import photos as photo_service
from tests.test_bake_routes import seed_recipe

TOKEN = "nfp_test_token_never_shown"
BLANK = "04a1b2c3d4e5f6"


@pytest.fixture(autouse=True)
def _fresh():
    jar_ident.reader.reset()
    gift.writer.reset()
    yield
    jar_ident.reader.reset()
    gift.writer.reset()


class FakeNetlify:
    """The four calls the publisher makes, answered as Netlify does."""

    def __init__(self, fail: str | None = None) -> None:
        self.site = {"/index.html": "a" * 40, "/loaf/index.html": "b" * 40}
        self.calls: list[tuple[str, str]] = []
        self.deployed: dict[str, str] | None = None
        self.uploaded: dict[str, bytes] = {}
        self.tokens: set[str] = set()
        self.fail = fail

    def __call__(self, method, path, token, body=None, ctype="application/json"):
        self.calls.append((method, path))
        self.tokens.add(token)
        if self.fail and self.fail in path:
            raise gift_photo.PublishError("Netlify answered 500")
        if method == "GET" and path.endswith("/files"):
            return json.dumps([{"path": p, "sha": s} for p, s in self.site.items()]).encode()
        if method == "POST" and path.endswith("/deploys"):
            self.deployed = json.loads(body)["files"]
            required = [s for p, s in self.deployed.items() if p not in self.site]
            return json.dumps({"id": "dep1", "state": "uploading", "required": required}).encode()
        if method == "PUT":
            self.uploaded[path.split("/files", 1)[1]] = body
            return b"{}"
        if method == "GET" and path.endswith("/deploys/dep1"):
            return json.dumps({"id": "dep1", "state": "ready"}).encode()
        raise AssertionError(f"unexpected {method} {path}")


def a_photo(width=3000, height=2000) -> bytes:
    img = Image.new("RGB", (width, height), (180, 120, 60))
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"  # Make
    exif[0x9003] = "2026:12:05 18:00:00"  # DateTimeOriginal
    out = io.BytesIO()
    img.save(out, "JPEG", exif=exif.tobytes())
    return out.getvalue()


@pytest.fixture
def bake(session):
    recipe = seed_recipe(session)
    bake = bake_service.start_bake(session, recipe.latest_version)
    bake_service.finish_bake(session, bake, utcnow() - timedelta(hours=1))
    session.commit()
    return bake


@pytest.fixture
def with_photo(session, bake):
    photo_service.attach(session, owner_type=PhotoOwner.BAKE, owner_id=bake.id, data=a_photo())
    session.commit()
    return bake


@pytest.fixture
def switched_on(session, monkeypatch):
    settings_store.set_setting(session, gift_photo.SETTING, "1")
    settings_store.set_setting(session, gift_photo.TOKEN_KEY, TOKEN)
    session.commit()
    fake = FakeNetlify()
    monkeypatch.setattr(gift_photo, "http", fake)
    monkeypatch.setattr(gift_photo.time, "sleep", lambda s: None)
    return fake


class TestWhatGoesUp:
    def test_smaller_and_without_the_camera_details(self, session, with_photo):
        photo = gift_photo.photo_for(session, with_photo)
        data = gift_photo.shrink(photo_service.absolute(photo.path))
        img = Image.open(io.BytesIO(data))
        assert img.format == "JPEG" and max(img.size) <= gift_photo.LONG_SIDE
        assert not img.getexif()

    def test_published_once_with_every_file_already_there_kept(self, session, with_photo, switched_on):
        name = gift_photo.publish(session, with_photo)
        session.commit()
        assert gift_photo.NAME.match(name)
        path = f"/loaf/p/{name}.jpg"
        assert switched_on.deployed == {**switched_on.site, path: hashlib.sha1(switched_on.uploaded[path]).hexdigest()}
        assert list(switched_on.uploaded) == [path]  # only the new file is sent
        assert switched_on.tokens == {TOKEN}
        row = session.query(GiftPhoto).one()
        assert row.bake_id == with_photo.id and row.name == name
        # Again: the same name, and Netlify is not asked.
        switched_on.calls.clear()
        assert gift_photo.publish(session, with_photo) == name
        assert switched_on.calls == []

    def test_off_by_default_and_nothing_without_a_photo(self, session, bake, monkeypatch):
        monkeypatch.setattr(gift_photo, "http", lambda *a, **k: pytest.fail("Netlify was asked"))
        assert not gift_photo.enabled(session)
        assert gift_photo.publish(session, bake) is None
        settings_store.set_setting(session, gift_photo.SETTING, "1")
        assert gift_photo.publish(session, bake) is None  # switched on, but no photo

    def test_no_token_is_said_plainly(self, session, with_photo, monkeypatch):
        settings_store.set_setting(session, gift_photo.SETTING, "1")
        monkeypatch.delenv("NETLIFY_AUTH_TOKEN", raising=False)
        monkeypatch.setattr(gift_photo, "_cli_token", lambda: None)
        with pytest.raises(gift_photo.PublishError, match="no Netlify token"):
            gift_photo.publish(session, with_photo)


class TestTheLink:
    def test_the_photo_is_in_the_link_and_never_cut(self):
        long = "A very long loaf name " * 10
        flours = [(f"Flour number {i}", 10) for i in range(10)]
        link = gift.loaf_link(long, None, flours, photo="Xb3k9QmT2vLa")
        assert "p=Xb3k9QmT2vLa" in link
        assert len(link.encode()) - len("https://") <= gift.MAX_AFTER_SCHEME

    def test_the_page_shows_only_a_name_of_our_shape(self):
        from tests.test_gift import SITE

        page = SITE.read_text()
        assert "/^[A-Za-z0-9_-]{8,32}$/" in page and '"p/" + p + ".jpg"' in page


class TestWritingOne:
    def test_the_sticker_carries_the_photo(self, client, session, with_photo, switched_on):
        client.post(f"/bakes/{with_photo.id}/sticker")
        job = gift.writer.job(with_photo.id)
        name = session.query(GiftPhoto).one().name
        assert f"p={name}" in job.link and job.note is None

    def test_netlify_failing_never_stops_the_sticker(self, client, session, with_photo, switched_on):
        switched_on.fail = "/deploys"
        page = client.post(f"/bakes/{with_photo.id}/sticker", headers={"HX-Request": "true"}).text
        job = gift.writer.job(with_photo.id)
        assert job.state == gift.WAITING and "p=" not in job.link
        assert "The photo was not published: Netlify answered 500" in page
        assert session.query(GiftPhoto).count() == 0


class TestTheToken:
    def test_never_on_the_page_and_never_in_a_backup(self, client, session):
        client.post("/settings/gift", data={"gift_photos": "1", "token": TOKEN})
        assert settings_store.get_setting(session, gift_photo.TOKEN_KEY) == TOKEN
        assert TOKEN not in client.get("/settings").text
        assert "netlify_token" in backup.SECRET_SETTINGS

    def test_a_blank_box_keeps_it_and_the_tick_box_forgets_it(self, client, session):
        client.post("/settings/gift", data={"gift_photos": "1", "token": TOKEN})
        client.post("/settings/gift", data={"gift_photos": "1", "token": ""})
        assert settings_store.get_setting(session, gift_photo.TOKEN_KEY) == TOKEN
        client.post("/settings/gift", data={"clear_token": "1"})
        assert settings_store.get_setting(session, gift_photo.TOKEN_KEY) == ""
        assert not gift_photo.enabled(session)

    def test_an_error_never_carries_it(self, session, with_photo, monkeypatch):
        settings_store.set_setting(session, gift_photo.SETTING, "1")
        settings_store.set_setting(session, gift_photo.TOKEN_KEY, TOKEN)

        def refuse(*a, **k):
            raise gift_photo.PublishError("Netlify refused the token (401)")

        monkeypatch.setattr(gift_photo, "http", refuse)
        with pytest.raises(gift_photo.PublishError) as caught:
            gift_photo.publish(session, with_photo)
        assert TOKEN not in str(caught.value)
