"""Unit tests for Prom marketplace portal taxonomy helpers."""

import json
from pathlib import Path

import pytest

from app.channels.prom.portal_taxonomy import (
    load_seed_records,
    merge_category_records,
    upsert_portal_categories,
)
from app.channels.prom.taxonomy_kinds import (
    MARKETPLACE_CEC_FILTER,
    TAXONOMY_KIND_MARKETPLACE,
    TAXONOMY_KIND_SELLER_GROUP,
)


@pytest.mark.unit
def test_taxonomy_kind_constants():
    assert TAXONOMY_KIND_MARKETPLACE == "marketplace"
    assert TAXONOMY_KIND_SELLER_GROUP == "seller_group"
    assert "taxonomy_kind" in MARKETPLACE_CEC_FILTER


@pytest.mark.unit
def test_merge_category_records_first_source_wins():
    a = [{"external_id": "701", "name": "A", "parent_external_id": None}]
    b = [{"external_id": "701", "name": "B", "parent_external_id": "1"}]
    merged = merge_category_records(a, b)
    assert len(merged) == 1
    assert merged[0]["name"] == "A"


@pytest.mark.unit
def test_load_seed_records_skips_incomplete(tmp_path: Path):
    path = tmp_path / "seed.json"
    path.write_text(
        json.dumps({
            "portal_categories": [
                {"external_id": "1", "name": "Ok"},
                {"external_id": "", "name": "Skip"},
                {"external_id": "2", "name": ""},
            ],
        }),
        encoding="utf-8",
    )
    rows = load_seed_records(path)
    assert rows == [{"external_id": "1", "name": "Ok", "parent_external_id": None}]


@pytest.mark.unit
def test_upsert_portal_categories_insert_and_update():
    store: dict[str, dict] = {}
    next_id = 1

    class Cur:
        def execute(self, sql, params=None):
            nonlocal next_id
            params = params or ()
            if "SELECT id" in sql:
                eid = params[1]
                row = store.get(eid)
                self._row = {"id": row["id"], "taxonomy_kind": row["kind"]} if row else None
            elif "INSERT INTO" in sql:
                ch, eid, name, parent, kind = params[:5]
                store[eid] = {
                    "id": next_id,
                    "channel_id": ch,
                    "name": name,
                    "parent": parent,
                    "kind": kind,
                }
                next_id += 1
            elif "UPDATE channel_external_categories" in sql:
                eid = None
                for k, v in store.items():
                    if v["id"] == params[-1]:
                        eid = k
                        break
                if eid:
                    store[eid]["name"] = params[0]
                    store[eid]["parent"] = params[1]
                    store[eid]["kind"] = params[2]

        def fetchone(self):
            return getattr(self, "_row", None)

    cur = Cur()
    stats = upsert_portal_categories(
        cur,
        2,
        [{"external_id": "701", "name": "Cat", "parent_external_id": None}],
    )
    assert stats == {"created": 1, "updated": 0}
    assert store["701"]["kind"] == TAXONOMY_KIND_MARKETPLACE

    stats2 = upsert_portal_categories(
        cur,
        2,
        [{"external_id": "701", "name": "Cat2", "parent_external_id": "1"}],
    )
    assert stats2 == {"created": 0, "updated": 1}
    assert store["701"]["name"] == "Cat2"
