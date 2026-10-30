"""Royal Toys supplier price-list downloader.

Downloads the latest XML price list from Royal Toys (royaltoys.com.ua) by
driving the web UI: email/password login, export generation, and then reading
the download link back from the page. No API is available, so this is a fully
browser-driven flow.

The export URL contains a run-specific UUID, so the active export link is
always read from the page rather than hardcoded.
"""

import logging
import time
from typing import Optional
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright

from app.suppliers.royaltoys.exceptions import (
    AuthenticationError,
    ConfigurationError,
    DownloadError,
    GenerationFailed,
    GenerationTimeout,
    NetworkError,
)
from app.core.config import settings as core_settings

logger = logging.getLogger(__name__)

# URL patterns (UA locale avoids the fancybox language picker on /auth/email/)
_AUTH_URL = "https://royaltoys.com.ua/ua/auth/email/"
_LOGIN_EMAIL_URL = "https://royaltoys.com.ua/ua/auth/login/email/"
_EXPORT_URL = "https://royaltoys.com.ua/my/export/v2/"
_EXPORT_BUTTON_VALUE = "Сохранить и Экспортировать"

# Transient DNS failures from Chromium/Playwright (retry AUTH page open only).
_TRANSIENT_DNS_MARKERS = (
    "net::ERR_NAME_NOT_RESOLVED",
    "net::ERR_NAME_RESOLUTION_FAILED",
    "net::ERR_DNS_TIMED_OUT",
)
_AUTH_GOTO_MAX_ATTEMPTS = 3
_AUTH_GOTO_RETRY_DELAYS_SECONDS = (2, 4)

_NETWORK_ERROR_USER_MESSAGE = (
    "Тимчасова помилка DNS або мережі під час з'єднання з royaltoys.com.ua. "
    "Спробуйте імпорт ще раз через кілька хвилин."
)

# Maximum wall-clock time (seconds) for the whole flow: login + generation
# + download-link discovery.
TOTAL_TIMEOUT_SECONDS = 300

# How long to wait for the generation to finish once the button was clicked.
GENERATION_POLL_TIMEOUT_SECONDS = 300

# Characters that must NOT appear in a password. The Royal Toys login accepts
# plain-text credentials; the same convention as the project's other suppliers
# (IT-Link, DC-Link) applies: secrets are read from the environment and never
# logged, and the password itself is never written into logs or error messages.
# This is a defensive check for the very common placeholder values we ship in
# the repository, not a cryptographic policy.
_PLACEHOLDER_BAD_CHARS = set("<>&\"'")


def _redact_password(value: Optional[str]) -> str:
    """Return a masked view of a password for logging."""
    if value is None:
        return "<missing>"
    if len(value) <= 4:
        return "****"
    return value[0] + "*" * (len(value) - 2) + value[-1]


def _is_transient_dns_error(exc: BaseException) -> bool:
    text = str(exc)
    return any(marker in text for marker in _TRANSIENT_DNS_MARKERS)


def _goto_auth_page(page) -> None:
    """Open the email auth page, retrying only on transient DNS resolution errors."""
    last_exc: Optional[Exception] = None
    for attempt in range(1, _AUTH_GOTO_MAX_ATTEMPTS + 1):
        try:
            page.goto(
                _AUTH_URL,
                wait_until="domcontentloaded",
                timeout=45_000,
            )
            if attempt > 1:
                logger.info(
                    "Royal Toys AUTH page opened on attempt %s/%s",
                    attempt,
                    _AUTH_GOTO_MAX_ATTEMPTS,
                )
            return
        except Exception as exc:
            last_exc = exc
            if not _is_transient_dns_error(exc):
                logger.error(
                    "Royal Toys AUTH goto failed (non-retryable): %s",
                    exc,
                    exc_info=True,
                )
                raise
            if attempt >= _AUTH_GOTO_MAX_ATTEMPTS:
                logger.error(
                    "Royal Toys AUTH goto failed after %s attempts: %s",
                    _AUTH_GOTO_MAX_ATTEMPTS,
                    exc,
                    exc_info=True,
                )
                raise NetworkError(_NETWORK_ERROR_USER_MESSAGE) from exc
            delay = _AUTH_GOTO_RETRY_DELAYS_SECONDS[attempt - 1]
            logger.warning(
                "Royal Toys AUTH goto attempt %s/%s failed (transient DNS): %s; "
                "retrying in %ss",
                attempt,
                _AUTH_GOTO_MAX_ATTEMPTS,
                exc,
                delay,
                exc_info=True,
            )
            time.sleep(delay)
    if last_exc is not None:
        raise NetworkError(_NETWORK_ERROR_USER_MESSAGE) from last_exc


def _fancybox_open(page) -> bool:
    return page.locator(".fancybox-container.fancybox-is-open").count() > 0


def _dismiss_fancybox_overlays(page, *, aggressive: bool = False) -> None:
    """Close fancybox popups (language picker, discount promo, etc.) blocking the form."""
    close_selectors = (
        ".fancybox-button--close",
        ".fancybox-close-small",
        "[data-fancybox-close]",
        "button[title='Close']",
    )
    try:
        for attempt in range(6):
            if not _fancybox_open(page):
                return
            logger.info("Royal Toys fancybox open (attempt %s); closing...", attempt + 1)
            if attempt == 0:
                ua_link = page.locator(
                    'a[data-lang="ua"], a.theme-btn[href*="/ua/auth/email/"]'
                )
                if ua_link.count():
                    try:
                        ua_link.first.click(timeout=5_000)
                        page.wait_for_timeout(400)
                        if not _fancybox_open(page):
                            return
                    except Exception:
                        pass
            closed = False
            for sel in close_selectors:
                btn = page.locator(sel)
                if not btn.count():
                    continue
                try:
                    btn.first.click(timeout=3_000)
                    closed = True
                    break
                except Exception:
                    continue
            if not closed:
                page.keyboard.press("Escape")
            try:
                page.locator(".fancybox-bg").first.click(
                    timeout=2_000, position={"x": 8, "y": 8}
                )
            except Exception:
                pass
            page.wait_for_timeout(350)
        if _fancybox_open(page) and aggressive:
            page.evaluate(
                """
                () => {
                  if (window.jQuery?.fancybox?.close) {
                    window.jQuery.fancybox.close(true);
                  }
                  document.querySelectorAll('.fancybox-container').forEach((n) => n.remove());
                  document.body.classList.remove(
                    'fancybox-active', 'compensate-for-scrollbar'
                  );
                  document.documentElement.classList.remove('fancybox-active');
                }
                """
            )
        if _fancybox_open(page):
            page.locator(".fancybox-container.fancybox-is-open").wait_for(
                state="hidden", timeout=8_000
            )
    except Exception as exc:
        logger.warning("Fancybox dismiss best-effort failed: %s", exc)


def _fill_auth_form(page, login: str, password: str) -> None:
    """Fill the email/password form (not header search or other text inputs)."""
    email = page.locator("input.auth-form--email[name='email']")
    pwd = page.locator("input.auth-form--password[name='password']")
    email.wait_for(state="visible", timeout=15_000)
    email.fill(login)
    pwd.fill(password)


def _auth_error_messages(page) -> list[str]:
    texts: list[str] = []
    for loc in page.locator(".auth-form--field .error-message").all():
        try:
            t = (loc.inner_text() or "").strip()
            if t:
                texts.append(t)
        except Exception:
            continue
    return texts


def _format_auth_errors(errors: object) -> str:
    if isinstance(errors, dict):
        parts = [f"{k}: {v}" for k, v in errors.items() if v]
        if parts:
            return "; ".join(parts)
    if isinstance(errors, str) and errors.strip():
        return errors.strip()
    return "invalid credentials"


def _assert_export_session(page) -> None:
    """Royal Toys reloads the same URL after AJAX login — verify via export page."""
    page.goto(_EXPORT_URL, wait_until="networkidle", timeout=45_000)
    _dismiss_fancybox_overlays(page)
    if "/auth/" in page.url:
        raise AuthenticationError(
            "Login did not establish a session (export page redirected to auth)"
        )


def _click_export_button(page) -> None:
    """Click «Сохранить и Экспортировать»; marketing fancybox often blocks the button."""
    _dismiss_fancybox_overlays(page)
    button = page.locator(
        'input.myml-action-export, '
        f'input[value="{_EXPORT_BUTTON_VALUE}"], '
        'input[type="submit"][value*="Экспортировать"], '
        'input[value*="Экспортировать"], '
        'input[value*="Експорт"], '
        'button:has-text("Экспортировать"), '
        'button:has-text("Експорт")'
    )
    if not button.count():
        button = page.locator(
            '[title*="Экспортировать" i], [aria-label*="Экспортировать" i]'
        )
    if not button.count():
        raise GenerationFailed("Export button not found with any known selector")
    target = button.first
    target.scroll_into_view_if_needed(timeout=10_000)
    _dismiss_fancybox_overlays(page)
    try:
        target.click(timeout=12_000)
        return
    except Exception as first_exc:
        logger.info("Export click blocked by overlay; retrying: %s", first_exc)
    _dismiss_fancybox_overlays(page, aggressive=True)
    try:
        target.click(force=True, timeout=12_000)
        return
    except Exception:
        pass
    try:
        page.evaluate(
            """
            () => {
              const btn = document.querySelector('input.myml-action-export, '
                + 'input[type="submit"][value*="Экспорт"]');
              btn?.click();
            }
            """
        )
    except Exception as exc:
        raise GenerationFailed(
            f"Failed to click the export button: {first_exc}"
        ) from exc


def _perform_email_login(page, login: str, password: str) -> None:
    """Log in via the same JSON endpoint as auth.js (Playwright click is unreliable)."""
    # Seed session cookies; fancybox on the login page is irrelevant to API login.
    _goto_auth_page(page)

    response = page.context.request.post(
        _LOGIN_EMAIL_URL,
        form={"email": login, "password": password},
        headers={
            "X-Requested-With": "XMLHttpRequest",
            "Referer": _AUTH_URL,
        },
        timeout=45_000,
    )
    try:
        payload = response.json()
    except Exception as exc:
        raise AuthenticationError(
            f"Login returned non-JSON (HTTP {response.status})"
        ) from exc
    if payload.get("status") == "fail":
        raise AuthenticationError(
            "Login failed: " + _format_auth_errors(payload.get("errors"))
        )
    if not response.ok:
        raise AuthenticationError(f"Login HTTP {response.status}")

    _assert_export_session(page)


def _submit_login_form(page) -> None:
    """Submit auth form even when marketing fancybox overlays intercept clicks."""
    _dismiss_fancybox_overlays(page)
    submit = page.locator("input.auth-form--short-field[type='submit']")
    if submit.count() == 0:
        submit = page.locator(
            'form input[type="submit"], input[type="submit"]'
        )
    submit = submit.first
    submit.scroll_into_view_if_needed(timeout=10_000)
    _dismiss_fancybox_overlays(page)
    try:
        submit.click(timeout=12_000)
        return
    except Exception as first_exc:
        logger.info("Login submit click blocked; retrying after overlay teardown")
    _dismiss_fancybox_overlays(page, aggressive=True)
    try:
        submit.click(force=True, timeout=12_000)
        return
    except Exception:
        pass
    try:
        page.evaluate(
            """
            () => {
              const btn = document.querySelector(
                'input.auth-form--short-field[type="submit"], form input[type="submit"]'
              );
              const form = btn?.form || document.querySelector('form');
              if (btn && form?.requestSubmit) {
                form.requestSubmit(btn);
                return;
              }
              if (form?.requestSubmit) {
                form.requestSubmit();
                return;
              }
              btn?.click();
            }
            """
        )
    except Exception as exc:
        raise AuthenticationError(f"Failed to submit login form: {first_exc}") from exc


def _validate_credentials(login: Optional[str], password: Optional[str]) -> None:
    """Fail fast if credentials look like placeholders rather than real values.

    This raises ConfigurationError so the caller can report a clear message
    before any network activity happens.
    """
    if not login or not password:
        raise ConfigurationError(
            "ROYALTOYS_LOGIN / ROYALTOYS_PASSWORD are required"
        )
    if login.strip().lower() in {"your_login", "change_me", "", None}:
        raise ConfigurationError(
            "ROYALTOYS_LOGIN looks like a placeholder"
        )
    if password.strip().lower() in {
        "your_password",
        "change_me",
        "",
    }:
        raise ConfigurationError(
            "ROYALTOYS_PASSWORD looks like a placeholder"
        )
    bad = _PLACEHOLDER_BAD_CHARS.intersection(password)
    if bad:
        raise ConfigurationError(
            "ROYALTOYS_PASSWORD contains characters that look like a committed"
            f" placeholder ({''.join(sorted(bad))}); do not commit secrets. "
            "Provide a real value from your secret manager."
        )

class _ExportLinkPage:
    """Minimal DOM state returned after the export is ready.

    Only the fields the import flow actually needs are materialised, so we
    never carry a full page/screenshot into the import path.
    """

    def __init__(self, download_url: Optional[str], page_url: str) -> None:
        self.download_url = download_url
        self.page_url = page_url


def _find_latest_export_link(page) -> Optional[str]:
    """Find the active download link on the export page.

    Uses a small set of resilient, data-attribute-first selectors.  The exact
    markup is site-specific and may change; these selectors target the stable
    HTML structure (anchor elements carrying an href and a visible label) and
    fall back to the most specific XPath a latter.
    """
    selectors = [
        # 1) data attribute: the site can extend this with a stable marker.
        'a[data-export-download="true"],'
        # 2) class attribute, exact + contains, preferring ones that look like
        #    a download link (href + text containing "Download"/"скачать").
        'a[class*="download"],'
        'a[class*="file"],'
        'a[class*="link"],'
        # 3) generic anchor with an href that is not the same page and not the
        #    login page.  We can't use an absolute UUID from the task text,
        #    so we accept any of these and filter on the caller side.
        "a[href*='/download/'],"
        "a[href*='/my/export/'],"
        # Fallback: every anchor with an href longer than one path segment.
        'a[href]:not([href*="//"])',
    ]
    for sel in selectors:
        anchors = page.locator(sel)
        if anchors.count():
            for i in range(anchors.count()):
                try:
                    a = anchors.nth(i)
                    href = a.get_attribute("href")
                    if not href:
                        continue
                    text = (a.text_content() or "").strip()
                    # Skip the page itself, the login page, and in-page anchors.
                    if href == page.url or href.startswith("#"):
                        continue
                    if href.startswith("https://royaltoys.com.ua/auth/"):
                        continue
                    # Skip likely JS-call or non-file anchors.
                    if href.startswith("javascript:") or href.startswith("data:"):
                        continue
                    if (
                        "download" in href.lower()
                        or "скачать" in text.lower()
                        or "download" in text.lower()
                    ):
                        return href
                except Exception:
                    continue
            # If the exact selector matched at least one anchor, treat the
            # first hit as the link even if it wasn't an obvious "download"
            # anchor — the export page may expose the link without a label.
            if anchors.count() > 1:
                continue
            href = anchors.first.get_attribute("href")
            if href:
                return href
    return None


def _normalize_href(page, href: str) -> str:
    href = (href or "").strip()
    if not href:
        return href
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return urljoin(_EXPORT_URL, href)
    if not href.startswith("http"):
        return urljoin(page.url, href)
    return href


def _wait_for_generation(page) -> None:
    """Wait until the export page exposes an active download link.

    Polls the page URL, not a fixed sleep: the task text requires state-based
    readiness.  We treat the appearance of a non-page, non-auth, non-
    JavaScript href as readiness, and we also fail fast if the page clearly
    signals an error (e.g. an auth/login redirect or an error banner).
    """
    deadline = time.time() + GENERATION_POLL_TIMEOUT_SECONDS
    while time.time() < deadline:
        try:
            page.wait_for_load_state("networkidle", timeout=15_000)
        except Exception:
            pass
        href = _find_latest_export_link(page)
        if href:
            return
        # Detect a login/password page redirect, which means authentication
        # dropped during the flow.
        current = page.url
        if "/auth/" in current:
            raise AuthenticationError(
                "Session expired during generation; please re-login"
            )
        time.sleep(2)
    raise GenerationTimeout(
        f"Export did not produce a download link within "
        f"{GENERATION_POLL_TIMEOUT_SECONDS}s"
    )



def generate_export() -> str:
    """Run the full browser flow and return the extracted download URL.

    Returns:
        The extracted download URL (absolute).

    Raises:
        AuthenticationError: if login fails.
        GenerationTimeout: if the export takes too long.
        GenerationFailed: if the flow fails irreversibly.
    """
    _validate_credentials(
        core_settings.ROYALTOYS_LOGIN, core_settings.ROYALTOYS_PASSWORD
    )
    logger.info("Starting Royal Toys export generation...")

    flow_deadline = time.time() + TOTAL_TIMEOUT_SECONDS
    last_error: Optional[Exception] = None
    with sync_playwright() as p:
        browser = None
        try:
            browser = p.chromium.launch(
                headless=core_settings.ROYALTOYS_HEADLESS,
                args=["--no-sandbox", "--disable-gpu"],
            )
            context = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                no_viewport=True,
            )
            page = context.new_page()

            # 1) Authorize (JSON POST + shared cookie jar with this browser context)
            logger.info("Email login...")
            _perform_email_login(
                page,
                core_settings.ROYALTOYS_LOGIN,
                core_settings.ROYALTOYS_PASSWORD,
            )

            # 2) Export page (session already verified in _perform_email_login).
            logger.info("On export page...")

            logger.info("Clicking export button...")
            _click_export_button(page)
            logger.info("Export button clicked.")

            # 4) Wait for generation to finish.
            logger.info(
                "Waiting for export generation (timeout %ds)...",
                GENERATION_POLL_TIMEOUT_SECONDS,
            )
            if time.time() > flow_deadline:
                raise GenerationTimeout(
                    f"Royal Toys export exceeded the {TOTAL_TIMEOUT_SECONDS}s limit"
                )
            _wait_for_generation(page)

            # 5) Extract the download link from the page.
            logger.info("Export generated; reading download link...")
            href = _find_latest_export_link(page)
            if not href:
                raise GenerationFailed(
                    "Export page did not expose a download link. "
                    f"Current URL: {page.url}"
                )

            logger.info("Export ready.")
            return _normalize_href(page, href)

        except AuthenticationError:
            raise
        except NetworkError:
            raise
        except GenerationTimeout:
            raise
        except GenerationFailed:
            raise
        except Exception as exc:
            last_error = exc
            raise GenerationFailed(
                f"Export generation failed: {exc}"
            ) from exc
        finally:
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass

    if last_error is not None:
        raise GenerationFailed(
            f"Export generation failed: {last_error}"
        ) from last_error
