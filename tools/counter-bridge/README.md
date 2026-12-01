# counter-bridge

Forwards the counter node's events from USB serial to Zakvaska, until the node
has Wi-Fi of its own.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python bridge.py                 # posts to http://127.0.0.1:8420
.venv/bin/python bridge.py --dry-run --verbose   # just show what the board says
```

It finds the board by its USB id, posts each `weight` and `tare` to
`POST /api/sensors/scale`, and holds events in memory while Zakvaska is not
running. If more than one Espressif board is plugged in it stops and asks for
`--port`, because they all look alike.

The latest weight then shows at the bottom of Zakvaska's home page, and at
`GET /api/sensors/scale/latest`.

Tests need only pytest: `python -m pytest tools/counter-bridge/test_bridge.py`
from the repo root.
