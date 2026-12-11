#!/usr/bin/env python3
"""Write the Claude Desktop extension, zakvaska.mcpb, for a release.

    python scripts/build_mcpb.py [--out PATH] [--port 8420]

The same bundle the app serves at /settings/assistant/zakvaska.mcpb
(app/services/assistant/bundle.py), with the usual port as its default.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.assistant import bundle  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("dist") / bundle.FILENAME)
    parser.add_argument("--port", type=int, default=bundle.DEFAULT_PORT)
    args = parser.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(bundle.build(port=args.port))
    print(f"{args.out} ({args.out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
