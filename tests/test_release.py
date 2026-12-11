"""The things a release depends on that nothing else would notice breaking."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import app

ROOT = Path(__file__).resolve().parent.parent


class TestVersion:
    """One version, written in three places; a release with two is a mess."""

    def test_desktop_app_matches(self):
        cargo = tomllib.loads(
            (ROOT / "desktop/src-tauri/Cargo.toml").read_text(encoding="utf-8")
        )
        assert cargo["package"]["version"] == app.__version__

    def test_cargo_lock_matches(self):
        lock = tomllib.loads(
            (ROOT / "desktop/src-tauri/Cargo.lock").read_text(encoding="utf-8")
        )
        ours = next(p for p in lock["package"] if p["name"] == "zakvaska-desktop")
        assert ours["version"] == app.__version__

    def test_changelog_leads_with_it(self):
        text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        newest = re.search(r"^## \[([^\]]+)\]", text, flags=re.MULTILINE)
        assert newest and newest.group(1) == app.__version__

    def test_release_notes_come_out_of_the_changelog(self):
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts/release_notes.py"),
             f"v{app.__version__}"],
            capture_output=True, text=True,
        )
        assert done.returncode == 0, done.stderr
        assert "## [" not in done.stdout
        assert len(done.stdout.strip()) > 100

    def test_no_notes_stops_the_release(self):
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts/release_notes.py"), "0.0.0"],
            capture_output=True, text=True,
        )
        assert done.returncode == 1


class TestPackaging:
    def test_alembic_ini_is_plain_ascii(self):
        """configparser reads it in the system's encoding. On Windows, and in
        the frozen desktop server, that is not UTF-8, and one typographic
        dash in a comment stops the app starting."""
        (ROOT / "alembic.ini").read_bytes().decode("ascii")

    def test_the_image_carries_no_test_tools(self):
        runtime = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        assert "pytest" not in runtime
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        assert "requirements-dev" not in dockerfile

    def test_compose_needs_no_editing(self):
        """Every ${VARIABLE} in the compose file has a default."""
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        for variable in re.findall(r"\$\{([^}]+)\}", compose):
            assert ":-" in variable, variable
        assert "restart: unless-stopped" in compose
        assert "healthcheck:" in compose

    def test_the_frozen_server_ships_what_the_app_reads_from_disk(self):
        spec = (ROOT / "desktop/zakvaska-server.spec").read_text(encoding="utf-8")
        for needed in ("alembic.ini", "migrations", "templates", "static", "tzdata"):
            assert needed in spec, needed

    def test_the_frozen_server_can_reach_a_node(self):
        spec = (ROOT / "desktop/zakvaska-server.spec").read_text(encoding="utf-8")
        for needed in ("firmware_bundle", '"serial"', "THIRD-PARTY-NOTICES.md"):
            assert needed in spec, needed

    def test_the_serial_tools_are_pinned_exactly(self):
        runtime = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        assert re.search(r"^pyserial==\d", runtime, flags=re.MULTILINE)
        assert re.search(r"^esptool==\d", runtime, flags=re.MULTILINE)

    def test_the_firmware_bundle_is_never_committed(self):
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
        assert "/app/firmware_bundle/" in ignored
        # ...and the image takes it with the rest of app/ when it is there.
        assert "!app/" in (ROOT / ".dockerignore").read_text(encoding="utf-8")


def _load(path: str):
    """A script that is not a package, loaded to be asked what it holds."""
    spec = importlib.util.spec_from_file_location(Path(path).stem, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestEsptoolStaysApart:
    """Zakvaska is MIT and esptool is GPL-2.0-or-later. It goes out with
    Zakvaska as a separate program, with its licence and its source, and is
    never made part of it. These hold the pieces of that to each other."""

    #: `import esptool`, `from esptool.x import y`, and the two ways of
    #: importing by name. The other names are the modules esptool installs.
    IMPORT = re.compile(
        r"""^\s*(?:import|from)\s+(?:esptool|espefuse|espsecure|esp_pylib)\b"""
        r"""|(?:import_module|__import__)\(\s*["'](?:esptool|espefuse|espsecure|esp_pylib)""",
        flags=re.MULTILINE,
    )

    def test_the_pattern_catches_an_import(self):
        for line in ("import esptool", "    from esptool.cmds import detect_chip",
                     "import esptool.targets as t", 'importlib.import_module("esptool")',
                     "x = __import__('espefuse')"):
            assert self.IMPORT.search(line), line
        for line in ('find_spec("esptool")', "# import esptool would be wrong",
                     '[sys.executable, "-m", "esptool"]', "import esptool_notices"):
            assert not self.IMPORT.search(line), line

    def test_nothing_in_the_app_imports_esptool(self):
        files = [*sorted((ROOT / "app").rglob("*.py")), ROOT / "desktop/server.py",
                 *sorted((ROOT / "migrations").rglob("*.py"))]
        assert len(files) > 50
        for path in files:
            found = self.IMPORT.search(path.read_text(encoding="utf-8"))
            assert not found, f"{path.relative_to(ROOT)} imports esptool: {found.group(0)!r}"

    def test_the_frozen_server_does_not_hold_it_or_stand_in_for_it(self):
        spec = (ROOT / "desktop/zakvaska-server.spec").read_text(encoding="utf-8")
        assert "*ESPTOOL_ONLY" in spec
        assert not re.search(r"collect_\w+\(\s*[\"']esp", spec)
        assert '"esptool"' not in spec and '"esp_pylib"' not in spec
        assert "--esptool" not in (ROOT / "desktop/server.py").read_text(encoding="utf-8")

    def test_what_the_server_must_not_hold_is_named(self):
        only = _load("desktop/build_server.py").ESPTOOL_ONLY
        for name in ("esptool", "espefuse", "espsecure", "esp_pylib", "rich"):
            assert name in only, name
        # The server needs these for itself: uvicorn, the nodes, pydantic,
        # and the MCP SDK behind /mcp (cryptography, through PyJWT).
        for name in ("click", "serial", "typing_extensions",
                     "cryptography", "cffi", "_cffi_backend", "pycparser"):
            assert name not in only, name

    def test_what_the_esptool_program_holds_has_a_notice(self):
        """build_server.py stops a build whose esptool program holds anything
        else, so this list is what goes out. Each must be in the notices."""
        holds = _load("desktop/build_server.py").ESPTOOL_HOLDS
        said = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8").lower()
        names = {"serial": "pyserial", "markdown_it": "markdown-it-py"}
        for module in holds - {"esptool"}:
            package = names.get(module, module.replace("_", "-"))
            assert f"| {package} |" in said, module
        spec = (ROOT / "desktop/esptool-tool.spec").read_text(encoding="utf-8")
        assert '"PIL", "websockets"' in spec

    def test_pythons_own_compiled_modules_need_no_notice_on_any_platform(self):
        """Windows puts them loose beside everything else, not in lib-dynload;
        that stopped the 1.12.1 Windows build with "_ssl" and the rest."""
        owner = _load("desktop/build_server.py").compiled_owner
        for own in ("_ssl.pyd", "select.pyd", "unicodedata.pyd", "_wmi.pyd",
                    "lib-dynload/_ssl.cpython-312-darwin.so"):
            assert owner(Path(own)) is None, own
        assert owner(Path("python312.dll")) is None
        # A library that came with a package is still that package's.
        assert owner(Path("yaml/_yaml.cp312-win_amd64.pyd")) == "yaml"
        assert owner(Path("charset_normalizer/md.cpython-312-darwin.so")) == "charset_normalizer"

    def test_it_is_a_program_of_its_own_and_the_app_ships_both(self):
        spec = (ROOT / "desktop/esptool-tool.spec").read_text(encoding="utf-8")
        assert '"__main__.py"' in spec and 'name="esptool"' in spec
        assert "collect_all" in spec and '"esp_pylib"' in spec
        assert "pathex" not in spec and "ROOT" not in spec  # nothing of ours goes in
        conf = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
        assert conf["bundle"]["resources"] == {
            "../dist/zakvaska-server/": "server/",
            "../dist/esptool/": "esptool/",
        }
        build = (ROOT / "desktop/build_server.py").read_text(encoding="utf-8")
        for needed in ("zakvaska-server.spec", "esptool-tool.spec", "esptool_notices.py",
                       "esptool_inside(server)"):
            assert needed in build, needed

    def test_the_source_that_ships_is_the_version_that_is_pinned(self):
        notices = _load("scripts/esptool_notices.py")
        runtime = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        pinned = re.search(r"^esptool==(\S+)$", runtime, flags=re.MULTILINE).group(1)
        assert notices.VERSION == pinned
        assert notices.SDIST == f"esptool-{pinned}.tar.gz"
        assert re.fullmatch(r"[0-9a-f]{64}", notices.SDIST_SHA256)
        said = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
        for needed in (notices.SDIST, notices.SDIST_SHA256, "GPL-2.0-or-later",
                       "Resources/esptool/", "/app/third-party/esptool/", "requirements.txt"):
            assert needed in said, needed

    def test_the_image_carries_the_notices_the_licence_and_the_source(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        assert "COPY LICENSE THIRD-PARTY-NOTICES.md" in dockerfile
        assert "python scripts/esptool_notices.py /app/third-party/esptool" in dockerfile
        ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        for needed in ("!LICENSE", "!THIRD-PARTY-NOTICES.md", "!scripts/esptool_notices.py",
                       "!scripts/licenses/"):
            assert needed in ignored, needed

    def test_a_source_archive_with_the_wrong_hash_is_refused(self, tmp_path, monkeypatch):
        notices = _load("scripts/esptool_notices.py")

        def pip(command, **_):
            dest = Path(command[command.index("--dest") + 1])
            (dest / notices.SDIST).write_bytes(b"not esptool")
            return subprocess.CompletedProcess(command, 0, "", "")

        monkeypatch.setattr(notices.subprocess, "run", pip)
        with pytest.raises(notices.NoticesError, match="not the file this build expects"):
            notices.fetch_sdist(tmp_path)
        assert list(tmp_path.iterdir()) == []

    def test_the_folder_holds_the_licence_the_source_and_every_dependency(
            self, tmp_path, monkeypatch):
        """Laid out for real from the packages installed here; only the
        download is stood in for, so nothing reaches the network."""
        notices = _load("scripts/esptool_notices.py")
        monkeypatch.setattr(notices, "fetch_sdist",
                            lambda dest: (dest / notices.SDIST).write_bytes(b"stand-in"))
        assert notices.lay_out(tmp_path) == []  # no package without a licence text
        licence = (tmp_path / "LICENSE").read_text(encoding="utf-8")
        assert "GNU GENERAL PUBLIC LICENSE" in licence and "Version 2" in licence
        assert (tmp_path / notices.SDIST).is_file()
        assert (tmp_path / "THIRD-PARTY-NOTICES.md").is_file()
        readme = (tmp_path / "README.txt").read_text(encoding="utf-8")
        folders = sorted(p.name for p in (tmp_path / "licenses").iterdir())
        assert any(name.startswith("pyserial-") for name in folders)
        assert any(name.startswith("cryptography-") for name in folders)
        for folder in folders:
            assert any((tmp_path / "licenses" / folder).iterdir()), folder
            assert f"licenses/{folder}/" in readme
        # ...and every one of them is named in the notices people read.
        said = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8").lower()
        for folder in folders:
            assert f"| {folder.rsplit('-', 1)[0]} |" in said, folder

    def test_about_leads_to_the_notices(self, client):
        assert 'href="/about/notices"' in client.get("/about").text
        page = client.get("/about/notices")
        assert page.status_code == 200
        notices = _load("scripts/esptool_notices.py")
        assert notices.SDIST in page.text and "GNU General Public License" in page.text


class TestUpdateCheck:
    def test_settings_offers_it_and_the_server_does_not_call_out(self, client):
        page = client.get("/settings").text
        assert "data-update-check" in page
        assert f'data-current="{app.__version__}"' in page
        assert "api.github.com/repos/scottmclesly/zakvaska/releases/latest" in page

    def test_about_points_there_and_no_longer_holds_it(self, client):
        page = client.get("/about").text
        assert "data-update-check" not in page
        assert 'href="/settings#updates"' in page

    def test_the_desktop_menu_opens_it_where_it_is(self):
        shell = (ROOT / "desktop/src-tauri/src/main.rs").read_text(encoding="utf-8")
        assert '"/settings?check-updates=1#updates"' in shell


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in server is a shell script")
class TestTheServerCanCheckCertificates:
    """build_server.py stops a build whose server holds no certificate
    authority it can find on a user's machine (every phone push failed)."""

    def _server(self, tmp_path, script: str) -> Path:
        build = _load("desktop/build_server.py")
        folder = tmp_path / "zakvaska-server"
        folder.mkdir()
        exe = build.program(folder)
        exe.write_text("#!/bin/sh\n" + script, encoding="ascii")
        exe.chmod(0o755)
        return folder

    def test_a_server_with_none_is_refused(self, tmp_path):
        server = self._server(
            tmp_path, 'echo "tls: 0 certificate authorities from nowhere"; exit 1\n'
        )
        ok, said = _load("desktop/build_server.py").tls_roots(server)
        assert not ok
        assert "0 certificate authorities" in said

    def test_pythons_own_place_is_blanked_for_the_check(self, tmp_path):
        server = self._server(tmp_path, (
            '[ "$1" = "--tls-check" ] || exit 2\n'
            '[ -e "$SSL_CERT_FILE" ] && exit 3\n'
            '[ -e "$SSL_CERT_DIR" ] && exit 4\n'
            'echo "tls: 1 certificate authorities from /etc/ssl/cert.pem"\n'
        ))
        ok, said = _load("desktop/build_server.py").tls_roots(server)
        assert ok, said

    def test_the_build_asks(self):
        build = (ROOT / "desktop/build_server.py").read_text(encoding="utf-8")
        assert "tls_roots(server)" in build
