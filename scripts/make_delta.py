# SPDX-License-Identifier: GPL-3.0-only
"""Build an overlay delta package between two official Windows release ZIPs.

Usage:
    python scripts/make_delta.py --old OLD.zip --new NEW.zip --from 4.3.3 --to 4.3.4 --out delta.zip
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import updater


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Create BatteryScope Ultra delta update ZIP")
    ap.add_argument("--old", required=True, type=Path)
    ap.add_argument("--new", required=True, type=Path)
    ap.add_argument("--from", dest="from_version", required=True)
    ap.add_argument("--to", dest="to_version", required=True)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    manifest = updater.build_delta_package(args.old, args.new, args.from_version, args.to_version, args.out)
    print(json.dumps({
        "file": str(args.out),
        "size": args.out.stat().st_size,
        "sha256": updater.sha256_file(args.out),
        "from": manifest["from"],
        "to": manifest["to"],
        "changed_or_added": len(manifest["files"]),
        "removed": manifest["remove"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
