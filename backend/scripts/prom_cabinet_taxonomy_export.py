#!/usr/bin/env python3
"""Export Prom cabinet marketplace categories to versioned JSON (read-only API)."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.channels.prom.cabinet_taxonomy import (
    fetch_cabinet_export_xlsx_bytes,
    parse_cabinet_export_xlsx,
)
from app.channels.prom.portal_seed_path import resolve_repo_root


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output JSON path (default: migrations/data/prom/portal_categories_cabinet.json)",
    )
    parser.add_argument(
        "--from-file",
        type=Path,
        default=None,
        help="Parse a local XLSX instead of downloading (offline)",
    )
    args = parser.parse_args()
    out = args.output
    if out is None:
        out = resolve_repo_root() / "migrations/data/prom/portal_categories_cabinet.json"

    if args.from_file:
        content = args.from_file.read_bytes()
        source = f"local_xlsx:{args.from_file.name}"
    else:
        content = fetch_cabinet_export_xlsx_bytes()
        source = "cabinet_export_xls"

    records = parse_cabinet_export_xlsx(content, source_label=source)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "portal_categories": [
            {
                "external_id": r["external_id"],
                "name": r["name"],
                "parent_external_id": r.get("parent_external_id"),
                "path": r.get("path"),
                "portal_url": r.get("portal_url"),
            }
            for r in records
        ],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    json.dump({"output": str(out), "rows": len(records)}, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
