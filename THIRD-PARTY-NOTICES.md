# Other people's work in Zakvaska

Zakvaska itself is under the MIT licence (`LICENSE`). An install of it also
carries software written by other people, under their own licences. This
file names the one that needs the most care, esptool, and says plainly what
it does not yet cover.

It is not legal advice, and it is not a full audit. See "What this file does
not cover" at the end.

## esptool

| | |
|---|---|
| What it is | Espressif's tool for writing firmware to ESP32 boards |
| Version | 5.7.0, unmodified |
| Licence | GNU General Public License, version 2 or (at your option) any later version (GPL-2.0-or-later) |
| Copyright | Fredrik Ahlberg, Angus Gratton, Espressif Systems (Shanghai) CO LTD, and other contributors as noted in its source |
| Home | <https://github.com/espressif/esptool> |

Zakvaska uses esptool for one thing: putting firmware on a blank or unknown
board over USB (Nodes, "flash"). It is **not part of Zakvaska and the MIT
licence does not cover it.** It is a separate program:

- Zakvaska never imports it. It starts it as a program, hands it a short
  list of arguments, and reads what it prints
  (`app/services/node_flash.py`). A test fails if an import ever appears.
- In the **desktop app** it is its own executable in its own folder, beside
  the server and not inside it. The server's build is read back and refused
  if any of esptool is found in it (`desktop/build_server.py`).
- In the **Docker image**, and when Zakvaska is run from its source, it is
  the `esptool` package in Python's packages, run as `python -m esptool`.

### Where its licence and source are

The source goes out with the program: the complete source of exactly this
version, as its authors published it on PyPI (`esptool-5.7.0.tar.gz`,
SHA-256 `cc5e66bfa7e0e01ac814c12618abf56e2d793d92827820f65755c6c128034da5`),
with its `LICENSE` and a `README.txt` beside it.

| Install | Folder |
|---|---|
| Desktop app, macOS | `Zakvaska.app/Contents/Resources/esptool/` |
| Desktop app, Windows | `esptool\` in the folder Zakvaska was installed to |
| Docker image | `/app/third-party/esptool/` |
| From source | whatever `pip` installed; the source is the same file on PyPI: <https://pypi.org/project/esptool/5.7.0/#files> |

The About page of a running Zakvaska says which folder it is on that
machine.

### If the source is not there

If you were given a copy of Zakvaska that carries esptool and the source is
missing from it, ask and it will be sent to you at no charge: open an issue
at <https://github.com/scottmclesly/zakvaska/issues>. This holds for at
least three years from the release you were given. The same file can be had
at any time from PyPI (link above) or from esptool's own repository, tag
`v5.7.0`.

You may copy, change and pass on esptool under the terms of its licence.
Nothing in Zakvaska's licence limits that, and nothing in esptool's licence
is changed by its being carried here.

### The flasher stubs inside esptool

esptool carries small programs it loads onto a chip while it writes ("flasher
stubs"), as data files, already built. They are built from two other
projects, and esptool's source names both:

- `esptool/targets/stub_flasher/1/`: GPL-2.0-or-later, built from
  <https://github.com/espressif/esptool-legacy-flasher-stub>, release
  `v1.11.1`.
- `esptool/targets/stub_flasher/2/`: Apache-2.0 or MIT, built from
  <https://github.com/espressif/esp-flasher-stub>, release `v2.0.0`.

**Their source is not inside esptool's source archive**, so it is not in
the folder above either. It is at those two addresses, which is where
esptool itself points.

### What esptool brings with it

esptool needs other Python packages, and they travel with it: inside its
executable in the desktop app, in Python's packages in Docker. Each one's
own licence file is in `licenses/` in the folder above, and `README.txt`
there lists the exact versions that were built in. As pinned for this
release:

| Package | Licence |
|---|---|
| cffi | MIT-0 |
| click | BSD-3-Clause |
| colorama | BSD-3-Clause |
| cryptography | Apache-2.0 or BSD-3-Clause |
| esp-pylib | Apache-2.0 |
| intelhex | BSD |
| markdown-it-py | MIT |
| mdurl | MIT |
| pycparser | BSD-3-Clause |
| Pygments | BSD-2-Clause |
| pyserial | BSD-3-Clause |
| PyYAML | MIT |
| reedsolo | Unlicense or MIT-0 |
| rich | MIT |
| rich-click | MIT |
| typing-extensions | PSF-2.0 |

The licence names are the ones each package states about itself. click,
pyserial and typing-extensions are also used by Zakvaska's own server.

That is everything the esptool package says it needs, and in Docker all of
it is installed. The desktop app's esptool program is smaller: it holds the
`esptool` command and what that uses (click, esp-pylib, intelhex,
markdown-it-py, mdurl, Pygments, pyserial, rich, rich-click,
typing-extensions, and on Windows colorama, which click uses there). cffi, cryptography, pycparser, PyYAML and reedsolo are
for `espefuse` and `espsecure`, two other commands that come in the same
package, which the desktop app does not carry and Zakvaska never runs. The
build stops if anything not on this list is found inside the program.

## Why esptool is still in requirements.txt

`requirements.txt` lists `esptool==5.7.0`, and that is deliberate. Run from
source or in Docker, Zakvaska has no other esptool to start: `python -m
esptool` out of the same Python is the separate program. Listing a package
to be installed beside Zakvaska does not make it part of Zakvaska, and
nothing in `app/` imports it. Leave it out and everything else works; only
the full flash of a blank board says it cannot be done on this install.
The desktop build installs the same file and freezes esptool into its own
executable, never into the server.

## The MCP SDK (the AI assistant endpoint)

Since 1.17.0 the server answers AI assistants at `/mcp`
(`app/routes/mcp.py`) through the official Model Context Protocol SDK for
Python. It is imported by the server, so unlike esptool it is part of the
server program in every install. It and what it needs are under permissive
licences, as each package states about itself:

| Package | Licence |
|---|---|
| mcp | MIT |
| mcp-types | MIT |
| httpx2, httpcore2 | BSD-3-Clause |
| sse-starlette | BSD-3-Clause |
| jsonschema, jsonschema-specifications, referencing | MIT |
| rpds-py | MIT |
| attrs | MIT |
| PyJWT | MIT |
| cryptography | Apache-2.0 or BSD-3-Clause |
| cffi | MIT-0 |
| pycparser | BSD-3-Clause |

The last three are also in esptool's list above. Before 1.17.0 they were
esptool's alone and the desktop server was built without them; the MCP SDK
imports cryptography (through PyJWT), so the server now carries them as its
own. Their licence files are in each package's `.dist-info` folder in
Docker; in the desktop app they have not been gathered yet (see below).
The SDK's home is <https://github.com/modelcontextprotocol/python-sdk>.

## Open Food Facts (data, not software)

When a barcode is scanned that the notebook has not seen, Zakvaska may ask
Open Food Facts for the product's name, brand, package size and nutrition
figures, and shows them for the baker to check. That data comes from the
[Open Food Facts](https://world.openfoodfacts.org) database and is made
available under the [Open Database License](https://opendatacommons.org/licenses/odbl/1-0/)
(ODbL); individual contents are under the Database Contents License. The
review form says where the data came from, and the answer is kept with the
product as it was received. Nothing from the database is shipped with
Zakvaska. The fallback, UPCitemdb's free lookup, is used under its terms
for that endpoint.

## What this file does not cover

This file was written when esptool was added, and it covers esptool and
what esptool brings. It is **not** a list of everything in an install:

- **The server's own Python packages** (FastAPI, Starlette, Uvicorn,
  SQLAlchemy, Alembic, Jinja2, APScheduler, Pillow, pillow-heif, zxing-cpp, pyserial,
  tzdata, the MCP SDK and what they need; pinned in `requirements.txt`) are under
  permissive licences as far as is known (MIT, BSD, Apache-2.0, HPND), but
  their notices have not been gathered here. In Docker each package's own
  licence file is in Python's packages, in its `.dist-info` folder.
- **htmx** (`app/static/js/htmx.min.js`, see `app/static/js/VENDOR.md`) is
  under the Zero-Clause BSD licence, as its project states.
- **Python itself** and the **PyInstaller bootloader** are inside both
  desktop executables, with the libraries Python is built on (OpenSSL,
  SQLite, zlib and others). Python is under the PSF licence; the bootloader
  is GPL with an exception that allows it to start programs under any
  licence. Their notices have not been gathered here.
- **The desktop shell** (Tauri and the Rust crates in
  `desktop/src-tauri/Cargo.lock`) has not been listed.
- **The nodes' firmware** in `app/firmware_bundle/` is built from
  `firmware/` with the Arduino core for ESP32 and ESP-IDF libraries; their
  notices have not been gathered here either.

A full list is still to be made.
