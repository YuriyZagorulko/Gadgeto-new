"""ERC content import must not look frozen, and must not be all-or-nothing.

Production evidence this pins down
-----------------------------------
ERC job #166 ran for over an hour and the admin UI showed a frozen
``35979 / 36962`` with stage ``finalizing``.  It was not hung: the pass was on
page 21 of the supplier catalogue.  Two defects combined to make it invisible:

1. ``import_content`` opened ONE transaction and committed it only after the
   whole catalogue had been walked (``conn.commit()`` sat outside the page loop).
   Nothing written was visible for hours, and any late exception rolled back the
   entire run.
2. The content pass reported itself as ``finalizing`` and echoed the frozen
   price counters, so a busy job was indistinguishable from a stuck one.

These tests are DB-free: ``connect`` and the per-page helpers are stubbed and
the fake connection simply records the order of commit/rollback calls.
"""
import sys
import types

import pytest

from app.imports import erc_content_import as eci
from app.imports import importer_service


class FakeCursor:
    def __init__(self, owner):
        self._owner = owner

    def execute(self, sql, params=None):
        self._owner.executed.append(sql)

    def fetchall(self):
        return []

    def fetchone(self):
        return None

    def close(self):
        pass


class FakeConn:
    """Records transaction boundaries; never touches a real database."""

    def __init__(self):
        self.autocommit = True
        self.commits = 0
        self.rollbacks = 0
        self.executed = []
        self.closed = False

    def cursor(self, **kw):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def _ware(sku):
    return {"id": 1, "sku": [{"code": sku}], "name": f"ware {sku}"}


class FakeClient:
    """Yields the requested pages, then stops."""

    def __init__(self, pages):
        self._pages = pages

    def iter_wares(self, limit=500, modified_after=None, max_pages=None, **kw):
        for i, wares in enumerate(self._pages, start=1):
            yield i, wares, {"total": 5000}


@pytest.fixture
def wired(monkeypatch):
    """import_content with every external dependency stubbed."""
    made = {}

    def _install(pages, conn=None, explode_on_page=None):
        conn = conn or FakeConn()
        made["conn"] = conn

        import app.core.db_connect as dbc
        import app.imports.mapping_resolver as mres
        import app.imports.supplier_dict_sync as sds
        monkeypatch.setattr(dbc, "connect", lambda: conn)
        monkeypatch.setattr(mres, "MappingResolver", lambda code: object())
        monkeypatch.setattr(mres, "load_supplier_owned_attribute_scope",
                            lambda cur, sid: {1})
        monkeypatch.setattr(sds, "SupplierDictSync", lambda code: object())
        monkeypatch.setattr(eci, "load_scope_skus", lambda cur, limit=None: ["SKU-1"])
        monkeypatch.setattr(eci, "InternalCatalogIndex", types.SimpleNamespace(
            load=staticmethod(lambda cur: object())))
        monkeypatch.setattr(eci, "load_product_index", lambda cur, skus: {"SKU-1": 7})
        monkeypatch.setattr(eci, "load_product_categories", lambda cur, ids: {7: "Cat"})

        boom = {"page": explode_on_page}

        def _resolve(ware_items, product_id, *a, **kw):
            if boom["page"] is not None and boom["page"] == current_page["n"]:
                raise RuntimeError(f"page {boom['page']} exploded")
            r = types.SimpleNamespace(
                attributes_seen=1, attributes_unmapped=0, attributes_skipped=0,
                values_unmapped=0, rows=[], authoritative=True,
            )
            return r

        current_page = {"n": 0}

        # Track which page is being processed so the failure can be targeted.
        real_iter = FakeClient(pages).iter_wares

        def _iter(**kwargs):
            for page, wares, pag in real_iter(**kwargs):
                current_page["n"] = page
                yield page, wares, pag

        class _Client:
            def iter_wares(self, **kwargs):
                return _iter(**kwargs)

        monkeypatch.setattr(eci, "resolve_ware", _resolve)
        monkeypatch.setattr(
            eci, "write_product_content", lambda cur, pid, rows, scope_attr_ids=None: len(rows)
        )
        return _Client(), conn

    yield _install
    made.clear()


def test_each_page_commits_instead_of_one_commit_at_the_end(wired):
    """Defect 1: three pages must produce >= 2 intermediate commits."""
    client, conn = wired([[_ware("SKU-1")], [_ware("SKU-1")], [_ware("SKU-1")]])
    eci.import_content(client, sync_dictionary=False, progress=None)
    # One commit per page (issued at the top of each iteration) plus the final
    # one. The exact requirement is that intermediate commits exist at all.
    assert conn.commits >= 3, f"expected per-page commits, got {conn.commits}"
    assert conn.rollbacks == 0
    assert conn.closed is True


def test_a_failure_on_a_later_page_keeps_earlier_committed_pages(wired):
    """Defect 1: a late error must not discard hours of committed work."""
    client, conn = wired(
        [[_ware("SKU-1")], [_ware("SKU-1")], [_ware("SKU-1")]], explode_on_page=3
    )
    with pytest.raises(RuntimeError):
        eci.import_content(client, sync_dictionary=False, progress=None)
    # Pages 1 and 2 were committed before page 3 raised.
    assert conn.commits >= 2, f"earlier pages were not committed: {conn.commits}"
    assert conn.closed is True


def test_dry_run_still_rolls_everything_back(wired):
    """The per-page commit must never leak writes during a dry run."""
    client, conn = wired([[_ware("SKU-1")], [_ware("SKU-1")]])
    eci.import_content(client, dry_run=True, sync_dictionary=False, progress=None)
    assert conn.commits == 0, "dry run must not commit"
    assert conn.rollbacks >= 1


def test_progress_callback_fires_for_every_page(wired):
    """Progress must keep reporting so the job is observably alive."""
    client, conn = wired([[_ware("SKU-1")], [_ware("SKU-1")], [_ware("SKU-1")]])
    seen = []
    # The callback now receives (message, structured_info).
    eci.import_content(client, sync_dictionary=False,
                       progress=lambda m, info=None: seen.append((m, info)))
    page_msgs = [m for m, _ in seen if "сторінка" in m]
    assert len(page_msgs) == 3, page_msgs
    assert any("сторінка 3" in m for m in page_msgs)
    # Every page also carries machine-readable counters for the admin UI.
    pages = [info.get("page") for _, info in seen if info and info.get("page") is not None]
    assert pages == [1, 2, 3], pages


# ─────────────────────────── stage reporting ───────────────────────────────

def test_content_phase_reports_its_own_stage_not_finalizing(monkeypatch):
    """Defect 2: a long content pass must be visibly distinguishable."""
    captured = []

    fake_mod = types.ModuleType("fake_content_mod")

    def _import_content(client, *, progress=None, **kw):
        progress("сторінка 7: збігів 100, записано 90",
                 {"page": 7, "pages_fetched": 7, "wares_matched": 100,
                  "attributes_written": 90})
        return {"products_updated": 1, "attributes_written": 90,
                "attributes_unmapped": 0}

    fake_mod.import_content = _import_content
    # ``_run_content_import`` imports "app.imports.<module_path>".
    monkeypatch.setitem(sys.modules, "app.imports.fake_content_mod", fake_mod)
    monkeypatch.setattr(
        importer_service, "CONTENT_IMPORT_SUPPLIERS",
        {"erc": "fake_content_mod:import_content"},
    )
    # The runner builds a real ERCContentClient from settings before importing
    # the target module; stub it so the test needs no credentials.
    import app.imports.erc_content_client as ecc
    monkeypatch.setattr(ecc, "ERCContentClient", lambda **kw: object())

    def _progress(stage, total, processed, created, updated, skipped, failed,
                  message, current_item=None, extra=None, **kw):
        captured.append(dict(stage=stage, processed=processed, total=total,
                             message=message, current_item=current_item,
                             extra=extra or {}))

    result = importer_service._run_content_import(
        "erc", _FakeLogConn(), 1, progress=_progress,
        price_counters={"total": 36962, "processed": 35979, "created": 96,
                        "updated": 35883, "skipped": 0, "failed": 0},
    )
    assert result is not None
    assert len(captured) == 1
    assert captured[0]["stage"] == "content", captured[0]
    assert captured[0]["stage"] != "finalizing"
    # The price counters must NOT be republished as content progress: that is
    # what froze the admin UI at "35979 / 36962" for the whole content pass
    # (jobs #170 / #171). They survive only as a nested, labelled snapshot.
    assert captured[0]["processed"] == 0, captured[0]
    assert captured[0]["total"] == 0, captured[0]
    assert captured[0]["extra"]["price"]["processed"] == 35979
    assert captured[0]["extra"]["content"]["page"] == 7
    assert captured[0]["current_item"] == "сторінка 7: збігів 100, записано 90"


class _FakeLogConn:
    """The content runner only uses ``conn`` to append log rows."""

    def __init__(self):
        self.rows = []

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.rows.append((sql, params))

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def test_content_stage_has_a_human_label():
    """The new stage must render, not fall through to the raw key."""
    from app.imports.job_health import STAGE_LABELS
    from app.imports.importer_service import _STAGE_LABELS
    assert "content" in STAGE_LABELS
    assert "content" in _STAGE_LABELS
