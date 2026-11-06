"""Each supplier adapter must tell the shared runner whether the price list
was complete.  A skipped page must not look like a successful full feed.
"""

import inspect
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest

from app.imports.brain import BrainAPIError, BrainImporter
from app.imports.dclink import DCLinkImporter
from app.imports.erc import ERCImporter
from app.imports.erc_client import ERCAPIError
from app.imports.itlink import ITLinkImporter
from app.imports.registry import SUPPLIERS
from app.imports.royaltoys_importer import RoyalToysImporter
from app.imports.yugcontract import YUGContractAPIError, YUGContractImporter

EXPECTED = ("itlink", "dclink", "brain", "erc", "yugcontract", "royaltoys")


def test_registry_covers_every_price_importer():
    assert tuple(SUPPLIERS) == EXPECTED


@pytest.mark.parametrize("code", EXPECTED)
def test_fresh_importer_reports_a_complete_feed(code):
    importer = SUPPLIERS[code]["importer"]()
    assert importer.feed_is_complete is True


def test_dclink_category_error_marks_the_feed_incomplete(monkeypatch):
    importer = DCLinkImporter()

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"status": 0, "error_code": 7, "error_message": "skip"}

    monkeypatch.setattr(
        "app.imports.dclink.requests.get", lambda *args, **kwargs: Response(),
    )
    with pytest.raises(RuntimeError, match="категорії 42"):
        importer._get_products("sid", 42)


def test_dclink_short_last_page_stays_complete(monkeypatch):
    importer = DCLinkImporter()

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"status": 1, "result": {"list": [{"productID": 1}]}}

    monkeypatch.setattr(
        "app.imports.dclink.requests.get", lambda *args, **kwargs: Response(),
    )
    products = importer._get_products("sid", 42)
    assert len(products) == 1
    assert importer.feed_is_complete is True


def test_brain_skipped_category_marks_the_feed_incomplete():
    importer = BrainImporter()
    importer._roots = [11]

    class Client:
        page_limit = 100

        def get_products_page(self, *args, **kwargs):
            raise BrainAPIError("page missing")

        def logout(self):
            return None

    importer._get_client = lambda: Client()
    with pytest.raises(BrainAPIError, match="неповний"):
        list(importer.parse_products({}))
    assert importer.feed_is_complete is False


def test_itlink_download_failure_raises_before_finalize():
    importer = ITLinkImporter()

    def boom():
        raise RuntimeError("IT-Link file was not downloaded")

    importer.download_feed = boom
    with pytest.raises(RuntimeError, match="not downloaded"):
        importer.run()
    assert importer.feed_is_complete is True


def test_erc_snapshot_error_raises_before_finalize():
    importer = ERCImporter(client=MagicMock())
    importer._load_reference = lambda client: ([], {})
    importer.client.get_products.side_effect = ERCAPIError("snapshot failed")
    with pytest.raises(ERCAPIError):
        importer.download_feed()
    assert importer.feed_is_complete is True


def test_yugcontract_category_page_error_raises_before_finalize():
    importer = YUGContractImporter(
        api_url="http://example.test",
        auth_url="http://example.test",
        user_key="user",
        secret="secret",
    )
    importer._client.get_categories = lambda: [
        {"id": 1, "parent_id": 0, "name": "A"},
        {"id": 2, "parent_id": 0, "name": "B"},
    ]

    def get_price(category_ids=None):
        yield [{"artikul": "1"}]
        raise YUGContractAPIError("second category was not received")

    importer._client.get_price = get_price
    with pytest.raises(YUGContractAPIError):
        importer.download_feed()
    assert importer.feed_is_complete is True


def test_royaltoys_export_failure_raises_and_keeps_no_partial_file(tmp_path, monkeypatch):
    @contextmanager
    def _nolock():
        yield

    monkeypatch.setattr(
        "app.imports.royaltoys_importer.royal_toys_import_lock", _nolock,
    )
    monkeypatch.setattr(
        "app.imports.royaltoys_importer.core_settings.SUPPLIER_FEEDS_DIR",
        str(tmp_path),
    )

    def generate():
        raise RuntimeError("export did not finish")

    importer = RoyalToysImporter(
        generate_export_callable=generate,
        download_callable=lambda *args, **kwargs: None,
    )
    importer.assign_job_feed_path(1)
    with pytest.raises(RuntimeError, match="export did not finish"):
        importer.download_feed()
    assert importer.feed_is_complete is True
    assert list(tmp_path.rglob("*.xml")) == []


def test_content_passes_do_not_clear_availability():
    from app.imports import erc_content_import, yugcontract_content_import

    yug = inspect.getsource(yugcontract_content_import._write_product_images)
    assert "mark_removed_products=False" in yug
    assert "finalize(" not in inspect.getsource(erc_content_import)
    assert "finalize(" not in inspect.getsource(yugcontract_content_import)


def test_run_full_import_and_gate_absence_on_adapter_completeness():
    from app.imports.importer_service import run_full_import

    src = inspect.getsource(run_full_import)
    assert "отримано не повністю" in src
    assert src.index("feed_is_complete") < src.index("runner.finalize")
    assert "not runner.failed" in src
