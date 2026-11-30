#!/usr/bin/env python3
"""Upload a processed vest take folder to the Hostinger take server.

    python3 tools/push_processed_take.py /tmp/vest-cloud-processed/vest-cloud-T0012 --take T0012
"""

from __future__ import annotations

import argparse
import os
import urllib.request
from pathlib import Path

DEFAULT_URL = "http://187.77.27.36:8780"
TOKEN_FILE = Path.home() / ".config" / "vest-takes" / "token"
PIECE = 1024 * 1024
SKIP = {".DS_Store", "process.log"}


def token() -> str:
    env = os.environ.get("VEST_TAKES_TOKEN", "").strip()
    if env:
        return env
    return TOKEN_FILE.read_text(encoding="utf-8").strip().splitlines()[0]


def put(url: str, tok: str, take: str, name: str, data: bytes) -> None:
    stored = 0
    while stored < len(data):
        chunk = data[stored : stored + PIECE]
        req = urllib.request.Request(
            f"{url}/v1/takes/{take}/{name}",
            data=chunk,
            method="POST",
            headers={
                "Authorization": f"Bearer {tok}",
                "X-Offset": str(stored),
                "Content-Type": "application/octet-stream",
                "Content-Length": str(len(chunk)),
            },
        )
        with urllib.request.urlopen(req, timeout=120) as res:
            body = res.read().decode()
        # {"stored": N}
        import json

        got = json.loads(body)["stored"]
        if got != stored + len(chunk):
            raise SystemExit(f"{take}/{name}: expected {stored + len(chunk)}, got {got}")
        stored = got
        print(f"  {name} {stored}/{len(data)}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder", type=Path, help="processed take folder (noise_report.json inside)")
    ap.add_argument("--take", help="server take name (default: folder name if T####)")
    ap.add_argument("--url", default=os.environ.get("VEST_TAKES_URL", DEFAULT_URL))
    args = ap.parse_args()
    folder = args.folder.expanduser().resolve()
    take = args.take or folder.name
    if not (folder / "noise_report.json").is_file():
        raise SystemExit(f"{folder}: missing noise_report.json")
    tok = token()
    url = args.url.rstrip("/")
    files = sorted(p for p in folder.iterdir() if p.is_file() and p.name not in SKIP)
    print(f"pushing {len(files)} files -> {url}/v1/takes/{take}")
    for path in files:
        put(url, tok, take, path.name, path.read_bytes())
    print("done")


if __name__ == "__main__":
    main()
