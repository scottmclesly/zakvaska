"""The Claude Desktop extension: `zakvaska.mcpb`, built when it is asked for.

A desktop extension (MCPB) is a zip holding a `manifest.json` and a program
that Claude Desktop starts and speaks MCP to over stdin and stdout. Zakvaska
already speaks MCP itself, over HTTP at `/mcp`, so the program is a relay and
nothing more: `app/mcpb/server/bridge.js`, plain Node with no packages (Claude
Desktop carries its own Node). The manifest is written here rather than kept
as a file so that it always has this notebook's version, its real port as the
default, and the tools as they are in the registry.

Two places ask for it: Settings → AI assistant (`GET
/settings/assistant/zakvaska.mcpb`), with the port the page was opened on,
and the release, through `scripts/build_mcpb.py`, with the usual 8420.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from app import __version__
from app.services.assistant import tools

HERE = Path(__file__).resolve().parents[2]
#: The extension's files that are not written here.
BRIDGE = HERE / "mcpb" / "server" / "bridge.js"
ICON = HERE / "static" / "icons" / "icon-512.png"

#: The port the app has always used, the default when nothing else is known.
DEFAULT_PORT = 8420
FILENAME = "zakvaska.mcpb"

#: A zip's members carry a time; a fixed one makes the same inputs the same
#: bytes, so a release's file can be checked against a rebuild.
_STAMP = (2026, 12, 11, 0, 0, 0)


def manifest(port: int = DEFAULT_PORT, version: str = __version__) -> dict:
    """The extension's manifest.json (MCPB manifest version 0.3)."""
    return {
        "manifest_version": "0.3",
        "name": "zakvaska",
        "display_name": "Zakvaska",
        "version": version,
        "description": (
            "Your Zakvaska baking notebook: starter jars, feedings, recipes "
            "and bakes, read and logged from a chat."
        ),
        "long_description": (
            "Connects Claude to the Zakvaska notebook running on this "
            "computer. Claude can see what is due, read jars, recipes and "
            "bakes, plan a bake, log a feeding, start and finish a bake's "
            "steps, add notes, and snooze or dismiss alerts. It cannot "
            "delete or archive anything, and what it writes is marked \"by "
            "assistant\" in the notebook.\n\nZakvaska has to be running: "
            "open the Zakvaska app (or start its server) first."
        ),
        "author": {"name": "Scott McLeslie"},
        "repository": {
            "type": "git",
            "url": "https://github.com/scottmclesly/zakvaska",
        },
        "homepage": "https://github.com/scottmclesly/zakvaska",
        "license": "MIT",
        "icon": "icon.png",
        "keywords": ["baking", "sourdough", "rye", "notebook"],
        "server": {
            "type": "node",
            "entry_point": "server/bridge.js",
            "mcp_config": {
                "command": "node",
                "args": [
                    "${__dirname}/server/bridge.js",
                    "${user_config.port}",
                ],
                "env": {"ZAKVASKA_TOKEN": "${user_config.token}"},
            },
        },
        "tools": [
            {"name": one.name, "description": one.description.split("\n")[0]}
            for one in tools.REGISTRY.values()
        ],
        "tools_generated": False,
        "prompts_generated": False,
        "compatibility": {
            "platforms": ["darwin", "win32", "linux"],
            "runtimes": {"node": ">=18.0.0"},
        },
        "user_config": {
            "port": {
                "type": "number",
                "title": "Zakvaska's port",
                "description": (
                    "The port Zakvaska answers on, as in its address: "
                    "http://127.0.0.1:<port>. Settings → AI assistant shows it."
                ),
                "default": port,
                "min": 1,
                "max": 65535,
                "required": False,
            },
            "token": {
                "type": "string",
                "title": "Access token",
                "description": (
                    "Only for a notebook that answers the whole network "
                    "(ZAKVASKA_HOST=0.0.0.0, or Docker): the token shown on "
                    "Settings → AI assistant. Leave it empty otherwise."
                ),
                "sensitive": True,
                "default": "",
                "required": False,
            },
        },
    }


def build(port: int = DEFAULT_PORT, version: str = __version__) -> bytes:
    """The whole .mcpb, as bytes."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, data in (
            ("manifest.json", json.dumps(manifest(port, version), indent=2) + "\n"),
            ("server/bridge.js", BRIDGE.read_bytes()),
            ("icon.png", ICON.read_bytes()),
        ):
            member = zipfile.ZipInfo(name, date_time=_STAMP)
            member.compress_type = zipfile.ZIP_DEFLATED
            member.external_attr = 0o644 << 16
            bundle.writestr(member, data)
    return out.getvalue()
