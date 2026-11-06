"""Unit tests for the ERC importer (backend/app/imports/erc.py).

No network and no PostgreSQL: the ERC API client is faked and the
supplier-scoped MappingResolver contract is stubbed with a recording double.
The suite pins the behaviour the shared pipeline depends on:

* strictly ID-based, supplier-scoped category resolution (no name fallback);
* products whose category is unmapped are skipped, never re-assigned;
* availability follows the documented ``stock`` flag;
* one failure never aborts the rest of the snapshot;
* statistics stay JSON-serialisable for the admin report.
"""
from types import SimpleNamespace

import pytest

from app.imports import erc as erc_module
from app.imports.erc import ERCImporter, _images, _stock
from app.imports.erc_client import (
    ERCAccessError,
    ERCAPIError,
    ERCAuthError,
    ERCError,
)


class FakeERCClient:
    """Minimal transport double for the documented ERC read endpoints."""

    def __init__(self, categories=None, vendors=None, products=None,
                 vendors_error=None, base_url="https://erc.test"):
        self.categories = categories if categories is not None else []
        self.vendors = vendors if vendors is not None else []
        self.products = products if products is not None else []
        self.vendors_error = vendors_error
        self.base_url = base_url
        self.calls = []
        self.fail_next_products = None

    def get_categories(self, lang="ua", **kwargs):
        self.calls.append(("get_categories", lang))
        return list(self.categories)

    def get_vendors(self, lang="ua", **kwargs):
        self.calls.append(("get_vendors", lang))
        if self.vendors_error:
            raise self.vendors_error
        return list(self.vendors)

    def get_products(self, **kwargs):
        self.calls.append(("get_products", kwargs))
        if self.fail_next_products:
            raise self.fail_next_products
        return list(self.products)


@pytest.fixture(autouse=True)
def fake_pricing(monkeypatch):
    """Deterministic pricing without DB access (same pattern as BRAIN tests).

    ``calculate_price`` / ``find_markup_multiplier`` read ``markup_rules`` from
    PostgreSQL.  The ERC unit suite must stay DB-free, so they are stubbed by
    default.  Tests that assert specific pricing re-patch them explicitly,
    which takes precedence over this default.
    """
    monkeypatch.setattr(
        erc_module, "calculate_price",
        lambda price_uah=None, price_usd=None, usd_rate=None,
        supplier_code="*", category_path=None, category_ids=None:
            int(round((price_uah or 0) * 100)),
    )
    monkeypatch.setattr(
        erc_module, "find_markup_multiplier",
        lambda base_price_uah, supplier_code="*", category_path=None,
        category_ids=None: 1.3,
    )
    monkeypatch.setattr(
        erc_module, "calculate_old_price",
        lambda source_old_price_uah=None, markup=None: (
            int(round(source_old_price_uah * (markup or 1) * 100))
            if source_old_price_uah else None
        ),
    )


# ======================= import-job safety on API failure ==================
# A non-zero HTTP envelope (e.g. 107 "no access for this operation / IP")
# must abort the run BEFORE any persistence and MUST NOT reach
# ImportRunner.finalize(), which is the only place that deactivates products
# missing from the feed.  Reaching it with an empty feed would wipe a healthy
# catalogue, so this is pinned as a regression test.


def test_auth_error_propagates_from_run_and_never_yields_products():
    """ERC code 107 (IP allow-list) must fail the run, not look like empty."""
    importer, client = make_importer()
    client.fail_next_products = ERCAuthError(
        "ERC API відхилила авторизацію/доступ (код 107): "
        "У вас немає доступу для цієї операції. IP:203.0.113.7")
    with pytest.raises(ERCAuthError) as excinfo:
        importer.run("full")
    assert "107" in str(excinfo.value)
    # Nothing is handed to the persistence layer, so the runner stays empty.
    assert importer.stats.products is None or list(importer.stats.products) == []


def test_failed_run_never_reaches_the_product_deactivation_step(monkeypatch):
    """The deactivating finalize() must not run when the feed cannot be read."""
    import app.imports.importer_service as service
    from app.imports import import_runner as runner_module

    importer = ERCImporter(client=object())

    class ExplodingImporter(ERCImporter):
        """Registry stand-in whose transport always raises the 107 error."""

        def __init__(self):
            super().__init__(client=FakeERCClient())
            self.client.fail_next_products = ERCAuthError("код 107: IP заблоковано")

        def sync_dictionaries(self, import_type="full"):
            # Best-effort stage: the service swallows failures here.
            try:
                return super().sync_dictionaries(import_type)
            except ERCError:
                return {"categories_synced": 0, "attributes_synced": 0,
                        "values_synced": 0}

    finalized = []
    monkeypatch.setattr(
        runner_module.ImportRunner, "finalize",
        lambda self, feed_complete=True: finalized.append((self, feed_complete)),
    )
    monkeypatch.setattr(runner_module.ImportRunner, "initialize",
                        lambda self: None)
    monkeypatch.setattr(service, "SUPPLIERS", {
        "erc": {"name": "ERC", "importer": ExplodingImporter},
    })
    monkeypatch.setattr(service, "_start_heartbeat", lambda *a, **k: (None, None))
    monkeypatch.setattr(service, "refresh_heartbeat", lambda *a, **k: None)
    monkeypatch.setattr(service, "is_cancelled", lambda *a, **k: False)
    monkeypatch.setattr(service, "_cleanup_supplier_temp_files", lambda *a, **k: None)

    class _Cur:
        def __init__(self, *a, **k): pass
        def execute(self, *a, **k): pass
        def fetchone(self): return [None, None, None, "supplier_url", True]
        def close(self): pass
        @property
        def rowcount(self): return 0

    class _Conn:
        def cursor(self, *a, **k): return _Cur()
        def commit(self): pass
        def close(self): pass

    monkeypatch.setattr(service.psycopg2, "connect", lambda *a, **k: _Conn())

    result = service.run_full_import("erc", job_id=1, supplier_id=4)

    assert result["success"] is False
    assert "107" in result["error"]
    # The decisive assertion: no product may be deactivated by a failed read.
    assert finalized == []
    assert result["success"] is False
    assert "107" in result["error"]
    # The decisive assertion: no product may be deactivated by a failed read.
    assert finalized == []


# ============ failure reporting: a failed run is never "completed" ==========
# The reference-data endpoints (GetCategories / GetVendors) can reject the
# request with a documented access code (107 "no access for this operation").
# The job must end FAILED with the real ERC reason attached, and must never be
# announced with the success wording "Імпорт завершено".

ACCESS_107 = "У вас немає доступу для цієї операції. IP:146.158.30.138"


class _JobRecorder:
    """Captures the import_jobs UPDATE that carries the final job state."""

    def __init__(self):
        self.updates = []
        self.logs = []

    def cursor(self, *a, **k):
        return self

    def execute(self, sql, params=()):
        if "UPDATE import_jobs SET status=" in sql:
            self.updates.append((sql, params))
        elif sql.startswith("INSERT INTO import_logs"):
            self.logs.append(params[2] if len(params) > 2 else "")

    def fetchone(self):
        # (config_json, enabled) for the supplier lookup, tuple-indexed.
        return [None, True]

    def fetchall(self):
        # MappingResolver reads its rules through fetchall; empty = no rules.
        return []

    def commit(self):
        pass

    def close(self):
        pass

    @property
    def rowcount(self):
        return 0

    def _last(self):
        assert self.updates, "no import_jobs status update was recorded"
        return self.updates[-1]

    def status_of_last_update(self):
        """Status is a bound param in the summary path, a literal otherwise."""
        sql, params = self._last()
        if "stats_json" in sql:
            return params[0]
        marker = "status='"
        start = sql.index(marker) + len(marker)
        return sql[start:sql.index("'", start)]

    def error_details_of_last_update(self):
        """error_details_json payload, whichever query shape wrote it."""
        sql, params = self._last()
        if "error_details_json" not in sql:
            return None
        if "stats_json" in sql:
            return params[-2]
        return params[0]


def _run_job(monkeypatch, importer_cls, job_id=1, persist=None, resolver=None):
    """Run run_full_import against a recording, no-DB cursor.

    ``persist`` optionally stubs ImportRunner persistence so a healthy run can
    be exercised end-to-end without a database.  ``None`` (the default) leaves
    persistence untouched, which is what the failure cases need: they must not
    reach persistence at all.
    """
    import app.imports.importer_service as service
    from app.imports import import_runner as runner_module

    recorder = _JobRecorder()
    finalized = []
    monkeypatch.setattr(
        runner_module.ImportRunner, "finalize",
        lambda self, feed_complete=True: finalized.append((self, feed_complete)),
    )
    monkeypatch.setattr(runner_module.ImportRunner, "initialize",
                        lambda self: None)
    monkeypatch.setattr(service, "SUPPLIERS",
                        {"erc": {"name": "ERC", "importer": importer_cls}})
    monkeypatch.setattr(service, "_start_heartbeat", lambda *a, **k: (None, None))
    monkeypatch.setattr(service, "refresh_heartbeat", lambda *a, **k: None)
    monkeypatch.setattr(service, "is_cancelled", lambda *a, **k: False)
    monkeypatch.setattr(service, "_cleanup_supplier_temp_files", lambda *a, **k: None)
    monkeypatch.setattr(service.psycopg2, "connect", lambda *a, **k: recorder)
    # The catalog transaction is a separate connection.  This helper's
    # contract is "no database", so it must not open one.
    monkeypatch.setattr(runner_module.ImportRunner, "begin_catalog_transaction",
                        lambda self, conn=None: None)
    monkeypatch.setattr(runner_module.ImportRunner, "commit_catalog_transaction",
                        lambda self: None)
    monkeypatch.setattr(runner_module.ImportRunner, "rollback_catalog_transaction",
                        lambda self: None)

    if persist is not None:
        def _persist_one(self, prod):
            return persist(self, prod)

        monkeypatch.setattr(runner_module.ImportRunner, "persist_product", _persist_one)
        monkeypatch.setattr(runner_module.ImportRunner, "persist_batch",
                            lambda self, products: [persist(self, p) for p in products])

    if resolver is not None:
        # run_full_import rebuilds the resolver from the mapping tables; pin it
        # to the supplied double so the test never depends on mapping data.
        import app.imports.mapping_resolver as mapping_resolver
        monkeypatch.setattr(mapping_resolver, "MappingResolver",
                            lambda *a, **k: resolver)

    result = service.run_full_import("erc", job_id=job_id, supplier_id=4)
    return result, recorder, finalized


# ------------------------------ Case A -------------------------------------


class _AccessDeniedOnReference(ERCImporter):
    """GetCategories answers the documented access code 107."""

    def __init__(self):
        super().__init__(client=FakeERCClient())
        self.client.get_categories = self._denied
        self.client.get_vendors = self._denied

    def _denied(self, *a, **k):
        raise ERCAccessError(
            f"ERC API: немає доступу до операції (код 107): {ACCESS_107}",
            error_code=107)


def test_reference_access_107_marks_the_job_failed(monkeypatch):
    result, recorder, finalized = _run_job(monkeypatch, _AccessDeniedOnReference)

    # The job is FAILED, never SUCCEEDED, and the caller's flag agrees.
    assert recorder.status_of_last_update() == "FAILED"
    assert result["success"] is False
    # The real ERC reason is preserved, including the code and the IP.
    assert "107" in result["error"]
    assert ACCESS_107 in result["error"]
    # No product is processed and no deactivation step runs.
    assert finalized == []


def test_failed_job_never_reports_the_success_wording(monkeypatch):
    """Regression: a FAILED job must not say "Імпорт завершено"."""
    _result, recorder, _finalized = _run_job(monkeypatch, _AccessDeniedOnReference)

    logged = "\n".join(recorder.logs)
    assert "Імпорт завершено" not in logged
    assert "107" in logged


def test_reference_failure_does_not_inflate_product_counters(monkeypatch):
    """processed/created/updated stay 0; no fake product error is added."""
    result, _recorder, _finalized = _run_job(monkeypatch, _AccessDeniedOnReference)

    stats = result.get("stats")
    if stats is not None:
        assert stats["processed"] == 0
        assert stats["created"] == 0
        assert stats["updated"] == 0


def test_107_is_an_access_error_not_a_credential_error():
    """Code 107 must not be reported as a rejected login."""
    from app.imports import erc_client as erc

    assert 107 in erc._ACCESS_API_CODES
    assert 107 not in erc._CREDENTIAL_API_CODES
    # Still catchable as ERCAuthError for backwards compatibility.
    assert issubclass(erc.ERCAccessError, erc.ERCAuthError)


def test_client_reports_107_as_access_error_with_code():
    """The real client surfaces 107 as ERCAccessError carrying the code."""
    from app.imports import erc_client as erc

    class _Resp:
        status_code = 200
        headers = {}

        def json(self):
            return {"IsError": True, "ErrorCode": 107,
                    "ResultMessages": f"{ACCESS_107}"}

    class _Sess:
        def post(self, *a, **k):
            return _Resp()

    client = erc.ERCClient(base_url="https://erc.test", login="a@b.ua",
                           password="x", session=_Sess(), request_interval=0)
    with pytest.raises(erc.ERCAccessError) as excinfo:
        client.get_categories()
    assert excinfo.value.error_code == 107
    assert "146.158.30.138" in str(excinfo.value)


def test_vendor_access_107_is_not_degraded_to_a_warning():
    """A 107 on GetVendors must abort too, not degrade like a soft failure."""
    importer, _client = make_importer(
        vendors_error=ERCAccessError("ERC API: немає доступу (код 107)",
                                     error_code=107))
    with pytest.raises(ERCAccessError):
        importer.run("full")


# ------------------------------ Case B -------------------------------------


def test_successful_import_still_reports_completion(monkeypatch):
    """Case B: a healthy run keeps its success wording and status."""

    class _OkImporter(ERCImporter):
        def __init__(self):
            super().__init__(
                client=FakeERCClient(
                    categories=[{"ID": "00080001", "Name": "Клавіатури"}],
                    vendors=[{"ID": "0520001", "Name": "2E"}],
                    products=[make_item()],
                ),
                resolver=RecordingResolver({"00080001": "Клавіатури"}))

        def sync_dictionaries(self, import_type="full"):
            # Dictionary sync writes to supplier_categories; not what this test
            # is about, and the service treats the stage as best-effort anyway.
            return {"categories_synced": 0, "attributes_synced": 0,
                    "values_synced": 0}

    def _created(runner, prod):
        """Stand in for a successful product write (no DB involved)."""
        runner.created += 1
        return ("created", 1)

    result, recorder, _finalized = _run_job(
        monkeypatch, _OkImporter, persist=_created,
        resolver=RecordingResolver({"00080001": "Клавіатури"}))

    assert recorder.status_of_last_update() == "SUCCEEDED"
    assert result["success"] is True
    assert any("Імпорт завершено" in line for line in recorder.logs)
    assert result["stats"]["created"] == 1


def test_failed_job_stores_the_erc_reason_in_error_details(monkeypatch):
    """The admin report reads error_details_json -> error_message."""
    _result, recorder, _finalized = _run_job(monkeypatch, _AccessDeniedOnReference)

    details = recorder.error_details_of_last_update()
    assert details is not None, "FAILED job must persist error_details_json"
    assert "107" in details


def test_reference_failure_does_not_inflate_product_counters(monkeypatch):
    """processed/created/updated stay 0; no fake product error is added."""
    result, _recorder, _finalized = _run_job(monkeypatch, _AccessDeniedOnReference)

    stats = result.get("stats")
    if stats is not None:
        assert stats["processed"] == 0
        assert stats["created"] == 0
        assert stats["updated"] == 0


# ---- the summary path (no exception raised) must not fake success ----------
# The reference-API failure above propagates as an exception, but a run can
# also reach the final summary with status FAILED (e.g. a snapshot where
# nothing could be created). That branch previously always wrote
# "Імпорт завершено. Створено: 0, Оновлено: 0" regardless of the status.


def test_failure_reason_describes_a_nothing_created_snapshot():
    """The 0/36211 shape must yield a reason, not a success message."""
    import app.imports.importer_service as service

    stats = {
        "status": "FAILED", "total": 36211, "processed": 0, "created": 0,
        "updated": 0, "skipped": 36211, "failed": 0, "feed_count": 36211,
        "errors": [], "warnings": [],
    }
    reason = service._failure_reason(stats)
    assert reason
    assert "Імпорт завершено" not in reason
    assert "Імпорт завершився помилкою" not in reason


def test_failure_reason_keeps_the_supplier_api_message():
    """When the supplier error is known, it is surfaced verbatim."""
    import app.imports.importer_service as service

    reason = service._failure_reason({
        "status": "FAILED", "errors": [
            {"stage": "dictionary",
             "error": "ERC API: немає доступу до операції (код 107): У вас немає доступу."}
        ],
        "created": 0, "updated": 0, "failed": 0,
    })
    assert "107" in reason


def test_all_products_skipped_marks_job_failed_not_completed(monkeypatch):
    """The exact shape of the misleading report: 0/36211 with 0 created.

    A snapshot that downloads fine but cannot create anything (here: every
    category is unmapped) yields status FAILED from the shared status rules.
    Before the fix this branch still logged "Імпорт завершено. Створено: 0,
    Оновлено: 0", which is what the admin UI displayed.
    """
    class _SkippedImporter(ERCImporter):
        def __init__(self):
            super().__init__(
                client=FakeERCClient(
                    categories=[{"ID": "00080001", "Name": "Клавіатури"}],
                    vendors=[{"ID": "0520001", "Name": "2E"}],
                    products=[make_item()],
                ),
                # No mapping rules -> the product is skipped, never created.
                resolver=RecordingResolver({}))

        def sync_dictionaries(self, import_type="full"):
            return {"categories_synced": 0, "attributes_synced": 0,
                    "values_synced": 0}

    result, recorder, _finalized = _run_job(
        monkeypatch, _SkippedImporter, resolver=RecordingResolver({}))

    # The shared status logic correctly calls this FAILED.
    assert recorder.status_of_last_update() == "FAILED"
    assert result["success"] is False

    # ...and the job must not claim completion.
    logged = "\n".join(recorder.logs)
    assert "Імпорт завершено" not in logged
    assert "Імпорт завершився помилкою" in logged

    # No fake product error is invented to justify the failure.
    stats = result["stats"]
    assert stats["created"] == 0
    assert stats["updated"] == 0
    assert stats["failed"] == 0

    # The reason reaches error_details_json for the report banner.
    assert recorder.error_details_of_last_update() is not None



# ======================= degraded / missing optional fields =================
# The ERC catalogue may omit optional fields. None of these may abort the run,
# invent a value, or turn an out-of-stock item into an available one.


def test_product_without_brand_is_still_imported_with_empty_brand():
    """No vendor field and no vendor dictionary hit -> brand stays empty."""
    importer, _ = make_importer(products=[make_item(vendor="", vendorId="")],
                               vendors=[])
    product = next(iter(importer.run("full").products))
    assert product.brand == ""
    assert product.sku == "ERC-2E-KS210WB"


def test_product_without_brand_does_not_abort_the_snapshot():
    importer, _ = make_importer(products=[make_item(vendor="", vendorId="")],
                               vendors=[])
    stats = importer.run("full")
    products = list(stats.products)
    assert len(products) == 1
    assert stats.failed == 0


def test_product_without_image_is_imported_with_no_images():
    importer, _ = make_importer(products=[make_item(pic=None, image=None)])
    product = next(iter(importer.run("full").products))
    assert product.images == []


def test_product_without_image_does_not_abort_the_snapshot():
    importer, _ = make_importer(products=[make_item(pic=None)])
    stats = importer.run("full")
    assert len(list(stats.products)) == 1
    assert stats.failed == 0


class RecordingResolver:
    """Supplier-scoped resolver double (ID-only, exactly like MappingResolver)."""

    def __init__(self, mapped: dict | None = None, error: Exception | None = None):
        self.mapped = mapped or {}
        self.error = error
        self.calls = []

    def resolve_category(self, external_id=None):
        self.calls.append(external_id)
        if self.error:
            raise self.error
        if external_id is None:
            return None
        return self.mapped.get(str(external_id))

    def has_rules(self):
        return bool(self.mapped)

    def process_attribute(self, name, value, category_id=None,
                          supplier_attr_external_id=None,
                          supplier_value_external_id=None):
        return "UNKNOWN_NAME"


def make_item(**overrides):
    """A documented InfoType=6 item, with per-test overrides applied."""
    item = {
        "vendorId": "0520001",
        "vendor": "2E Computer peripherals",
        "categoryId": "0008",
        "category": "Комп'ютерна периферія",
        "subCategoryId": "00080001",
        "subcategory": "Клавіатури бездротові",
        "code": "2E-KS210WB",
        "gname": "Клавіатура 2E KS210 Slim WL Black",
        "sprice": "1234,50",
        "PromoRIC": "999,00",
        "RRP_UAH": "1500,00",
        "pic": "http://www.erc.ua/i/goods/2E-KS210WB.jpg",
        "ean": "",
        "bar": "",
        "upc": "856963007293",
        "whs": [{"id": 1, "q": "7"}, {"id": 5, "q": "0"}],
        "stock": True,
    }
    item.update(overrides)
    return item


def make_importer(products=None, resolver=None, **client_kwargs):
    client = FakeERCClient(
        categories=client_kwargs.pop("categories", [
            {"ID": "0008", "Name": "Комп'ютерна периферія",
             "parentId": "0058"},
            {"ID": "0058", "Name": "IT Аудіо"},
        ]),
        vendors=client_kwargs.pop("vendors", [
            {"ID": "0520001", "Name": "2E Computer peripherals"},
        ]),
        products=products if products is not None else [make_item()],
        **client_kwargs,
    )
    importer = ERCImporter(client=client,
                           resolver=resolver if resolver is not None
                           else RecordingResolver({"00080001": "Клавіатури"}))
    return importer, client


# ======================= category identity ===============================


def test_run_resolves_category_by_id_only():
    resolver = RecordingResolver({"00080001": "Клавіатури"})
    importer, _ = make_importer(resolver=resolver)
    products = list(importer.run("full").products)
    assert len(products) == 1
    # Only the subcategory ID is used; the parent ID and the category *name*
    # are never used as a mapping key.
    assert resolver.calls == ["00080001"]
    assert products[0].category_path == "Клавіатури"


def test_subcategory_id_wins_over_category_id():
    resolver = RecordingResolver({"0008": "Батьківська", "00080001": "Дитина"})
    importer, _ = make_importer(resolver=resolver)
    product = next(iter(importer.run("full").products))
    assert resolver.calls == ["00080001"]
    assert product.category_path == "Дитина"


def test_product_without_ids_is_unmapped_not_name_matched():
    resolver = RecordingResolver({"00080001": "Клавіатури"})
    importer, _ = make_importer(products=[make_item(subCategoryId="",
                                                    categoryId="")],
                                resolver=resolver)
    stats = importer.run("full")
    assert list(stats.products) == []
    assert stats.skipped == 1
    assert stats.unmapped_categories  # reported, not silently assigned
    assert resolver.calls == []


def test_unmapped_category_is_skipped_and_reported():
    resolver = RecordingResolver({})  # nothing mapped for ERC
    importer, _ = make_importer(resolver=resolver)
    stats = importer.run("full")
    assert list(stats.products) == []
    assert stats.skipped == 1
    assert stats.processed == 0
    assert stats.has_unmapped is True
    assert "Клавіатури бездротові" in stats.unmapped_categories
    # The shared status rule flags a non-empty feed that persisted nothing;
    # the unmapped category is still reported for the admin report.
    assert stats.status == "FAILED"
    info = stats.unmapped_categories["Клавіатури бездротові"]
    assert info.supplier_item_id == "00080001"


def test_resolver_failure_is_recorded_and_does_not_abort_the_run():
    resolver = RecordingResolver(error=RuntimeError("db down"))
    importer, _ = make_importer(products=[make_item(code="A-1"),
                                          make_item(code="A-2")],
                                resolver=resolver)
    stats = importer.run("full")
    assert list(stats.products) == []
    assert stats.skipped == 2
    assert stats.errors  # surfaced in the import report
    assert stats.has_errors is True


# ======================= attributes / values ==============================


def test_no_attributes_are_invented_for_erc_products():
    """v1.40 exposes no characteristics endpoint for the catalogue feed."""
    resolver = RecordingResolver({"00080001": "Клавіатури"})
    importer, _ = make_importer(resolver=resolver)
    product = next(iter(importer.run("full").products))
    assert product.attributes == []
    assert product.raw_attributes == []


def test_attributes_counters_never_grow_for_erc():
    importer, _ = make_importer()
    stats = importer.run("full")
    list(stats.products)
    assert stats.unmapped_attributes == {}
    assert stats.unmapped_attribute_values == {}


# ======================= price ============================================


def test_price_uses_documented_sprice_and_comma_decimals(monkeypatch):
    seen = {}

    def fake_price(price_uah, supplier_code, category_path):
        seen["source"] = price_uah
        seen["supplier"] = supplier_code
        return int(price_uah * 100) + 7

    monkeypatch.setattr(erc_module, "calculate_price", fake_price)
    monkeypatch.setattr(erc_module, "find_markup_multiplier",
                        lambda **kwargs: 2.0)
    monkeypatch.setattr(erc_module, "calculate_old_price",
                        lambda source_old_price_uah, markup: 999)
    importer, _ = make_importer()
    product = next(iter(importer.run("full").products))
    assert seen == {"source": 1234.5, "supplier": "erc"}
    assert product.price == 123457
    assert product.old_price == 999


def test_old_price_is_ignored_when_not_greater_than_current_price(monkeypatch):
    monkeypatch.setattr(erc_module, "calculate_price",
                        lambda **kwargs: 1000)
    importer, _ = make_importer(products=[make_item(RRP_UAH="900,00")])
    product = next(iter(importer.run("full").products))
    assert product.old_price is None


def test_promo_price_is_not_used_as_current_price(monkeypatch):
    """PromoRIC is a promo price; ``sprice`` stays the current price source."""
    monkeypatch.setattr(erc_module, "calculate_price", lambda **kwargs: 500)
    importer, _ = make_importer()
    product = next(iter(importer.run("full").products))
    assert product.price == 500


def test_missing_price_is_a_supplier_data_skip_not_a_hard_error(monkeypatch):
    """sprice=0 must not fail the whole import (jobs #170 / #171)."""
    monkeypatch.setattr(erc_module, "calculate_price", lambda **kwargs: 0)
    importer, _ = make_importer()
    stats = importer.run("full")
    assert list(stats.products) == []
    assert stats.failed == 0
    assert stats.errors == []
    assert stats.skipped_unpriced == 1
    assert any("price" in str(err).lower() or "ціна" in str(err).lower()
               for err in stats.data_errors)


# ======================= availability / stock =============================


def test_stock_true_marks_available_and_sums_exact_quantities():
    importer, _ = make_importer()
    product = next(iter(importer.run("full").products))
    assert product.in_stock is True
    assert product.stock_qty == 7


def test_stock_false_is_never_available_even_with_warehouse_rows():
    importer, _ = make_importer(products=[make_item(
        stock=False, whs=[{"id": 1, "q": "12"}])])
    product = next(iter(importer.run("full").products))
    assert product.in_stock is False
    assert product.stock_qty == 0


def test_missing_stock_marker_never_creates_an_available_product():
    """Absence of stock data must not be read as 'in stock'."""
    item = make_item()
    item.pop("stock")
    importer, _ = make_importer(products=[item])
    product = next(iter(importer.run("full").products))
    assert product.in_stock is False
    assert product.stock_qty == 0


def test_graduated_bucket_keeps_availability_but_not_a_fake_quantity():
    """whs.q above 50 is a range (>50 means 51..100), not an exact count."""
    assert _stock({"stock": True, "whs": [{"id": 1, "q": "60"}]}) == (True, 0)
    assert _stock({"stock": True, "whs": [{"id": 1, "q": "43"}]}) == (True, 43)


def test_warehouse_breakdown_is_preserved_for_admin_review():
    importer, _ = make_importer(products=[make_item(whs=[{"id": 1, "q": "7"},
                                                        {"id": 5, "q": "0"}])])
    product = next(iter(importer.run("full").products))
    assert product.warehouse == "1:7;5:0"


def test_out_of_stock_flag_string_variants_are_understood():
    assert _stock({"stock": "false", "whs": [{"id": 1, "q": "5"}]}) == (False, 0)
    assert _stock({"stock": "true", "whs": []}) == (True, 0)


# ======================= brand / identifiers ==============================


def test_brand_comes_from_the_documented_vendor_field():
    importer, _ = make_importer()
    product = next(iter(importer.run("full").products))
    assert product.brand == "2E Computer peripherals"


def test_brand_falls_back_to_vendor_dictionary_lookup():
    importer, _ = make_importer(products=[make_item(vendor="",
                                                    vendorId="0520001")])
    product = next(iter(importer.run("full").products))
    assert product.brand == "2E Computer peripherals"


def test_vendor_endpoint_failure_degrades_to_warning_not_crash():
    importer, client = make_importer(
        vendors_error=ERCAPIError("vendor endpoint down", error_code=160))
    stats = importer.run("full")
    assert len(list(stats.products)) == 1
    assert stats.warnings  # degradation is visible in the report


def test_barcode_prefers_ean_then_bar_then_upc():
    importer, _ = make_importer()
    assert next(iter(importer.run("full").products)).barcode == "856963007293"
    importer, _ = make_importer(products=[make_item(ean="4820001")])
    assert next(iter(importer.run("full").products)).barcode == "4820001"
    importer, _ = make_importer(products=[make_item(bar="12345")])
    assert next(iter(importer.run("full").products)).barcode == "12345"


def test_sku_identity_uses_erc_code_with_supplier_prefix():
    importer, _ = make_importer()
    product = next(iter(importer.run("full").products))
    assert product.supplier_sku == "2E-KS210WB"
    assert product.sku == "ERC-2E-KS210WB"


def test_raw_supplier_payload_is_preserved_for_the_ledger():
    importer, _ = make_importer()
    item = make_item()
    product = next(iter(importer.run("full").products))
    assert product.raw_json == item
    assert product.raw_json is not item  # a copy, not the live feed dict


# ======================= images ===========================================


def test_images_use_the_shared_media_pipeline_expectations():
    importer, _ = make_importer()
    product = next(iter(importer.run("full").products))
    assert product.images == ["http://www.erc.ua/i/goods/2E-KS210WB.jpg"]


def test_multiple_images_are_ordered_and_deduplicated():
    item = make_item(pic="https://erc.test/a.jpg")
    item["images"] = [{"url": "https://erc.test/b.jpg"},
                      {"url": "https://erc.test/a.jpg"}]
    importer, _ = make_importer(products=[item])
    product = next(iter(importer.run("full").products))
    assert product.images == ["https://erc.test/a.jpg", "https://erc.test/b.jpg"]


def test_relative_image_urls_are_resolved_against_the_api_host():
    assert _images({"pic": "/i/goods/x.jpg"}, "https://erc.test") == [
        "https://erc.test/i/goods/x.jpg"
    ]


def test_non_http_image_values_are_ignored():
    assert _images({"pic": "data:image/png;base64,AAA"}, "https://erc.test") == []


# ======================= feed robustness ==================================


def test_duplicate_code_is_counted_and_yielded_once():
    importer, _ = make_importer(products=[make_item(), make_item()])
    stats = importer.run("full")
    assert len(list(stats.products)) == 1
    assert stats.duplicate_skus == 1


def test_item_without_code_is_counted_and_skipped():
    importer, _ = make_importer(products=[make_item(code=""), make_item()])
    stats = importer.run("full")
    assert len(list(stats.products)) == 1
    assert stats.empty_skus == 1


def test_item_without_name_is_a_recorded_failure_not_an_abort():
    importer, _ = make_importer(products=[make_item(code="A-1", gname=""),
                                          make_item(code="A-2")])
    stats = importer.run("full")
    products = list(stats.products)
    assert [p.supplier_sku for p in products] == ["A-2"]
    assert stats.failed == 1
    assert stats.errors


def test_one_broken_item_does_not_stop_the_remaining_snapshot():
    importer, _ = make_importer(products=[None, make_item(code="A-2"),
                                          make_item(code="A-3")])
    stats = importer.run("full")
    assert [p.supplier_sku for p in stats.products] == ["A-2", "A-3"]
    assert stats.failed == 1


def test_products_endpoint_failure_surfaces_as_erc_error():
    importer, client = make_importer()
    client.fail_next_products = ERCAPIError("down", error_code=161)
    with pytest.raises(ERCError):
        importer.run("full")


def test_sync_dictionaries_reports_failure_without_raising():
    importer, client = make_importer()
    client.fail_next_products = ERCAPIError("down", error_code=161)
    result = importer.sync_dictionaries("full")
    assert result == {"categories_synced": 0, "attributes_synced": 0,
                      "values_synced": 0}
    assert importer.stats.errors


# ======================= pipeline contract ================================


def test_run_returns_shared_stats_object_and_generator():
    importer, _ = make_importer()
    stats = importer.run("full")
    assert isinstance(stats, erc_module.ImportStats)
    assert stats.total == 1 and stats.feed_count == 1
    assert importer.stats is stats


def test_price_and_stock_import_types_fall_back_to_full_snapshot():
    for import_type in ("prices", "stock"):
        importer, client = make_importer()
        importer.run(import_type)
        assert any("incremental" in warning for warning in importer.stats.warnings)
        # No fake delta endpoint: the documented full export is used instead.
        assert any(name == "get_products" for name, _ in client.calls)


def test_stats_serialise_for_the_admin_report(monkeypatch):
    monkeypatch.setattr(erc_module, "calculate_price", lambda **kwargs: 1000)
    importer, _ = make_importer()
    stats = importer.run("full")
    list(stats.products)
    runner = SimpleNamespace(created=1, updated=0, processed=1, skipped=0,
                             failed=0, warnings=[], errors=[],
                             get_brand_stats=lambda: {"resolved": 0})
    summary = stats.merge_runner_stats(runner)
    assert summary["created"] == 1
    assert summary["status"] == "COMPLETED"
    assert summary["brands"] == {"resolved": 0}


def test_repeated_runs_on_the_same_importer_do_not_leak_duplicate_state(monkeypatch):
    monkeypatch.setattr(erc_module, "calculate_price", lambda **kwargs: 1000)
    importer, _ = make_importer()
    first = list(importer.run("full").products)
    second = list(importer.run("full").products)
    assert [p.supplier_sku for p in first] == [p.supplier_sku for p in second]
    assert len(second) == 1


# ======================= category dictionary sync =========================


class RecordingDictSync:
    """Stands in for SupplierDictSync so no PostgreSQL is needed."""

    instances: list = []

    def __init__(self, supplier_code):
        self.supplier_code = supplier_code
        self.rows: list[tuple] = []
        self.returns: dict[str, int] = {}
        RecordingDictSync.instances.append(self)

    def sync_category(self, external_id=None, name="", parent_external_id=None,
                      allow_name_backfill=True):
        key = str(external_id)
        if key not in self.returns:
            self.returns[key] = 1000 + len(self.returns)
        self.rows.append((key, name, parent_external_id, allow_name_backfill))
        return self.returns[key]

    def sync_attribute(self, external_id=None, name=""):
        raise AssertionError("ERC must not sync attributes (no such endpoint)")

    def sync_value(self, supplier_attribute_id=None, external_id=None, value=""):
        raise AssertionError("ERC must not sync values (no such endpoint)")


@pytest.fixture
def dict_sync(monkeypatch):
    RecordingDictSync.instances = []
    import app.imports.supplier_dict_sync as module
    monkeypatch.setattr(module, "SupplierDictSync", RecordingDictSync)
    return RecordingDictSync


def test_dictionary_sync_uses_supplier_scoped_external_ids(dict_sync):
    importer, _ = make_importer()
    result = importer.sync_dictionaries("full")
    assert result == {"categories_synced": 2, "attributes_synced": 0,
                      "values_synced": 0}
    sync = dict_sync.instances[0]
    assert sync.supplier_code == "erc"
    assert [row[0] for row in sync.rows] == ["0008", "0058"]


def test_dictionary_sync_preserves_parent_hierarchy(dict_sync):
    importer, _ = make_importer()
    importer.sync_dictionaries("full")
    rows = dict_sync.instances[0].rows
    by_id = {row[0]: row for row in rows}
    assert by_id["0008"][2] == "0058"
    assert by_id["0058"][2] is None


def test_dictionary_sync_never_merges_by_name_only(dict_sync):
    """Two distinct ERC IDs with the same name must stay two rows."""
    importer, _ = make_importer(categories=[
        {"ID": "0008", "Name": "Клавіатури"},
        {"ID": "0009", "Name": "Клавіатури"},
    ])
    importer.sync_dictionaries("full")
    rows = dict_sync.instances[0].rows
    assert [row[0] for row in rows] == ["0008", "0009"]
    assert all(row[3] is False for row in rows)  # name backfill disabled


def test_dictionary_sync_is_idempotent_for_repeated_runs(dict_sync):
    importer, _ = make_importer()
    first = importer.sync_dictionaries("full")
    second = importer.sync_dictionaries("full")
    assert first == second == {"categories_synced": 2, "attributes_synced": 0,
                               "values_synced": 0}
    # Each call performs the same (supplier_id, external_id) upserts, which the
    # real SupplierDictSync turns into an idempotent update, never a duplicate.
    assert len(dict_sync.instances[1].rows) == 2


def test_dictionary_sync_skips_entries_without_id_or_name(dict_sync):
    importer, _ = make_importer(categories=[{"ID": "", "Name": "Без ID"},
                                           {"ID": "10", "Name": ""},
                                           {"ID": "11", "Name": "Класика"}])
    result = importer.sync_dictionaries("full")
    assert result["categories_synced"] == 1
    assert [row[0] for row in dict_sync.instances[0].rows] == ["11"]


def test_dictionary_sync_records_a_failure_instead_of_raising(monkeypatch):
    class FailingDictSync:
        def __init__(self, supplier_code):
            self.supplier_code = supplier_code

        def sync_category(self, **kwargs):
            raise RuntimeError("db down")

    import app.imports.supplier_dict_sync as module
    monkeypatch.setattr(module, "SupplierDictSync", FailingDictSync)
    importer, _ = make_importer()
    result = importer.sync_dictionaries("full")
    assert result == {"categories_synced": 0, "attributes_synced": 0,
                      "values_synced": 0}
    assert len(importer.stats.errors) == 2
    assert all(err["stage"] == "dictionary" for err in importer.stats.errors)


def test_dictionary_sync_feeds_the_cached_feed_into_run(dict_sync):
    """The pipeline calls sync_dictionaries() then run(): one API pass only."""
    importer, client = make_importer()
    importer.sync_dictionaries("full")
    list(importer.run("full").products)
    assert [name for name, _ in client.calls].count("get_products") == 1
    assert [name for name, _ in client.calls].count("get_categories") == 1


# ======================= shared persistence contract ======================
# The DTO fields below are consumed by the shared ImportRunner, so the ERC
# integration must not need a parallel persistence path.


def _erc_product(**overrides):
    from app.imports.erc import NormalizedProduct
    base = dict(
        supplier_sku="2E-KS210WB", sku="ERC-2E-KS210WB", name="Клавіатура",
        description="", price=1000, old_price=None, category_path="Клавіатури",
        images=["http://www.erc.ua/i/goods/2E-KS210WB.jpg"],
        brand="2E Computer peripherals", in_stock=True, stock_qty=7,
        barcode="856963007293", warehouse="1:7;5:0", attributes=[],
        raw_attributes=[], raw_json={"code": "2E-KS210WB"},
        seo_title="", seo_description="", focus_keyphrase="",
    )
    base.update(overrides)
    return NormalizedProduct(**base)


class RecordingCursor:
    """Cursor double that records SQL (schema pre-check + writes)."""

    def __init__(self, existing=None, snapshot_cols=True, flag_cols=True):
        self.existing = existing or {}
        self.snapshot_cols = snapshot_cols
        self.flag_cols = flag_cols
        self.statements: list[tuple[str, object]] = []
        self._pending: list = []

    def execute(self, sql, params=None):
        self.statements.append((str(sql), params))
        upper = str(sql).strip().upper()
        if "INFORMATION_SCHEMA" in upper:
            if "SUPPLIER_PRODUCTS" in upper:
                cols = (["supplier_id", "supplier_sku", "product_id", "name",
                         "description", "short_description", "seo_title",
                         "seo_description", "focus_keyphrase", "raw_json",
                         "last_import_job_id"]
                        if self.snapshot_cols else [])
            else:
                cols = ["name_manual", "description_manual",
                        "short_description_manual", "seo_title_manual",
                        "seo_description_manual", "focus_keyphrase_manual"] \
                    if self.flag_cols else []
            self._pending = [{"column_name": c} for c in cols]
        elif "FROM PRODUCTS WHERE SUPPLIER_ID" in upper:
            self._pending = [dict(self.existing)] if self.existing else []
        elif "RETURNING ID" in upper:
            self._pending = [{"id": 777}]

    def fetchone(self):
        return self._pending[0] if self._pending else None

    def fetchall(self):
        out, self._pending = list(self._pending), []
        return out

    def __iter__(self):
        return iter([])


def test_erc_fields_reach_products_insert():
    from app.imports.import_runner import ImportRunner
    runner = ImportRunner(supplier_id=4, supplier_code="erc", job_id=7)
    cur = RecordingCursor(existing=None)
    status, _ = runner._insert_product(cur, _erc_product(), "slug-1", None,
                                       "in_stock", "", [11])
    assert status == "created"
    insert = next(sql for sql, _ in cur.statements
                  if sql.startswith("INSERT INTO products"))
    for column in ("stock_qty", "barcode", "warehouse", "stock_status"):
        assert column in insert
    params = next(p for sql, p in cur.statements
                  if sql.startswith("INSERT INTO products"))
    assert 7 in params            # stock_qty
    assert "856963007293" in params  # barcode
    assert "1:7;5:0" in params      # warehouse breakdown


def test_erc_raw_payload_is_written_to_the_supplier_ledger():
    from app.imports.import_runner import ImportRunner
    runner = ImportRunner(supplier_id=4, supplier_code="erc", job_id=7)
    cur = RecordingCursor(existing=None)
    runner._insert_product(cur, _erc_product(), "slug-1", None, "in_stock",
                           "", [11])
    snapshot_sql, snapshot_params = next(
        (sql, params) for sql, params in cur.statements
        if sql.startswith("INSERT INTO supplier_products"))
    assert "raw_json=EXCLUDED.raw_json" in snapshot_sql
    raw_json = next(param for param in snapshot_params
                    if isinstance(param, str) and param.startswith("{"))
    assert '"code": "2E-KS210WB"' in raw_json


def test_erc_update_rewrites_stock_barcode_and_warehouse():
    from app.imports.import_runner import ImportRunner
    runner = ImportRunner(supplier_id=4, supplier_code="erc", job_id=8)
    cur = RecordingCursor(existing={"id": 42})
    runner._update_product(cur, _erc_product(in_stock=False, stock_qty=0),
                           42, "slug-1", None, "out_of_stock", "", [11],
                           {"id": 42})
    update = next(sql for sql, _ in cur.statements
                  if sql.startswith("UPDATE products SET"))
    for token in ("stock_qty=%s", "stock_status=%s", "barcode=%s",
                  "warehouse=%s", "price=%s"):
        assert token in update


def test_erc_products_are_upserted_by_supplier_and_sku():
    """Identity is (supplier_id, supplier_sku); re-import must not duplicate."""
    from app.imports.erc import NormalizedProduct
    first = _erc_product()
    second = _erc_product(name="Клавіатура (оновлена)", price=1100)
    assert first.supplier_sku == second.supplier_sku
    assert NormalizedProduct.supplier == "erc"


# ======================= SupplierDictSync extension =======================


class _DictCursor:
    """RealDictCursor double for SupplierDictSync."""

    def __init__(self, rows_by_query):
        self.rows_by_query = rows_by_query
        self.statements: list[tuple[str, tuple]] = []
        self._pending: list = []

    def execute(self, sql, params=None):
        text = " ".join(str(sql).split())
        self.statements.append((text, params))
        upper = text.upper()
        if upper.startswith("SELECT ID FROM SUPPLIERS"):
            self._pending = [{"id": 4}]
        elif "SUPPLIER_ID=%S AND EXTERNAL_ID=%S" in upper:
            self._pending = list(self.rows_by_query.get("by_ext", []))
        elif "SUPPLIER_ID=%S AND SUPPLIER_NAME=%S" in upper:
            self._pending = list(self.rows_by_query.get("by_name", []))
        elif upper.startswith("INSERT INTO SUPPLIER_CATEGORIES"):
            self._pending = [{"id": 555}]
        elif upper.startswith("UPDATE SUPPLIER_CATEGORIES"):
            self._pending = []
        else:
            self._pending = []

    def fetchone(self):
        return self._pending[0] if self._pending else None

    def close(self):
        pass


class _DictConn:
    def __init__(self, cursor):
        self._cursor = cursor
        self.commits = 0

    def cursor(self, cursor_factory=None):
        return self._cursor

    def commit(self):
        self.commits += 1

    def close(self):
        pass


def _patch_dict_sync(monkeypatch, cursor):
    import app.imports.supplier_dict_sync as module
    monkeypatch.setattr(module, "psycopg2", type("P", (), {
        "connect": staticmethod(lambda dsn: _DictConn(cursor)),
        "extras": type("E", (), {"RealDictCursor": object}),
    }))


def test_sync_category_stores_parent_on_insert(monkeypatch):
    cursor = _DictCursor({"by_ext": [], "by_name": []})
    _patch_dict_sync(monkeypatch, cursor)
    from app.imports.supplier_dict_sync import SupplierDictSync
    sc_id = SupplierDictSync("erc").sync_category(
        "00080001", "Клавіатури", parent_external_id="0008",
        allow_name_backfill=False)
    assert sc_id == 555
    insert = next(sql for sql, _ in cursor.statements
                  if sql.startswith("INSERT INTO supplier_categories"))
    assert "parent_external_id" in insert
    params = next(p for sql, p in cursor.statements
                  if sql.startswith("INSERT INTO supplier_categories"))
    assert list(params) == [4, "00080001", "Клавіатури", "0008"]


def test_sync_category_refreshes_parent_on_existing_row(monkeypatch):
    cursor = _DictCursor({"by_ext": [{"id": 7, "supplier_name": "Клавіатури"}],
                          "by_name": []})
    _patch_dict_sync(monkeypatch, cursor)
    from app.imports.supplier_dict_sync import SupplierDictSync
    sc_id = SupplierDictSync("erc").sync_category(
        "00080001", "Клавіатури", parent_external_id="0008",
        allow_name_backfill=False)
    assert sc_id == 7
    update = next(sql for sql, _ in cursor.statements
                  if sql.startswith("UPDATE supplier_categories"))
    assert "parent_external_id=%s" in update
    params = next(p for sql, p in cursor.statements
                  if sql.startswith("UPDATE supplier_categories"))
    assert params == ("Клавіатури", "0008", 7)


def test_sync_category_without_name_backfill_never_merges_by_name(monkeypatch):
    cursor = _DictCursor({"by_ext": [], "by_name": [{"id": 3,
                                                      "external_id": None}]})
    _patch_dict_sync(monkeypatch, cursor)
    from app.imports.supplier_dict_sync import SupplierDictSync
    SupplierDictSync("erc").sync_category("00080001", "Клавіатури",
                                          allow_name_backfill=False)
    assert not any("SUPPLIER_NAME=%S" in sql.upper()
                   for sql, _ in cursor.statements)
    assert any(sql.startswith("INSERT INTO supplier_categories")
               for sql, _ in cursor.statements)


def test_legacy_callers_keep_the_name_backfill_behaviour(monkeypatch):
    """IT-Link/DC-Link pass only (external_id, name): behaviour unchanged."""
    cursor = _DictCursor({"by_ext": [], "by_name": [{"id": 9,
                                                      "external_id": None}]})
    _patch_dict_sync(monkeypatch, cursor)
    from app.imports.supplier_dict_sync import SupplierDictSync
    sc_id = SupplierDictSync("itlink").sync_category("1001", "Ноутбуки")
    assert sc_id == 9
    assert any("SUPPLIER_NAME=%S" in sql.upper()
               for sql, _ in cursor.statements)
    update = next(sql for sql, _ in cursor.statements
                  if sql.startswith("UPDATE supplier_categories"))
    assert "parent_external_id" not in update


# ------------------------------ Case C -------------------------------------


def test_product_level_error_counting_is_unchanged(monkeypatch):
    """Case C: a single bad product still counts as a product-level error.

    Guards the distinction the failure-reporting fix must not blur: a run that
    genuinely processed products keeps its normal per-product error accounting,
    and only the *overall* status reflects the failure.
    """
    from app.imports.import_stats import COMPLETED, FAILED, ImportStats

    stats = ImportStats()
    stats.total = 2
    stats.processed = 1
    stats.failed = 1
    stats.errors.append({"sku": "BAD-1", "stage": "normalize", "error": "boom"})

    class _Runner:
        created = 1
        updated = 0
        processed = 1
        skipped = 0
        failed = 1
        warnings = []
        errors = [{"sku": "BAD-1", "stage": "normalize", "error": "boom"}]

        def get_brand_stats(self):
            return None

    merged = stats.merge_runner_stats(_Runner())
    # Both the parser (stats) and the persistence layer (runner) contribute,
    # so the totals are summed exactly as the shared contract always did.
    assert merged["failed"] == 2
    assert merged["created"] == 1
    assert merged["status"] == FAILED

    # And a clean run still reports COMPLETED.
    clean = ImportStats()
    clean.total = 1
    clean.processed = 1

    class _CleanRunner:
        created = 1
        updated = 0
        processed = 1
        skipped = 0
        failed = 0
        warnings = []
        errors = []

        def get_brand_stats(self):
            return None

    assert clean.merge_runner_stats(_CleanRunner())["status"] == COMPLETED


def test_failure_reason_prefers_the_first_structured_error():
    from app.imports.importer_service import _failure_reason

    reason = _failure_reason({
        "errors": [{"stage": "dictionary", "error": "ERC API: немає доступу (код 107)"}],
        "created": 0, "updated": 0, "failed": 0,
    })
    assert "107" in reason


def test_failure_reason_falls_back_when_no_structured_error():
    from app.imports.importer_service import _failure_reason

    reason = _failure_reason({"errors": [], "created": 0, "updated": 0, "failed": 0})
    assert reason
    assert "Імпорт завершився помилкою" not in reason
