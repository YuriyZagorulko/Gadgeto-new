"""Unit tests for the ERC API client (backend/app/imports/erc_client.py).

Every HTTP call is faked through an injected session object, so the suite
never touches connect.erc.ua and needs no credentials. The expected request
shape (POST /connectservice/api/..., JSON body with Email/Pass + endpoint
parameters, envelope error handling) follows the v1.40 instruction document.
"""
from unittest.mock import patch

import pytest
import requests

from app.imports import erc_client as erc


class FakeResponse:
    def __init__(self, status_code=200, payload=None, json_error=False,
                 headers=None):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error
        self.headers = headers or {}

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    """Records calls and replays a scripted list of responses/exceptions."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.closed = False

    def post(self, url, json=None, headers=None, timeout=None, **kwargs):
        self.calls.append({"url": url, "json": json, "headers": headers,
                           "timeout": timeout})
        item = self.script.pop(0) if self.script else FakeResponse(payload={})
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        self.closed = True


def _ok(data):
    return FakeResponse(payload={"IsError": False, "ErrorCode": 0,
                                 "ResultMessages": "OK", "Data": data})


def _error(code, message="помилка"):
    return FakeResponse(payload={"IsError": True, "ErrorCode": code,
                                 "ResultMessages": message})


def make_client(script, **kwargs):
    session = FakeSession(script)
    sleeps: list[float] = []
    ticks = iter([index * 10.0 for index in range(0, 500)])
    client = erc.ERCClient(
        base_url="https://erc.test",
        login="dealer@test.ua",
        password="s3cret",
        session=session,
        sleep_fn=sleeps.append,
        monotonic_fn=lambda: next(ticks),
        **kwargs,
    )
    return client, session, sleeps


# ============================== auth ========================================


def test_missing_credentials_raise_config_error():
    client = erc.ERCClient(session=FakeSession([]), request_interval=0)
    with patch.object(erc, "settings") as settings:
        settings.ERC_LOGIN = ""
        settings.ERC_PASSWORD = ""
        with pytest.raises(erc.ERCConfigError):
            client._resolve_credentials()


def test_credentials_come_from_settings_when_not_given():
    client = erc.ERCClient(session=FakeSession([]), request_interval=0)
    with patch.object(erc, "settings") as settings:
        settings.ERC_LOGIN = "  dealer@test.ua "
        settings.ERC_PASSWORD = "pass"
        assert client._resolve_credentials() == ("dealer@test.ua", "pass")


def test_credentials_are_sent_in_body_and_url_stays_clean():
    client, session, _ = make_client([_ok([{"ID": "1", "Name": "A"}])])
    client.get_categories()
    call = session.calls[0]
    assert call["url"] == "https://erc.test/connectservice/api/SpecPrice/GetCategories"
    assert call["json"]["Email"] == "dealer@test.ua"
    assert call["json"]["Pass"] == "s3cret"
    assert call["json"]["Lang"] == "ua"
    assert "s3cret" not in call["url"].lower()
    assert call["timeout"] == erc.DEFAULT_TIMEOUT


# ============================ endpoints =====================================


def test_get_categories_returns_data_without_filters():
    rows = [{"ID": "0058", "Name": "IT Аудіо"}]
    client, session, _ = make_client([_ok(rows)])
    assert client.get_categories() == rows
    assert "CategoryId" not in session.calls[0]["json"]


def test_get_categories_supports_parent_filter_scalar_and_list():
    client, session, _ = make_client([_ok([]), _ok([])])
    client.get_categories(parent_id="0058")
    client.get_categories(parent_id=["0058", "0058001"])
    assert session.calls[0]["json"]["CategoryId"] == "0058"
    assert session.calls[1]["json"]["CategoryId"] == ["0058", "0058001"]


def test_get_vendors_endpoint():
    rows = [{"ID": "052", "Name": "2E"}]
    client, session, _ = make_client([_ok(rows)])
    assert client.get_vendors() == rows
    assert session.calls[0]["url"].endswith("/SpecPrice/GetVendors")


def test_get_products_uses_infotype_6_and_no_incremental_params():
    rows = [{"code": "X-1", "gname": "Item"}]
    client, session, _ = make_client([FakeResponse(payload=rows)])
    assert client.get_products() == rows
    call = session.calls[0]
    assert call["url"] == "https://erc.test/connectservice/api/specprice/DoExport"
    payload = call["json"]
    assert payload["InfoType"] == 6
    assert payload["IsJson"] is True
    for forbidden in ("Page", "Offset", "Limit", "ModifiedFrom", "DateFrom"):
        assert forbidden not in payload


def test_get_products_optional_filters_are_only_sent_when_requested():
    client, session, _ = make_client([FakeResponse(payload=[]),
                                      FakeResponse(payload=[])])
    client.get_products(ware="X-1", category_ids=["0058", "0008"],
                        vendor_ids="052", only_free=True, is_new=False,
                        is_action=True)
    payload = session.calls[0]["json"]
    assert payload["Ware"] == "X-1"
    assert payload["CategoryId"] == ["0058", "0008"]
    assert payload["VendorId"] == "052"
    assert payload["OnlyFree"] == 1
    assert payload["IsNew"] == 0
    assert payload["IsAction"] == 1
    client.get_products()
    second = session.calls[1]["json"]
    for key in ("Ware", "CategoryId", "VendorId", "OnlyFree", "IsNew", "IsAction"):
        assert key not in second


# ============================== responses ===================================


def test_plain_array_response_is_supported():
    client, _, _ = make_client([FakeResponse(payload=[{"ID": "1"}])])
    assert client.get_vendors() == [{"ID": "1"}]


def test_jsonp_d_wrapper_is_unwrapped():
    client, _, _ = make_client([
        FakeResponse(payload={"d": {"ErrorCode": 0, "IsError": False,
                                    "ResultMessages": "OK",
                                    "Data": [{"ID": "7"}]}})
    ])
    assert client.get_vendors() == [{"ID": "7"}]


def test_documented_retryable_api_code_is_retried():
    client, session, sleeps = make_client([_error(101, "внутрішня помилка"),
                                           _ok([{"ID": "1"}])],
                                          max_attempts=3, retry_backoff=0.5,
                                          request_interval=0)
    assert client.get_vendors() == [{"ID": "1"}]
    assert len(session.calls) == 2
    assert sleeps == [0.5]


def test_retryable_code_exhausted_raises_api_error_with_code():
    client, session, _ = make_client([_error(101), _error(101)],
                                     max_attempts=2, retry_backoff=0)
    with pytest.raises(erc.ERCAPIError) as exc_info:
        client.get_vendors()
    assert exc_info.value.error_code == 101
    assert len(session.calls) == 2


@pytest.mark.parametrize("code", [103, 104, 105, 106, 107])
def test_auth_and_access_codes_raise_auth_error_without_retry(code):
    client, session, _ = make_client([_error(code)], max_attempts=4)
    with pytest.raises(erc.ERCAuthError):
        client.get_vendors()
    assert len(session.calls) == 1


def test_non_retryable_api_error_raises_immediately():
    client, session, _ = make_client([_error(102)], max_attempts=4)
    with pytest.raises(erc.ERCAPIError) as exc_info:
        client.get_vendors()
    assert exc_info.value.error_code == 102
    assert len(session.calls) == 1


def test_error_message_never_contains_credentials():
    client, _, _ = make_client([_error(102, "поганий запит")])
    with pytest.raises(erc.ERCAPIError) as exc_info:
        client.get_vendors()
    message = str(exc_info.value)
    assert "s3cret" not in message
    assert "dealer@test.ua" not in message


def test_malformed_json_raises_response_error():
    client, _, _ = make_client([FakeResponse(json_error=True)])
    with pytest.raises(erc.ERCResponseError):
        client.get_vendors()


def test_non_list_payload_raises_response_error():
    client, _, _ = make_client([FakeResponse(payload={"unexpected": True})])
    with pytest.raises(erc.ERCResponseError):
        client.get_vendors()


def test_list_with_non_object_item_raises_response_error():
    client, _, _ = make_client([FakeResponse(payload=[{"ID": "1"}, "oops"])])
    with pytest.raises(erc.ERCResponseError):
        client.get_vendors()


# ============================== transport ===================================


def test_http_429_honours_retry_after_header():
    client, session, sleeps = make_client(
        [FakeResponse(status_code=429, headers={"Retry-After": "3"}),
         _ok([{"ID": "1"}])], max_attempts=3, request_interval=0)
    assert client.get_vendors() == [{"ID": "1"}]
    assert len(session.calls) == 2
    assert sleeps == [3.0]


def test_http_5xx_is_retried_then_raises():
    client, session, _ = make_client([FakeResponse(status_code=503),
                                      FakeResponse(status_code=503)],
                                     max_attempts=2, retry_backoff=0,
                                     request_interval=0)
    with pytest.raises(erc.ERCAPIError) as exc_info:
        client.get_vendors()
    assert exc_info.value.error_code == 503
    assert len(session.calls) == 2


def test_http_4xx_is_not_retried():
    client, session, _ = make_client([FakeResponse(status_code=404)],
                                     max_attempts=3, request_interval=0)
    with pytest.raises(erc.ERCAPIError) as exc_info:
        client.get_vendors()
    assert exc_info.value.error_code == 404
    assert len(session.calls) == 1


@pytest.mark.parametrize("error", [
    requests.Timeout("timeout"),
    requests.ConnectionError("down"),
    requests.RequestException("other"),
])
def test_transport_errors_are_retried_then_reported(error):
    client, session, _ = make_client([error, error], max_attempts=2,
                                     retry_backoff=0, request_interval=0)
    with pytest.raises(erc.ERCAPIError):
        client.get_vendors()
    assert len(session.calls) == 2


def test_throttle_spaces_requests_via_injected_sleep():
    client, session, sleeps = make_client([_ok([]), _ok([])],
                                          request_interval=0.5,
                                          retry_backoff=0)
    client.get_vendors()
    client.get_vendors()
    assert len(session.calls) == 2
    assert sleeps and all(delay >= 0 for delay in sleeps)


def test_base_url_gets_https_scheme_and_trims_trailing_slash():
    client = erc.ERCClient(base_url="erc.test/", session=FakeSession([]),
                           request_interval=0)
    assert client.base_url == "https://erc.test"


def test_close_releases_session():
    session = FakeSession([])
    client = erc.ERCClient(session=session, request_interval=0)
    client.close()
    assert session.closed is True
