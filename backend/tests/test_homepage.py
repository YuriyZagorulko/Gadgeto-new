"""Unit tests for the public homepage aggregate endpoint."""

from app.api.v1.homepage import get_homepage


class FakeCursor:
    def __init__(self, responses):
        self.responses = list(responses)
        self.queries = []

    def execute(self, sql, params=None):
        self.queries.append(" ".join(sql.split()))

    def fetchall(self):
        return self.responses.pop(0)


def test_homepage_returns_algorithmic_sections_and_preserves_recommended_order():
    cursor = FakeCursor([
        [{"id": 9, "image": "/media/hero.jpg", "title": "Hero", "subtitle": None,
          "button_text": "Open", "url": "/catalog", "sort_order": 0}],
        [{"product_id": 2}, {"product_id": 1}],
        [
            {"id": 1, "name": "One", "slug": "one", "price": 100},
            {"id": 2, "name": "Two", "slug": "two", "price": 200},
        ],
        [{"id": 3, "name": "New", "slug": "new", "price": 300}],
        [{"id": 4, "name": "Offer", "slug": "offer", "price": 400,
          "old_price": 500, "discount_percent": 20}],
        [{"id": 7, "name": "Brand", "slug": "brand", "logo": "",
          "product_count": 12}],
    ])

    result = get_homepage(cursor)

    assert set(result) == {
        "slides", "recommended", "new_arrivals", "special_offers", "popular_brands"
    }
    assert [item["id"] for item in result["recommended"]] == [2, 1]
    assert result["special_offers"][0]["discount_percent"] == 20
    assert result["popular_brands"][0]["product_count"] == 12

    offer_query = cursor.queries[4]
    assert "p.old_price > p.price" in offer_query
    assert "AND p.stock_status" not in offer_query
    brand_query = cursor.queries[5]
    assert "COUNT(p.id) AS product_count" in brand_query
    assert "GROUP BY b.id" in brand_query


def test_homepage_handles_empty_recommended_without_extra_query():
    cursor = FakeCursor([
        [],
        [],
        [{"id": 3, "name": "New", "slug": "new", "price": 300}],
        [],
        [],
    ])

    result = get_homepage(cursor)

    assert result["recommended"] == []
    assert result["special_offers"] == []
    assert result["popular_brands"] == []
    assert len(cursor.queries) == 5
