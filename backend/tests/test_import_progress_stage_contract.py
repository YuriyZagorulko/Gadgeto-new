"""Stage-aware import progress contract.

THE BUG
-------
ERC full imports run two phases: a price pass (honest ``processed / total``)
and a content pass that walks the supplier catalogue to resolve
characteristics. The content pass has NO total, so the importer republished the
PRICE counters as the content pass's own progress and the admin rendered
``processed / total`` unconditionally. For the whole multi-hour content phase
the UI showed a frozen::

    36 002 / 36 962      97%

Jobs #170 and #171 both displayed exactly that while the importer was actually
advancing through page 42.

These tests pin the fix at the BACKEND contract level. The frontend half is
covered by ``admin/tests/importProgress.test.cjs``.

DB-free: no importer actually runs here.
"""
import json
import sys
import types

from app.imports import erc_content_import as eci
from app.imports import importer_service
from app.api.admin import imports as admin_imports

PRICE_COUNTERS = {"total": 36962, "processed": 36002, "created": 0,
                  "updated": 36002, "skipped": 0, "failed": 0}


class _FakeLogConn:
    def __init__(self):
        self.rows = []

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.rows.append((sql, params))

    def commit(self):
        pass

    def close(self):
        pass


def _wire(monkeypatch, import_content):
    """Point _run_content_import at a stub content module."""
    fake_mod = types.ModuleType("fake_content_mod")
    fake_mod.import_content = import_content
    monkeypatch.setitem(sys.modules, "app.imports.fake_content_mod", fake_mod)
    monkeypatch.setattr(importer_service, "CONTENT_IMPORT_SUPPLIERS",
                        {"erc": "fake_content_mod:import_content"})
    import app.imports.erc_content_client as ecc
    monkeypatch.setattr(ecc, "ERCContentClient", lambda **kw: object())


def _recorder():
    seen = []

    def _progress(stage, total, processed, created, updated, skipped, failed,
                  message, current_item=None, extra=None, **kw):
        seen.append(dict(stage=stage, total=total, processed=processed,
                         created=created, updated=updated, skipped=skipped,
                         failed=failed, message=message,
                         current_item=current_item, extra=extra or {}))

    return seen, _progress


def _run(monkeypatch, import_content, price_counters=PRICE_COUNTERS):
    _wire(monkeypatch, import_content)
    seen, _progress = _recorder()
    result = importer_service._run_content_import(
        "erc", _FakeLogConn(), 1, progress=_progress, price_counters=price_counters)
    assert result is not None
    assert seen, "content pass reported no progress"
    return seen


def _one_page(info):
    def _import_content(client, *, progress=None, **kw):
        progress("сторінка 42: збігів 19763, записано 15135", info)
        return {"products_updated": 32267, "attributes_written": 15135,
                "attributes_unmapped": 0}
    return _import_content


# ── Test 1: price progress keeps its honest processed / total ───────────────

def test_price_progress_reports_processed_over_total():
    item = {"status": "RUNNING", "current_stage": "products",
            "processed_count": 100, "total_count": 200}
    assert admin_imports._progress_percent(item) == 50


def test_price_counters_are_untouched_by_the_price_phase():
    """The price pass still publishes its own real numbers verbatim."""
    prog = {"stage": "products", "total": 200, "processed": 100,
            "created": 0, "updated": 100, "skipped": 0, "failed": 0}
    item = dict(prog, status="RUNNING", total_count=200, processed_count=100)
    assert admin_imports._progress_percent(item) == 50
    assert (prog["processed"], prog["total"]) == (100, 200)


# ── Test 2: content must NOT use the price counters ─────────────────────────

def test_content_progress_never_carries_price_counters(monkeypatch):
    entry = _run(monkeypatch, _one_page(None))[-1]
    assert entry["stage"] == "content"
    # The exact bug: 36002 / 36962 resurfacing as content progress.
    assert entry["processed"] == 0, entry
    assert entry["total"] == 0, entry
    assert entry["updated"] == 0, entry
    assert entry["created"] == 0, entry


def test_content_progress_publishes_real_content_counters(monkeypatch):
    info = {"page": 42, "pages_fetched": 42, "wares_matched": 19763,
            "attributes_written": 15135, "products_updated": 32267}
    content = _run(monkeypatch, _one_page(info))[-1]["extra"]["content"]
    assert content["page"] == 42
    assert content["wares_matched"] == 19763
    assert content["attributes_written"] == 15135
    assert content["products_updated"] == 32267


def test_price_counters_survive_as_a_nested_snapshot(monkeypatch):
    """The price result is not lost - it just stops being the live progress."""
    price = _run(monkeypatch, _one_page(None))[-1]["extra"]["price"]
    assert price["total"] == 36962
    assert price["processed"] == 36002
    assert price["updated"] == 36002


def test_content_percent_is_never_computed():
    """No honest denominator exists for the content pass -> no percentage."""
    item = {"status": "RUNNING", "current_stage": "content",
            "total_count": 36962, "processed_count": 36002}
    assert admin_imports._progress_percent(item) is None


def test_content_percent_is_none_even_if_columns_still_hold_price_numbers():
    """Defence in depth: stale DB columns must not resurrect the 97%."""
    item = {"status": "RUNNING", "current_stage": "content",
            "progress": {"stage": "content", "total": 36962, "processed": 36002},
            "total_count": 36962, "processed_count": 36002}
    assert admin_imports._progress_percent(item) is None


# ── Test 3: the price -> content transition ────────────────────────────────

def test_transition_price_to_content_drops_the_price_numbers():
    price_item = {"status": "RUNNING", "current_stage": "products",
                  "processed_count": 36002, "total_count": 36962}
    assert admin_imports._progress_percent(price_item) == 97

    content_item = dict(price_item, current_stage="content",
                        progress={"stage": "content", "total": 0,
                                  "processed": 0, "message": "сторінка 42"})
    assert admin_imports._progress_percent(content_item) is None


# ── Test 4: content progress actually changes as pages advance ─────────────

def test_content_progress_moves_with_each_page(monkeypatch):
    def _import_content(client, *, progress=None, **kw):
        for page, matched, written in ((1, 100, 90), (2, 250, 220), (3, 400, 370)):
            progress(f"сторінка {page}: збігів {matched}, записано {written}",
                     {"page": page, "pages_fetched": page,
                      "wares_matched": matched, "attributes_written": written})
        return {"products_updated": 3, "attributes_written": 370,
                "attributes_unmapped": 0}

    seen = _run(monkeypatch, _import_content)
    blocks = [e["extra"]["content"] for e in seen]
    assert [b["page"] for b in blocks] == [1, 2, 3]
    assert [b["wares_matched"] for b in blocks] == [100, 250, 400]
    assert [b["attributes_written"] for b in blocks] == [90, 220, 370]
    # and still no price counters anywhere in the content progress
    assert all(e["processed"] == 0 and e["total"] == 0 for e in seen)


# ── Test 5: the content helper exposes no fabricated denominator ────────────

def test_content_helper_reports_the_real_fields():
    stats = eci.ERCContentStats(pages_fetched=42, wares_matched=19763,
                                attributes_written=15135, products_updated=32267)
    info = eci._content_progress_info(stats, page=42)
    assert info["page"] == 42
    assert info["pages_fetched"] == 42
    assert info["wares_matched"] == 19763
    assert info["attributes_written"] == 15135
    # No total / percent: the supplier never reports the cursor length.
    assert "total" not in info
    assert "percent" not in info


def test_progress_json_round_trips_through_the_written_document(monkeypatch):
    info = {"page": 42, "wares_matched": 19763, "attributes_written": 15135}
    entry = _run(monkeypatch, _one_page(info))[-1]
    payload = {"stage": "content", "total": 0, "processed": 0,
               "created": 0, "updated": 0, "skipped": 0, "failed": 0,
               "message": entry["message"], **entry["extra"]}
    back = json.loads(json.dumps(payload, ensure_ascii=False))
    assert back["content"]["page"] == 42
    assert back["price"]["processed"] == 36002
    assert back["processed"] == 0 and back["total"] == 0


def test_content_progress_survives_a_legacy_single_argument_callback(monkeypatch):
    """A content module that only passes a message must not break the job."""
    def _import_content(client, *, progress=None, **kw):
        progress("сторінка 1: збігів 10, записано 8")
        return {"products_updated": 1, "attributes_written": 8,
                "attributes_unmapped": 0}

    entry = _run(monkeypatch, _import_content)[-1]
    assert entry["stage"] == "content"
    assert entry["processed"] == 0
    assert entry["extra"]["content"] == {}
    assert entry["current_item"] == "сторінка 1: збігів 10, записано 8"