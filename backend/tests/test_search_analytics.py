"""Storefront search analytics: one event per executed search, admin report."""
import hashlib
import uuid

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

from app.api.v1.catalog_new import list_products, search_products
from app.main import app
from app.search.analytics import prepare_search_query, record_search_event

client = TestClient(app)


class _Cursor:
    def execute(self, sql, params=None):
        self.sql = sql

    def fetchone(self):
        return {"count": 0}

    def fetchall(self):
        return []

    class connection:
        @staticmethod
        def close():
            pass


@pytest.fixture
def token(db_cursor, db_connection):
    mark = "pytestsa" + uuid.uuid4().hex[:10]
    yield mark
    db_connection.rollback()
    db_cursor.execute(
        "DELETE FROM search_events WHERE query_normalized LIKE %s",
        (f"%{mark}%",),
    )
    db_connection.commit()


def _count(db_cursor, db_connection, mark):
    db_connection.commit()
    db_cursor.execute(
        "SELECT COUNT(*) AS c FROM search_events WHERE query_normalized LIKE %s",
        (f"%{mark}%",),
    )
    return db_cursor.fetchone()["c"]


def _session(db_cursor, db_connection, role, email):
    db_cursor.execute(
        "INSERT INTO users (email, password_hash, full_name, role, status, created_at, updated_at) "
        "VALUES (%s, 'hash', 'Search Admin', %s, 'ACTIVE', NOW(), NOW()) RETURNING id",
        (email, role),
    )
    user_id = db_cursor.fetchone()["id"]
    raw = "search-analytics-" + uuid.uuid4().hex
    db_cursor.execute(
        "INSERT INTO sessions (user_id, token_hash, expires_at, created_at, updated_at) "
        "VALUES (%s, %s, NOW() + INTERVAL '1 day', NOW(), NOW())",
        (user_id, hashlib.sha256(raw.encode()).hexdigest()),
    )
    db_connection.commit()
    return raw, user_id


@pytest.fixture
def admin_headers(db_cursor, db_connection):
    email = f"search-admin-{uuid.uuid4().hex[:8]}@example.com"
    raw, user_id = _session(db_cursor, db_connection, "ADMIN", email)
    yield {"Authorization": f"Bearer {raw}"}
    db_connection.rollback()
    db_cursor.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
    db_cursor.execute("DELETE FROM users WHERE id = %s", (user_id,))
    db_connection.commit()


def test_prepare_groups_case_and_spaces_and_redacts_contacts():
    display, normalized = prepare_search_query("  iPhone   15 ")
    assert display == "iPhone 15"
    assert normalized == "iphone 15"
    assert prepare_search_query("   ") is None
    assert prepare_search_query("buyer@example.com") == ("[email]", "[email]")
    redacted, key = prepare_search_query("iphone buyer@example.com")
    assert redacted == "iphone [email]"
    assert "buyer@" not in redacted
    phone, phone_key = prepare_search_query("+380501234567")
    assert phone == "[phone]"
    assert phone_key == "[phone]"
    assert "380" not in phone


def test_header_mobile_and_search_page_are_recorded(db_cursor, db_connection, token):
    phrase = token + " header"
    for source, text in (
        ("header", phrase),
        ("mobile", token + " mobile"),
        ("search_page", token + " page"),
    ):
        response = client.get(
            "/api/v1/products",
            params={"q": text, "search_source": source, "page": 1, "page_size": 1},
        )
        assert response.status_code == 200
    db_connection.commit()
    db_cursor.execute(
        "SELECT source, query_text FROM search_events WHERE query_normalized LIKE %s ORDER BY id",
        (f"%{token}%",),
    )
    rows = db_cursor.fetchall()
    assert [row["source"] for row in rows] == ["header", "mobile", "search_page"]
    assert rows[0]["query_text"] == phrase


def test_navigation_records_one_event_and_suggestions_do_not(db_cursor, db_connection, token):
    phrase = token + " once"
    for partial in (phrase[:12], phrase[:14], phrase):
        suggest = client.get("/api/v1/search", params={"q": partial, "page": 1, "page_size": 8})
        assert suggest.status_code == 200
    opened = client.get(
        "/api/v1/products",
        params={"q": phrase, "search_source": "header", "page": 1, "page_size": 1},
    )
    assert opened.status_code == 200
    page_two = client.get(
        "/api/v1/products",
        params={"q": phrase, "search_source": "header", "page": 2, "page_size": 1},
    )
    assert page_two.status_code == 200
    follow_up = client.get("/api/v1/products", params={"q": phrase, "page": 1, "page_size": 1})
    assert follow_up.status_code == 200
    assert _count(db_cursor, db_connection, token) == 1


def test_blank_query_is_not_stored(db_cursor, db_connection):
    db_cursor.execute("SELECT COUNT(*) AS c FROM search_events")
    before = db_cursor.fetchone()["c"]
    response = client.get(
        "/api/v1/products",
        params={"q": "   ", "search_source": "header", "page": 1, "page_size": 1},
    )
    assert response.status_code == 200
    unknown = client.get(
        "/api/v1/products",
        params={"q": "pytestsa-ignored", "search_source": "bot", "page": 1, "page_size": 1},
    )
    assert unknown.status_code == 200
    db_connection.commit()
    db_cursor.execute("SELECT COUNT(*) AS c FROM search_events")
    assert db_cursor.fetchone()["c"] == before


def test_search_still_returns_when_analytics_write_fails(monkeypatch):
    def boom(raw, source):
        raise RuntimeError("analytics down")

    monkeypatch.setattr("app.api.v1.catalog_new.record_search_event", boom)
    result = list_products(
        request=type("Req", (), {"query_params": QueryParams("")})(),
        page=1,
        page_size=1,
        category=None,
        brand=None,
        price_min=None,
        price_max=None,
        q="ssd",
        in_stock=None,
        sort=None,
        search_source="header",
        cur=_Cursor(),
    )
    assert result["page"] == 1
    assert "items" in result
    search_products(q="s", page=1, page_size=8, cur=_Cursor())
    search_products(q="ss", page=1, page_size=8, cur=_Cursor())
    search_products(q="ssd", page=1, page_size=8, cur=_Cursor())


def test_same_phrase_groups_and_period_pagination_and_history(
    db_cursor, db_connection, token, admin_headers
):
    variants = (f"  {token.upper()}  Phone ", f"{token}   phone", f"{token} Phone")
    for text in variants:
        assert record_search_event(text, "header") is True
    assert record_search_event(token + " other", "mobile") is True
    db_cursor.execute(
        """
        INSERT INTO search_events (query_text, query_normalized, source, created_at, updated_at)
        VALUES (%s, %s, 'search_page', NOW() - INTERVAL '40 days', NOW() - INTERVAL '40 days')
        """,
        (token + " old", token + " old"),
    )
    db_connection.commit()

    grouped = client.get(
        "/api/v1/admin/search",
        headers=admin_headers,
        params={"period": "30d", "q": token, "sort": "count", "order": "desc", "per_page": 10},
    )
    assert grouped.status_code == 200
    body = grouped.json()
    phone = next(item for item in body["items"] if item["query_normalized"] == f"{token} phone")
    assert phone["search_count"] == 3
    assert phone["sources"] == ["header"]
    assert phone["query_text"] == f"{token} Phone"
    assert body["total"] == 2

    page = client.get(
        "/api/v1/admin/search",
        headers=admin_headers,
        params={"period": "30d", "q": token, "sort": "count", "order": "desc", "page": 1, "per_page": 1},
    )
    assert page.status_code == 200
    first = page.json()
    assert len(first["items"]) == 1
    assert first["total"] == 2
    assert first["items"][0]["search_count"] == 3

    second = client.get(
        "/api/v1/admin/search",
        headers=admin_headers,
        params={"period": "30d", "q": token, "sort": "count", "order": "desc", "page": 2, "per_page": 1},
    )
    assert second.status_code == 200
    assert second.json()["items"][0]["query_normalized"] == f"{token} other"

    by_last = client.get(
        "/api/v1/admin/search",
        headers=admin_headers,
        params={"period": "30d", "q": token, "sort": "last", "order": "asc", "per_page": 10},
    )
    assert by_last.status_code == 200
    assert by_last.json()["items"][0]["search_count"] == 3

    week = client.get(
        "/api/v1/admin/search",
        headers=admin_headers,
        params={"period": "7d", "q": token, "per_page": 10},
    )
    assert week.status_code == 200
    week_body = week.json()
    assert week_body["total"] == 2
    assert all(item["query_normalized"] != f"{token} old" for item in week_body["items"])

    history = client.get(
        "/api/v1/admin/search/events",
        headers=admin_headers,
        params={"normalized": f"{token} phone", "period": "30d", "page": 1, "per_page": 2},
    )
    assert history.status_code == 200
    history_body = history.json()
    assert history_body["total"] == 3
    assert len(history_body["items"]) == 2
    assert {row["source"] for row in history_body["items"]} == {"header"}
    page_two = client.get(
        "/api/v1/admin/search/events",
        headers=admin_headers,
        params={"normalized": f"{token} phone", "period": "30d", "page": 2, "per_page": 2},
    )
    assert page_two.status_code == 200
    assert len(page_two.json()["items"]) == 1


def test_non_admin_cannot_read_the_report(db_cursor, db_connection):
    anonymous = client.get("/api/v1/admin/search")
    assert anonymous.status_code == 401
    email = f"search-customer-{uuid.uuid4().hex[:8]}@example.com"
    raw, user_id = _session(db_cursor, db_connection, "CUSTOMER", email)
    try:
        denied = client.get("/api/v1/admin/search", headers={"Authorization": f"Bearer {raw}"})
        assert denied.status_code == 403
    finally:
        db_connection.rollback()
        db_cursor.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
        db_cursor.execute("DELETE FROM users WHERE id = %s", (user_id,))
        db_connection.commit()
