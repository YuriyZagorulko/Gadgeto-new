"""``get-content-goods`` client coverage (YUGCONTRACT technical characteristics).

The API was verified live: ``POST /api/catalog/get-content-goods`` with
``{"lang": "UA", "cats": [<id>], "description_photo": 0}`` returns
``content.goods[].params[]`` — the real technical characteristics that the
price feed only approximates with a handful of ``ext_cols``.

The fixture below is a verbatim excerpt of a real response (values shortened),
so parsing is pinned to the actual wire format rather than an invented one.
No network access and no credentials are needed.

Two behaviours matter most and are easy to get wrong:

* ``cats`` is effectively REQUIRED. Omitting it — or sending ``[]`` — does not
  fail, it silently returns the ENTIRE catalog (~28 MB, ~6,700 goods, ~60-75 s
  measured live), which would stall an import. The client must refuse it.
* An unknown category id is NOT an error: the API answers ``status="ok"`` with
  an empty ``goods`` list.
"""

import pytest

from app.imports.yugcontract import (
    CONTENT_GOODS_PATH,
    YUGContractClient,
    YUGContractError,
)

# Verbatim excerpt of a real get-content-goods response (values shortened).
REAL_ENVELOPE = {
    "method": "/api/catalog/get-content-goods",
    "status": "ok",
    "error": None,
    "content": {
        "date": "2026-09-28T01:36:52.535Z",
        "lang": "UA",
        "goods": [
            {
                "id": 7224065,
                "categoryId": 51,
                "name": "Картка пам'ятi Kingston microSDXC 128Gb Canvas Select",
                "brand": "KINGSTON",
                "artikul": "SDCS3/128GB",
                "EAN": "0740617348453",
                "description": "<div class=\"bootstrap-style\">...</div>",
                "params": [
                    {"name": "Тип", "value": "microSDXC", "id": 26713,
                     "rozetka_id": 0, "is_multiple": True},
                    {"name": "Об'єм пам'яті", "value": "128 ГБ", "id": 24383,
                     "rozetka_id": 0, "is_multiple": True},
                    {"name": "Клас швидкості", "value": "10, UHS-I (U1)",
                     "id": 41181, "rozetka_id": 0, "is_multiple": True},
                    {"name": "Клас відеозапису", "value": "V10", "id": 43207,
                     "rozetka_id": 0, "is_multiple": True},
                    {"name": "Швидкість зчитування", "value": "До 150 МБ/с",
                     "id": 28172, "rozetka_id": 0, "is_multiple": False},
                    {"name": "В комплекті", "value": "Адаптер", "id": 43209,
                     "rozetka_id": 0, "is_multiple": True},
                ],
                "pictures": [
                    "https://b2b.yugcontract.ua/fileslibrary/products/1/2.jpg",
                ],
            },
            {
                "id": 6567293, "categoryId": 490,
                "name": "Холодильник Gorenje NRK 6202 AXL4",
                "brand": "GORENJE", "artikul": "NRK6202AXL4", "EAN": "3830...",
                "description": "<div>...</div>",
                "params": [
                    {"name": "Тип холодильника", "value": "Двокамерний",
                     "id": 39001, "rozetka_id": 0, "is_multiple": True},
                ],
                "pictures": [],
            },
        ],
    },
}


def _client(envelope):
    """A client whose _request returns `envelope` and records its arguments.

    Accepts either a full response envelope (``{"content": {...}}``) or a bare
    ``content`` dict, so a test can state just the shape it cares about.
    """
    c = YUGContractClient()
    calls = []

    if isinstance(envelope, dict) and "content" in envelope:
        content = envelope["content"]
    else:
        content = envelope or {}

    def fake_request(method, path, json_body=None, timeout=None):
        calls.append({"method": method, "path": path, "body": json_body,
                      "timeout": timeout})
        return content or {}

    c._request = fake_request
    c._calls = calls
    return c



class TestGetContentGoodsRequest:
    def test_posts_to_the_documented_endpoint(self):
        c = _client(REAL_ENVELOPE)
        c.get_content_goods_page([51])
        assert c._calls[0]["path"] == CONTENT_GOODS_PATH
        assert c._calls[0]["method"] == "POST"

    def test_sends_the_documented_body(self):
        c = _client(REAL_ENVELOPE)
        c.get_content_goods_page([51])
        assert c._calls[0]["body"] == {
            "lang": "UA", "cats": [51], "description_photo": 0,
        }

    def test_passes_lang_and_description_photo_through(self):
        c = _client(REAL_ENVELOPE)
        c.get_content_goods_page([51], lang="RU", description_photo=1)
        assert c._calls[0]["body"] == {
            "lang": "RU", "cats": [51], "description_photo": 1,
        }

    def test_multiple_categories_go_in_one_request(self):
        c = _client(REAL_ENVELOPE)
        c.get_content_goods_page([51, 490])
        assert c._calls[0]["body"]["cats"] == [51, 490]

    def test_uses_the_generous_content_timeout(self):
        c = _client(REAL_ENVELOPE)
        c.get_content_goods_page([51])
        assert c._calls[0]["timeout"] == c.content_timeout
        assert c.content_timeout[1] >= c.timeout[1]

    def test_tuple_input_is_accepted_and_normalised(self):
        c = _client(REAL_ENVELOPE)
        c.get_content_goods_page((51,))
        assert c._calls[0]["body"]["cats"] == [51]


class TestGetContentGoodsGuards:
    """``cats`` is required — an empty list silently downloads the whole catalog."""

    @pytest.mark.parametrize("empty", [[], (), None])
    def test_empty_cats_is_refused(self, empty):
        c = _client(REAL_ENVELOPE)
        with pytest.raises(YUGContractError, match="28 МБ"):
            c.get_content_goods_page(empty)
        assert c._calls == [], "no request may be sent for an unbounded download"

    def test_non_list_cats_is_refused(self):
        c = _client(REAL_ENVELOPE)
        with pytest.raises(YUGContractError, match="списком"):
            c.get_content_goods_page(51)
        assert c._calls == []

    def test_bogus_category_returns_empty_not_an_error(self):
        """The API answers status=ok with goods=[] for an unknown category."""
        c = _client({"goods": []})
        assert c.get_content_goods_page([9999999]) == []


class TestGetContentGoodsParsing:
    def test_returns_goods_from_content(self):
        c = _client(REAL_ENVELOPE)
        goods = c.get_content_goods_page([51])
        assert len(goods) == 2
        assert goods[0]["id"] == 7224065

    def test_exposes_the_technical_params(self):
        c = _client(REAL_ENVELOPE)
        params = c.get_content_goods_page([51])[0]["params"]
        assert len(params) == 6
        assert {p["name"] for p in params} == {
            "Тип", "Об'єм пам'яті", "Клас швидкості",
            "Клас відеозапису", "Швидкість зчитування", "В комплекті",
        }

    def test_param_id_is_the_attribute_identity(self):
        """``id`` is the stable key; the name is reused across categories."""
        c = _client(REAL_ENVELOPE)
        params = c.get_content_goods_page([51])[0]["params"]
        by_id = {p["id"]: p for p in params}
        assert by_id[24383]["name"] == "Об'єм пам'яті"
        assert by_id[24383]["value"] == "128 ГБ"
        # "Тип" carries a different id under the memory-card and bag categories
        assert by_id[26713]["value"] == "microSDXC"

    def test_param_values_are_plain_strings(self):
        c = _client(REAL_ENVELOPE)
        for p in c.get_content_goods_page([51])[0]["params"]:
            assert isinstance(p["value"], str)

    def test_is_multiple_flag_is_preserved(self):
        c = _client(REAL_ENVELOPE)
        params = {p["id"]: p for p in c.get_content_goods_page([51])[0]["params"]}
        assert params[28172]["is_multiple"] is False
        assert params[26713]["is_multiple"] is True

    def test_good_without_params_does_not_break_parsing(self):
        c = _client({"goods": [{"id": 1, "categoryId": 9, "name": "x"}]})
        goods = c.get_content_goods_page([9])
        assert len(goods) == 1 and "params" not in goods[0]

    def test_missing_goods_key_yields_empty_list(self):
        c = _client({"date": "2026-01-01"})
        assert c.get_content_goods_page([51]) == []

    def test_single_good_object_is_normalised_to_a_list(self):
        c = _client({"goods": {"id": 5, "categoryId": 3}})
        assert c.get_content_goods_page([3]) == [{"id": 5, "categoryId": 3}]

    def test_content_as_bare_array_is_tolerated(self):
        c = _client({"goods": [{"id": 7}]})
        assert c.get_content_goods_page([1])[0]["id"] == 7


class TestGetContentGoodsBatching:
    """Mirrors ``get_price``: one chunk per requested category."""

    def test_yields_one_chunk_per_category(self):
        c = _client(REAL_ENVELOPE)
        list(c.get_content_goods([51, 490]))
        assert [call["body"]["cats"] for call in c._calls] == [[51], [490]]

    def test_empty_category_yields_nothing(self):
        c = _client({"goods": []})
        assert list(c.get_content_goods([9999999])) == []

    def test_no_categories_never_calls_the_api(self):
        c = _client(REAL_ENVELOPE)
        assert list(c.get_content_goods([])) == []
        assert c._calls == []
