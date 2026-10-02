"""Unit tests for the ERC Content API client.

Every HTTP call is faked through an injected session, so the suite never
touches api.erc.ua and needs no credentials.  The expected request shape
(``POST /v1/auth`` form exchange, ``X-AUTH-TOKEN`` header, ``{pagination,
content}`` envelope, ``filters[modifiedAfter]``) and the error mapping follow
the behaviour observed against the live service.
"""
from unittest.mock import patch

import pytest
import requests

from app.imports import erc_content_client as cc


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
    """Records calls and replays a scripted list of responses/exceptions.

    ``auth_ok`` short-circuits the token exchange so data-endpoint tests do not
    have to script it; set it to a status code to script an auth failure.
    """

    def __init__(self, script=None, auth_ok=True):
        self.script = list(script or [])
        self.calls = []
        self.closed = False
        self.auth_ok = auth_ok

    def post(self, url, data=None, headers=None, timeout=None, **kwargs):
        self.calls.append({"method": "post", "url": url, "data": data,
                           "headers": headers, "timeout": timeout})
        if self.auth_ok is not True:
            return FakeResponse(status_code=self.auth_ok, payload={})
        return FakeResponse(payload={"token": "tok-abc"})

    def get(self, url, params=None, headers=None, timeout=None, **kwargs):
        self.calls.append({"method": "get", "url": url, "params": params,
                           "headers": headers, "timeout": timeout})
        item = self.script.pop(0) if self.script else FakeResponse(payload={})
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        self.closed = True


def make_client(script=None, auth_ok=True, **client_kwargs):
    session = FakeSession(script, auth_ok=auth_ok)
    sleeps = []
    ticks = iter([index * 10.0 for index in range(0, 2000)])
    client = cc.ERCContentClient(
        base_url="https://erc-content.test",
        login="content@test.ua",
        password="s3cret",
        session=session,
        sleep_fn=sleeps.append,
        monotonic_fn=lambda: next(ticks),
        request_interval=0,
        **client_kwargs,
    )
    return client, session, sleeps


def _list_page(items, total=1000, page=1, limit=500):
    return FakeResponse(payload={"pagination": {"limit": limit, "page": page,
                                                "total": total},
                                 "content": items})
# ============================== auth ========================================

def test_missing_credentials_raise_config_error():
    client = cc.ERCContentClient(session=FakeSession())
    with patch.object(cc, "settings") as settings:
        settings.ERC_CONTENT_LOGIN = ""
        settings.ERC_CONTENT_PASSWORD = ""
        with pytest.raises(cc.ERCContentConfigError) as exc:
            client._resolve_credentials()
    # The message names the variables but never a credential value.
    assert "ERC_CONTENT_LOGIN" in str(exc.value)


def test_credentials_come_from_settings_when_not_given():
    client = cc.ERCContentClient(session=FakeSession(), request_interval=0)
    with patch.object(cc, "settings") as settings:
        settings.ERC_CONTENT_LOGIN = "  content@test.ua "
        settings.ERC_CONTENT_PASSWORD = "pass"
        assert client._resolve_credentials() == ("content@test.ua", "pass")


def test_auth_posts_form_encoded_credentials_to_v1_auth():
    client, session, _ = make_client([_list_page([])])
    client.get_wares(page=1, limit=1)
    auth_call = session.calls[0]
    assert auth_call["url"] == "https://erc-content.test/v1/auth"
    assert auth_call["data"] == {"username": "content@test.ua",
                                 "password": "s3cret"}
    # Credentials must never leak into a URL.
    assert "s3cret" not in auth_call["url"].lower()
    assert auth_call["timeout"] == cc.DEFAULT_TIMEOUT


def test_token_is_sent_as_header_and_cached():
    client, session, _ = make_client([_list_page([]), _list_page([])])
    client.get_wares(page=1, limit=1)
    client.get_wares(page=2, limit=1)
    get_calls = [c for c in session.calls if c["method"] == "get"]
    assert all(c["headers"]["X-AUTH-TOKEN"] == "tok-abc" for c in get_calls)
    # Only one auth round-trip for two data calls.
    assert len([c for c in session.calls if c["method"] == "post"]) == 1


def test_wrong_credentials_raise_auth_error_without_retry():
    client, session, sleeps = make_client(auth_ok=403)
    with pytest.raises(cc.ERCContentAuthError):
        client.get_wares(page=1, limit=1)
    assert len([c for c in session.calls if c["method"] == "post"]) == 1
    assert sleeps == []


def test_missing_token_response_raises_auth_error():
    session = FakeSession()
    session.post = lambda url, **kw: FakeResponse(payload={})
    client = cc.ERCContentClient(base_url="https://erc-content.test",
                                login="a", password="b", session=session,
                                request_interval=0)
    with pytest.raises(cc.ERCContentAuthError):
        client.authenticate()


# ============================ endpoints ====================================

def test_get_wares_returns_content_and_pagination():
    client, session, _ = make_client([_list_page([_ware()], total=34249)])
    wares, pagination = client.get_wares(page=1, limit=500)
    assert len(wares) == 1
    assert pagination == {"limit": 500, "page": 1, "total": 34249}
    call = [c for c in session.calls if c["method"] == "get"][0]
    assert call["url"] == "https://erc-content.test/v1/ware/uk"
    assert call["params"]["page"] == 1


def test_get_wares_limit_is_clamped_to_documented_maximum():
    client, session, _ = make_client([_list_page([])])
    client.get_wares(page=1, limit=5000)
    call = [c for c in session.calls if c["method"] == "get"][0]
    assert call["params"]["limit"] == cc.MAX_PAGE_LIMIT == 500


def test_get_wares_supports_incremental_and_filters():
    client, session, _ = make_client([_list_page([])])
    client.get_wares(page=3, modified_after="2024-01-01T00:00:00",
                     vendor_id=2355, category_id=636, order_by_id="ASC",
                     order_by_last_update="DESC")
    params = [c for c in session.calls if c["method"] == "get"][0]["params"]
    assert params["filters[modifiedAfter]"] == "2024-01-01T00:00:00"
    assert params["filters[vendor]"] == 2355
    assert params["filters[category]"] == 636
    assert params["orders[id]"] == "ASC"
    assert params["orders[lastUpdateAt]"] == "DESC"


def test_iter_wares_walks_pages_until_total_is_reached():
    page1 = _list_page([_ware(1)], total=3, page=1, limit=2)
    page2 = _list_page([_ware(2), _ware(3)], total=3, page=2, limit=2)
    client, _, _ = make_client([page1, page2])
    pages = list(client.iter_wares(limit=2))
    assert [p[0] for p in pages] == [1, 2]
    assert sum(len(p[1]) for p in pages) == 3


def test_iter_wares_stops_on_empty_page():
    client, _, _ = make_client([_list_page([_ware(1)], total=99999, limit=2),
                                _list_page([], total=99999, limit=2)])
    assert len(list(client.iter_wares(limit=2))) == 2


def test_iter_wares_honours_max_pages():
    pages = [_list_page([_ware(i)], total=99999, limit=1) for i in range(4)]
    client, _, _ = make_client(pages)
    assert len(list(client.iter_wares(limit=1, max_pages=2))) == 2


def test_get_ware_by_sku_encodes_and_unwraps():
    client, session, _ = make_client(
        [FakeResponse(payload={"content": [_ware(310174, "0-10-232")]})])
    ware = client.get_ware_by_sku("0-10-232")
    assert ware["id"] == 310174
    call = [c for c in session.calls if c["method"] == "get"][0]
    assert call["url"] == "https://erc-content.test/v1/ware/uk/sku/0-10-232"


def test_get_ware_by_sku_returns_none_for_blank_sku():
    client, session, _ = make_client([])
    assert client.get_ware_by_sku("  ") is None
    assert session.calls == []


def test_get_ware_category_exposes_template_map():
    client, _, _ = make_client([FakeResponse(payload={
        "id": 636, "title": "Ножі", "parent": 627,
        "templateMap": {"Основні": [{"id": 1, "title": "Тип"}]},
    })])
    category = client.get_ware_category(636)
    assert "templateMap" in category


def test_get_parameter_and_vendors_and_categories():
    client, _, _ = make_client([
        FakeResponse(payload={"id": 10138, "title": "Довжина леза",
                              "value_set": [{"id": 142516, "title": "92 мм"}]}),
        _list_page([{"id": 2355, "title": "Stanley"}], total=1),
        _list_page([{"id": 636, "title": "Ножі"}], total=1),
    ])
    assert client.get_parameter(10138)["value_set"][0]["id"] == 142516
    assert client.get_vendors()[1]["total"] == 1
    assert client.get_ware_categories()[1]["total"] == 1


# ============================== errors ======================================

def test_404_raises_not_found_and_is_not_retried():
    client, session, sleeps = make_client([FakeResponse(status_code=404,
                                                        payload={})])
    with pytest.raises(cc.ERCContentNotFound):
        client.get_ware_by_sku("ZZZ-NOT-EXIST-999")
    assert len([c for c in session.calls if c["method"] == "get"]) == 1
    assert sleeps == []


def test_malformed_json_raises_response_error():
    client, _, _ = make_client([FakeResponse(json_error=True)])
    with pytest.raises(cc.ERCContentResponseError):
        client.get_wares(page=1, limit=1)


def test_missing_content_array_raises_response_error():
    client, _, _ = make_client([FakeResponse(payload={"pagination": {}})])
    with pytest.raises(cc.ERCContentResponseError):
        client.get_wares(page=1, limit=1)


def test_non_object_in_content_raises_response_error():
    client, _, _ = make_client([FakeResponse(payload={"pagination": {},
                                                       "content": ["oops"]})])
    with pytest.raises(cc.ERCContentResponseError):
        client.get_wares(page=1, limit=1)


def test_429_is_retried_then_succeeds():
    client, _, sleeps = make_client([FakeResponse(status_code=429, payload={},
                                                  headers={"Retry-After": "1"}),
                                     _list_page([_ware()])])
    wares, _ = client.get_wares(page=1, limit=1)
    assert len(wares) == 1
    assert 1.0 in sleeps


def test_429_exhausted_raises_api_error():
    client, _, _ = make_client([FakeResponse(status_code=429, payload={})] * 4,
                               max_attempts=3)
    with pytest.raises(cc.ERCContentAPIError) as exc:
        client.get_wares(page=1, limit=1)
    assert exc.value.status_code == 429


def test_503_is_retried_then_succeeds():
    client, _, _ = make_client([FakeResponse(status_code=503, payload={}),
                                _list_page([_ware()])])
    assert len(client.get_wares(page=1, limit=1)[0]) == 1


def test_5xx_exhausted_raises_api_error():
    client, _, _ = make_client([FakeResponse(status_code=502, payload={})] * 4,
                               max_attempts=2)
    with pytest.raises(cc.ERCContentAPIError):
        client.get_wares(page=1, limit=1)


@pytest.mark.parametrize("exc", [requests.Timeout(), requests.ConnectionError()])
def test_transport_errors_are_retried_then_surface(exc):
    client, _, _ = make_client([exc, exc, exc], max_attempts=2)
    with pytest.raises(cc.ERCContentAPIError):
        client.get_wares(page=1, limit=1)


def test_transport_error_then_success():
    client, _, _ = make_client([requests.Timeout(), _list_page([_ware()])])
    assert len(client.get_wares(page=1, limit=1)[0]) == 1


def test_close_closes_session():
    client, session, _ = make_client([])
    client.close()
    assert session.closed is True


def test_missing_token_header_403_raises_auth_error():
    client, _, _ = make_client([FakeResponse(status_code=403, payload={})])
    with pytest.raises(cc.ERCContentAuthError):
        client.get_wares(page=1, limit=1)


def test_expired_token_500_triggers_single_reauthentication():
    client, session, _ = make_client([FakeResponse(status_code=500, payload={}),
                                      _list_page([_ware()])])
    wares, _ = client.get_wares(page=1, limit=1)
    assert len(wares) == 1
    assert len([c for c in session.calls if c["method"] == "post"]) == 2


def _ware(ware_id=1, sku="SKU-1", groups=None):
    return {"id": ware_id, "sku": [{"code": sku}], "title": "W",
            "groups": groups or []}