"""A gift loaf's photo, published beside the page its sticker opens.

Off by default (`gift_photos`). Switched on, writing a gift sticker for a
bake that has a photo first publishes that photo to the loaf page's Netlify
site, as `loaf/p/<name>.jpg`, and the sticker's link carries the name
(`p=`, `services/gift.py`). The page shows it above the flours.

- **What goes up** is the bake's newest photo, made smaller (at most
  `LONG_SIDE` px) and written again as a plain JPEG, which leaves its EXIF
  behind: no camera, no time, no place. Nothing else about the bake does.
- **The name** is twelve random URL-safe characters (`secrets`). It is never
  listed anywhere; anyone with a sticker's link can see that one photo, and
  nobody can find the others. A photo is published once: writing another
  sticker for it reuses the name (`GiftPhoto`).
- **This is one of the few times the server calls out**, and only when a
  person presses "Write gift sticker" with this switched on: to
  api.netlify.com, with the token, and nowhere else. A failure never stops
  the sticker: it is written without the photo and the page says why.
- **The token** is the `netlify_token` setting, else `NETLIFY_AUTH_TOKEN`,
  else this computer's Netlify CLI login. It is never logged, rendered,
  exported (`SECRET_SETTINGS`) or carried in an error.

Netlify publishes a whole site at once, so the photo goes up as a new deploy
of every file already there plus this one (Netlify's file digests: only the
new file is actually sent). `scripts/deploy_loaf_site.py` does the same, so
publishing the page never takes the photos down.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.bake import Bake
from app.models.enums import PhotoOwner
from app.models.gift_photo import GiftPhoto
from app.models.photo import Photo
from app.services import photos as photo_service
from app.services import settings_store, tls

SETTING = "gift_photos"
TOKEN_KEY = "netlify_token"
#: The loaf page's site (`zakvaska-loaf`), as in scripts/deploy_loaf_site.py.
SITE_ID = "d87b9c34-43af-4d31-a7db-139521ae5c76"
API = "https://api.netlify.com/api/v1"
#: Where photos sit on the site, beside the loaf page.
FOLDER = "/loaf/p/"
LONG_SIDE = 1200
QUALITY = 82
TIMEOUT_S = 20.0
#: How long a deploy is waited for before it is called failed.
READY_S = 45.0
NAME = re.compile(r"^[A-Za-z0-9_-]{8,32}$")


class PublishError(Exception):
    """Not published, in words for the page. Never holds the token."""


def enabled(session: Session) -> bool:
    return settings_store.get_setting(session, SETTING) == "1"


def _cli_token() -> str | None:
    for path in (Path.home() / "Library/Preferences/netlify/config.json",
                 Path.home() / ".config/netlify/config.json"):
        try:
            config = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        user = config.get("users", {}).get(config.get("userId", ""), {})
        found = user.get("auth", {}).get("token")
        if isinstance(found, str) and found:
            return found
    return None


def token_source(session: Session) -> str | None:
    """Where the token would come from: "saved", "env", "cli", or None."""
    if settings_store.get_setting(session, TOKEN_KEY):
        return "saved"
    if os.environ.get("NETLIFY_AUTH_TOKEN"):
        return "env"
    if _cli_token():
        return "cli"
    return None


def _token(session: Session) -> str:
    found = (settings_store.get_setting(session, TOKEN_KEY) or os.environ.get("NETLIFY_AUTH_TOKEN")
             or _cli_token())
    if not found:
        raise PublishError("there is no Netlify token (Settings → Gift stickers)")
    return found


def http(method: str, path: str, token: str, body: bytes | None = None,
         ctype: str = "application/json") -> bytes:
    """The one function that touches the network. Tests replace it."""
    request = urllib.request.Request(
        API + path, data=body, method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": ctype, "User-Agent": "zakvaska"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S, context=tls.context()) as answer:  # noqa: S310
            return answer.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise PublishError(f"Netlify refused the token ({exc.code})") from None
        raise PublishError(f"Netlify answered {exc.code}") from None
    except (TimeoutError, urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise PublishError(f"Netlify could not be reached ({reason})") from None


def _json(method: str, path: str, token: str, payload: dict | None = None) -> object:
    raw = http(method, path, token, json.dumps(payload).encode() if payload is not None else None)
    try:
        return json.loads(raw or b"null")
    except ValueError:
        raise PublishError("Netlify's answer could not be read") from None


def photo_for(session: Session, bake: Bake) -> Photo | None:
    """The bake's newest photo, the one a sticker would show."""
    return session.scalars(
        select(Photo)
        .where(Photo.owner_type == PhotoOwner.BAKE, Photo.owner_id == bake.id)
        .order_by(Photo.taken_at.desc(), Photo.id.desc())
        .limit(1)
    ).first()


def published(session: Session, photo: Photo) -> GiftPhoto | None:
    return session.scalars(select(GiftPhoto).where(GiftPhoto.photo_id == photo.id).limit(1)).first()


def shrink(path: Path) -> bytes:
    """The photo as it goes up: upright, at most LONG_SIDE px, a fresh JPEG
    with no EXIF (so no time, camera or place)."""
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img)
        img = img.convert("RGB")
        img.thumbnail((LONG_SIDE, LONG_SIDE))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=QUALITY, optimize=True, progressive=True)
        return out.getvalue()


def _upload(token: str, name: str, data: bytes) -> None:
    path = f"{FOLDER}{name}.jpg"
    sha = hashlib.sha1(data).hexdigest()  # noqa: S324 - Netlify's file digest is SHA-1
    listed = _json("GET", f"/sites/{SITE_ID}/files", token)
    if not isinstance(listed, list):
        raise PublishError("Netlify's list of the site's files could not be read")
    files = {f["path"]: f["sha"] for f in listed if isinstance(f, dict) and f.get("path") and f.get("sha")}
    files[path] = sha
    deploy = _json("POST", f"/sites/{SITE_ID}/deploys", token, {"files": files})
    if not isinstance(deploy, dict) or not deploy.get("id"):
        raise PublishError("Netlify did not start a deploy")
    if sha in (deploy.get("required") or []):
        http("PUT", f"/deploys/{deploy['id']}/files{path}", token, data, "application/octet-stream")
    waited = 0.0
    while deploy.get("state") not in ("ready", "error"):
        if waited >= READY_S:
            raise PublishError("Netlify took too long to publish it")
        time.sleep(1.0)
        waited += 1.0
        answer = _json("GET", f"/deploys/{deploy['id']}", token)
        deploy = answer if isinstance(answer, dict) else {}
    if deploy.get("state") != "ready":
        raise PublishError("Netlify could not publish it")


def publish(session: Session, bake: Bake) -> str | None:
    """The bake's photo's name on the site, publishing it if it is not yet.
    None when it is switched off or the bake has no photo. Raises
    PublishError. The caller commits."""
    if not enabled(session):
        return None
    photo = photo_for(session, bake)
    if photo is None:
        return None
    done = published(session, photo)
    if done is not None:
        return done.name
    token = _token(session)
    try:
        data = shrink(photo_service.absolute(photo.path))
    except (OSError, ValueError, photo_service.PhotoError) as exc:
        raise PublishError(f"the photo could not be read ({exc.__class__.__name__})") from None
    name = secrets.token_urlsafe(9)
    _upload(token, name, data)
    session.add(GiftPhoto(bake_id=bake.id, photo_id=photo.id, name=name))
    session.flush()
    return name


def name_for(session: Session, bake: Bake) -> str | None:
    """The name already published for the bake's photo, without publishing."""
    photo = photo_for(session, bake)
    done = published(session, photo) if photo is not None else None
    return done.name if done is not None else None
