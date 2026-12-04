"""Where an https request out of the server gets its certificate authorities.

The frozen desktop server has none in Python's own place (that place is on
the build machine), so every ntfy push failed with CERTIFICATE_VERIFY_FAILED.
`app/services/tls.py` falls back to the system's bundle. Nothing here
touches the network: `urlopen` is replaced where a request would be made.
"""

from __future__ import annotations

import io
import os
import ssl
import subprocess
import sys
from pathlib import Path

import pytest

from app.services import barcode_lookup, push, tls

ROOT = Path(__file__).resolve().parent.parent
#: The real one, taken before conftest swaps it for each test.
_LOOKUP_GET = barcode_lookup.http_get

#: A certificate authority made for these tests and nothing else. Its key
#: was thrown away; it only has to load and count as a CA.
TEST_CA = """\
-----BEGIN CERTIFICATE-----
MIIBbTCCARKgAwIBAgIURcZQkjPN8Uoqq0F8Kkh5nq4HTp4wCgYIKoZIzj0EAwIw
GzEZMBcGA1UEAwwQemFrdmFza2EtdGVzdC1jYTAgFw0yNjEyMDQyMTA5MzhaGA8y
MTI2MTExMDIxMDkzOFowGzEZMBcGA1UEAwwQemFrdmFza2EtdGVzdC1jYTBZMBMG
ByqGSM49AgEGCCqGSM49AwEHA0IABMNU3LRv4L/VxwgYICpkWArwvPNOxph7Anjr
zdGgaK6T1qqu07s3s3tEZJS4jBo07e9xSc3odbVYM1ZTILQ3LuKjMjAwMB0GA1Ud
DgQWBBSSoGqDZAhbry7F2Fwzj10+zC7kSTAPBgNVHRMBAf8EBTADAQH/MAoGCCqG
SM49BAMCA0kAMEYCIQD/kqHAYAFwO8J7uJRZtNtv84sfqsJhUGI2vR2/NAAEVAIh
AINAleUhB04ryHlrZVhJXTmu9L26wVxKokGr4Ym2bGFr
-----END CERTIFICATE-----
"""


@pytest.fixture
def frozen(monkeypatch):
    """Python's default as the frozen server sees it: no authorities at all."""
    monkeypatch.setattr(
        tls.ssl, "create_default_context",
        lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
    )


@pytest.fixture
def bundle(tmp_path) -> str:
    path = tmp_path / "cert.pem"
    path.write_text(TEST_CA, encoding="ascii")
    return str(path)


class TestRoots:
    def test_the_default_is_kept_when_it_has_authorities(self, monkeypatch, bundle):
        def default():
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_verify_locations(cafile=bundle)
            return context

        monkeypatch.setattr(tls.ssl, "create_default_context", default)
        found = tls.build(bundles=())
        assert (found.count, found.source) == (1, "default")

    def test_an_empty_default_falls_back_to_the_system_bundle(
        self, frozen, bundle, tmp_path
    ):
        garbage = tmp_path / "garbage.pem"
        garbage.write_text("not a certificate", encoding="ascii")
        found = tls.build(bundles=(str(tmp_path / "missing.pem"), str(garbage), bundle))
        assert (found.count, found.source) == (1, bundle)
        assert found.context.verify_mode == ssl.CERT_REQUIRED
        assert found.context.check_hostname

    def test_nothing_anywhere_says_so(self, frozen, tmp_path):
        found = tls.build(bundles=(str(tmp_path / "missing.pem"),))
        assert (found.count, found.source) == (0, "")

    def test_every_system_bundle_path_is_absolute(self):
        assert all(os.path.isabs(p) for p in tls.SYSTEM_BUNDLES)

    def test_a_failure_to_build_leaves_urllibs_default(self, monkeypatch):
        def broken():
            raise RuntimeError("boom")

        monkeypatch.setattr(tls, "roots", broken)
        assert tls.context() is None


class _Answer(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def urlopen(monkeypatch):
    seen: list[dict] = []

    def fake(request, timeout=None, context=None):
        seen.append({"url": request.full_url, "context": context})
        return _Answer(b"{}")

    monkeypatch.setattr(push.urllib.request, "urlopen", fake)
    return seen


class TestRequestsUseIt:
    """The context a request is made with is the one built here, and in a
    frozen server that is the system's bundle."""

    @pytest.fixture(autouse=True)
    def _fresh(self, frozen, bundle, monkeypatch):
        monkeypatch.setattr(tls, "SYSTEM_BUNDLES", (bundle,))
        tls.roots.cache_clear()
        yield
        tls.roots.cache_clear()

    def test_push(self, urlopen, bundle):
        push.http_post("https://ntfy.example/t", {}, b"hi", 5)
        assert urlopen[0]["context"] is tls.roots().context
        assert tls.roots().source == bundle
        assert urlopen[0]["context"].cert_store_stats()["x509_ca"] == 1

    def test_barcode_lookup(self, urlopen):
        _LOOKUP_GET("https://world.openfoodfacts.org/x", {}, 5)
        assert urlopen[0]["context"] is tls.roots().context


@pytest.mark.skipif(
    sys.platform != "win32" and not any(map(os.path.isfile, tls.SYSTEM_BUNDLES)),
    reason="this system keeps no CA bundle where Zakvaska looks",
)
def test_the_server_checks_itself_with_pythons_own_place_blanked(tmp_path):
    """What build_server.py asks of the frozen server, asked of the source."""
    nowhere = str(tmp_path / "nowhere")
    env = {**os.environ, "SSL_CERT_FILE": nowhere, "SSL_CERT_DIR": nowhere,
           "PYTHONPATH": str(ROOT)}
    said = subprocess.run(
        [sys.executable, str(ROOT / "desktop/server.py"), "--tls-check"],
        env=env, capture_output=True, text=True, timeout=60,
    )
    assert said.returncode == 0, said.stdout + said.stderr
    assert "certificate authorities from" in said.stdout
