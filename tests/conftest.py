"""Test setup.

The data dir is redirected to a temp directory *before* anything under `app`
is imported, so no test can ever touch the real ./data.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

_TMP_DATA_DIR = Path(tempfile.mkdtemp(prefix="zakvaska-tests-"))
os.environ["ZAKVASKA_DATA_DIR"] = str(_TMP_DATA_DIR)
os.environ.setdefault("ZAKVASKA_TZ", "America/New_York")
# No background ticking in tests: every test drives reconcile itself, so
# timing is explicit rather than a race with a real clock.
os.environ["ZAKVASKA_SCHEDULER"] = "0"
# The schema here comes from the models (create_all), not from migrations,
# so there is nothing for the startup runner to do and no version to read.
# tests/test_migrate_on_start.py starts the app for real, in a subprocess.
os.environ["ZAKVASKA_MIGRATE"] = "0"
# This computer only, whatever a developer's .env says: with the app answering
# the network it would also announce itself there (app/lan.py).
os.environ["ZAKVASKA_HOST"] = "127.0.0.1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import get_engine, get_sessionmaker, reset_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema():
    assert get_settings().data_dir == _TMP_DATA_DIR, "tests must not use ./data"
    get_settings().ensure_dirs()
    Base.metadata.create_all(get_engine())
    yield
    reset_engine()


@pytest.fixture(autouse=True)
def _clean_data(_schema):
    """Every test starts from an empty data dir: no rows, no photo files."""
    engine = get_engine()
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    photos = get_settings().photos_dir
    if photos.is_dir():
        shutil.rmtree(photos)
    photos.mkdir(parents=True, exist_ok=True)
    yield


@pytest.fixture(autouse=True)
def _no_node_left_over():
    """No test inherits another's nodes: a reader one test left "absent"
    would have every later page saying the reader is not answering."""
    yield
    from app.services import jar_ident, node_lines

    node_lines.registry.reset()
    jar_ident.reader.reset()


@pytest.fixture(autouse=True)
def _no_mdns_tools(monkeypatch):
    """No test starts dns-sd or avahi: the advert is a stand-in everywhere."""
    from app import lan

    monkeypatch.setattr(lan, "spawn_advert", lambda command: None)
    # Nor asks the network who is called zakvaska.local, nor reads this
    # machine's real address into a page.
    monkeypatch.setattr(lan, "name_taken", lambda name, ip: False)
    monkeypatch.setattr(lan, "lan_ip", lambda: "192.168.50.2")
    yield


@pytest.fixture(autouse=True)
def _no_barcode_lookups(monkeypatch):
    """No test asks a barcode service anything: the network is a stand-in
    that says so. tests/test_barcodes.py puts its own in its place."""
    from app.services import barcode_lookup

    def unreachable(url, headers, timeout):
        raise OSError("the suite does not reach the network")

    monkeypatch.setattr(barcode_lookup, "http_get", unreachable)
    barcode_lookup.forget()
    yield


@pytest.fixture(autouse=True)
def _no_model_providers(monkeypatch):
    """No test asks a model provider anything, and a reply is worked out
    in line rather than on a thread. tests/test_assistant_panel.py puts
    scripted providers in place of the network."""
    from app.db import get_sessionmaker as sessions
    from app.services.assistant import chat, providers

    def unreachable(url, headers, body, timeout):
        raise providers.ProviderError("the suite does not reach the network", "network")

    def inline(chat_id):
        with sessions()() as s:
            chat.reply(s, chat_id)

    from app.services.assistant import nudges

    def inline_line(alert_id):
        with sessions()() as s:
            nudges.write_line(s, alert_id)

    monkeypatch.setattr(providers, "http_post", unreachable)
    monkeypatch.setattr(chat, "spawn", inline)
    monkeypatch.setattr(nudges, "spawn", inline_line)
    from app.services import box

    monkeypatch.setattr(box, "spawn", lambda target: target())  # checking frames again, in line
    nudges.forget()
    yield


@pytest.fixture
def data_dir() -> Path:
    return _TMP_DATA_DIR


@pytest.fixture
def session() -> Iterator[Session]:
    with get_sessionmaker()() as s:
        yield s


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


@pytest.fixture
def frozen_now():
    """A fixed instant, so time-based assertions cannot flake."""
    from datetime import UTC, datetime

    return datetime(2026, 3, 15, 12, 0, tzinfo=UTC)
