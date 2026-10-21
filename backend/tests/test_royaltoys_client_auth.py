"""Royal Toys browser login helpers (no live Playwright)."""
from app.suppliers.royaltoys import client as rt_client


def test_auth_url_uses_ukrainian_locale_path():
    assert rt_client._AUTH_URL == "https://royaltoys.com.ua/ua/auth/email/"


def test_login_flow_posts_to_json_email_endpoint():
    src = open(rt_client.__file__, encoding="utf-8").read()
    assert "_LOGIN_EMAIL_URL" in src
    assert "context.request.post" in src
    assert "_assert_export_session" in src
    assert "_click_export_button" in src
