#!/usr/bin/env python3
"""Import Prom.ua marketplace portal categories (seed + optional API harvest)."""
from __future__ import annotations

import argparse
import json
import sys

from app.channels.prom.portal_taxonomy import import_portal_taxonomy


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        choices=("legacy_seed", "cabinet_json", "cabinet_xls"),
        default="legacy_seed",
        help="Taxonomy source (default: legacy 088 seed)",
    )
    parser.add_argument(
        "--harvest-products",
        action="store_true",
        help="Merge unique product.category ids from GET /products/list",
    )
    args = parser.parse_args()
    stats = import_portal_taxonomy(
        source=args.source,
        include_product_harvest=args.harvest_products,
    )
    json.dump(stats, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
