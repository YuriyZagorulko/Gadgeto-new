"""Download, validate, and persist supplier product images on local disk.

Used by all supplier import paths when storage mode is ``local``.  Physical
files live under ``settings.resolved_media_dir()`` in a supplier-scoped folder
(``supplier-images/<supplier_code>/<sha256>.<ext>``); public URLs stay relative
``/media/...`` via ``MEDIA_BASE_URL``.  Manual admin uploads live in a separate
tree (``custom-uploads/products/`` — see ``app.api.admin.media``) so the two
categories never share a physical file and can be backed up / cleaned
independently.

Features: SSRF guard, streaming download, magic-byte MIME detection, sha256
deduplication (``media_files``), atomic rename, cross-process file locks,
idempotent lookup by ``source_url``, structured failure recording.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import re
import socket
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional, Protocol
from urllib.parse import urlparse

import psycopg2.errors
import requests

from app.core.config import settings
from app.core.db_connect import savepoint

logger = logging.getLogger(__name__)

# Root-relative prefixes for the two storage categories. Both live under the
# same MEDIA_DIR and are served under the same /media/ URL prefix; the split
# exists so custom uploads can be backed up while re-downloadable supplier
# images are excluded, and so dedup never links a manual file to a supplier
# file.
CUSTOM_UPLOADS_PREFIX = "custom-uploads"
SUPPLIER_IMAGES_PREFIX = "supplier-images"

# Fallback bucket when a supplier code is not provided by the caller. Keeps the
# supplier tree separate from custom uploads even for legacy/unknown callers.
_UNKNOWN_SUPPLIER = "_unknown"

# SQL predicate that scopes a media_files dedup lookup to supplier-owned files.
# Deduplication (by source_url or sha256) must never resolve a supplier image to
# a manual custom-uploads file, so supplier dedup queries filter out the
# custom-uploads tree. Legacy supplier files under products/ still match (they
# have source_url/sha256 set), while manual files (which always have NULL
# source_url and NULL sha256) can never match a supplier dedup anyway.
NOT_CUSTOM_UPLOADS_PREDICATE = "storage_path NOT LIKE %s"
_CUSTOM_UPLOADS_LIKE = CUSTOM_UPLOADS_PREFIX + "/%"


def _safe_supplier_code(supplier_code: Optional[str]) -> str:
    """Normalize a supplier code to a safe single path segment.

    Only ``[a-z0-9_-]`` is allowed so a supplier code can never escape the
    ``supplier-images/`` tree (no slashes, dots, or traversal).
    """
    code = (supplier_code or "").strip().lower()
    code = re.sub(r"[^a-z0-9_-]+", "-", code).strip("-")
    return code or _UNKNOWN_SUPPLIER


def supplier_rel_dir(supplier_code: Optional[str]) -> str:
    """Return the root-relative directory for a supplier's downloaded images."""
    return f"{SUPPLIER_IMAGES_PREFIX}/{_safe_supplier_code(supplier_code)}"


ALLOWED_MIME = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})
EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
DOWNLOAD_TIMEOUT = (10, 30)
MAX_BYTES = 10 * 1024 * 1024
MAX_RETRIES = 3
RETRY_BACKOFF_SEC = 0.5
CHUNK_SIZE = 65536

# Cloud metadata endpoints (SSRF)
_BLOCKED_HOSTS = frozenset(
    {
        "localhost",
        "metadata.google.internal",
        "metadata.goog",
    }
)


class HttpGet(Protocol):
    def __call__(
        self, url: str, *, timeout: tuple[int, int], stream: bool
    ) -> requests.Response: ...


@dataclass(frozen=True)
class StoredImage:
    url: str
    media_id: int
    storage_path: str
    sha256: str


@dataclass(frozen=True)
class FetchFailure:
    transient: bool
    code: str
    message: str


FetchOutcome = StoredImage | FetchFailure | None


def validate_storage_at_startup() -> None:
    """Fail fast when the product-image storage root is misconfigured.

    Ensures the configured storage root is absolute and creatable so the app
    never silently writes into an ephemeral container layer.  The per-supplier
    download mode (local vs supplier_url) is set in the admin cabinet via
    ``suppliers.config_json.image_storage_mode`` and is resolved by
    ``app.services.image_storage_mode.effective_image_storage_mode`` at import
    time — not here at startup.
    """
    root = settings.resolved_media_dir()
    if not os.path.isabs(root):
        raise RuntimeError(
            f"Product image storage path must be absolute; "
            f"got {root!r}. Set PRODUCT_IMAGES_STORAGE_PATH or MEDIA_DIR."
        )
    try:
        os.makedirs(root, exist_ok=True)
        products = os.path.join(root, "products")
        os.makedirs(products, exist_ok=True)
        probe = os.path.join(products, ".write_probe")
        with open(probe, "wb") as f:
            f.write(b"ok")
        os.remove(probe)
    except OSError as exc:
        raise RuntimeError(
            f"Product image storage at {root!r} is not writable: {exc}"
        ) from exc
    logger.info("Product image local storage OK: %s", root)


def _is_blocked_ip(ip: ipaddress._BaseAddress) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_remote_url(url: str) -> Optional[str]:
    """Return an error message if ``url`` must not be fetched, else ``None``."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        return f"unsupported scheme {parsed.scheme!r}"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return "missing hostname"
    if host in _BLOCKED_HOSTS or host.endswith(".localhost"):
        return f"blocked host {host!r}"
    # Literal IP in URL
    try:
        ip = ipaddress.ip_address(host)
        if _is_blocked_ip(ip):
            return f"blocked IP {host}"
        return None
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        return f"DNS resolution failed: {exc}"
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _is_blocked_ip(ip):
            return f"host {host!r} resolves to blocked address {addr}"
    return None


def detect_mime(header_bytes: bytes) -> Optional[str]:
    if len(header_bytes) >= 3 and header_bytes[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(header_bytes) >= 8 and header_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(header_bytes) >= 6 and header_bytes[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(header_bytes) >= 12 and header_bytes[:4] == b"RIFF" and header_bytes[8:12] == b"WEBP":
        return "image/webp"
    return None


def _lock_path(media_root: str, key: str) -> str:
    locks = os.path.join(media_root, ".locks")
    os.makedirs(locks, exist_ok=True)
    safe = hashlib.sha256(key.encode()).hexdigest()
    return os.path.join(locks, f"{safe}.lock")


class _FileLock:
    def __init__(self, path: str):
        self._path = path
        self._fd: Optional[int] = None

    def __enter__(self):
        import fcntl

        self._fd = os.open(self._path, os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(self._fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *args):
        import fcntl

        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None


def lookup_by_source_url(cur, source_url: str) -> Optional[StoredImage]:
    """Supplier dedup by source URL — never matches a manual custom-uploads file."""
    cur.execute(
        """SELECT id, url, storage_path, sha256 FROM media_files
           WHERE source_url = %s AND storage_path NOT LIKE %s LIMIT 1""",
        (source_url, _CUSTOM_UPLOADS_LIKE),
    )
    row = cur.fetchone()
    if not row:
        return None
    if not _storage_path_on_disk(row["storage_path"]):
        return None
    return StoredImage(
        url=row["url"],
        media_id=row["id"],
        storage_path=row["storage_path"],
        sha256=row["sha256"] or "",
    )


def _storage_path_on_disk(storage_path: str) -> bool:
    if not storage_path:
        return False
    root = settings.resolved_media_dir()
    return os.path.isfile(os.path.join(root, storage_path))


def media_is_on_disk(cur, media_id: int) -> bool:
    """True when ``media_files`` row exists and the physical file is present."""
    cur.execute(
        "SELECT storage_path FROM media_files WHERE id = %s",
        (media_id,),
    )
    row = cur.fetchone()
    if not row:
        return False
    return _storage_path_on_disk(row["storage_path"])


def stored_image_from_media_id(cur, media_id: int) -> Optional[StoredImage]:
    cur.execute(
        "SELECT id, url, storage_path, sha256 FROM media_files WHERE id = %s",
        (media_id,),
    )
    row = cur.fetchone()
    if not row or not _storage_path_on_disk(row["storage_path"]):
        return None
    return StoredImage(
        url=row["url"],
        media_id=row["id"],
        storage_path=row["storage_path"],
        sha256=row["sha256"] or "",
    )


def local_public_url_exists(public_url: str) -> bool:
    """Check a ``/media/...`` URL against the local storage root."""
    base = (settings.MEDIA_BASE_URL or "/media").rstrip("/")
    url = (public_url or "").strip()
    if not url.startswith(base + "/"):
        return False
    rel = url[len(base) + 1 :]
    if ".." in rel.split("/"):
        return False
    return _storage_path_on_disk(rel)


def lookup_by_sha256(cur, sha256: str) -> Optional[StoredImage]:
    """Supplier dedup by sha256 — never matches a manual custom-uploads file."""
    cur.execute(
        """SELECT id, url, storage_path, sha256 FROM media_files
           WHERE sha256 = %s AND storage_path NOT LIKE %s LIMIT 1""",
        (sha256, _CUSTOM_UPLOADS_LIKE),
    )
    row = cur.fetchone()
    if not row:
        return None
    if not _storage_path_on_disk(row["storage_path"]):
        return None
    return StoredImage(
        url=row["url"],
        media_id=row["id"],
        storage_path=row["storage_path"],
        sha256=row["sha256"] or sha256,
    )


def lookup_by_storage_path(cur, storage_path: str) -> Optional[StoredImage]:
    """Supplier dedup by on-disk path — never matches manual custom-uploads."""
    if not storage_path or storage_path.startswith(f"{CUSTOM_UPLOADS_PREFIX}/"):
        return None
    cur.execute(
        """SELECT id, url, storage_path, sha256 FROM media_files
           WHERE storage_path = %s AND storage_path NOT LIKE %s LIMIT 1""",
        (storage_path, _CUSTOM_UPLOADS_LIKE),
    )
    row = cur.fetchone()
    if not row:
        return None
    if not _storage_path_on_disk(row["storage_path"]):
        return None
    return StoredImage(
        url=row["url"],
        media_id=row["id"],
        storage_path=row["storage_path"],
        sha256=row["sha256"] or "",
    )


def _is_media_storage_path_unique_violation(exc: BaseException) -> bool:
    if not isinstance(exc, psycopg2.errors.UniqueViolation):
        return False
    diag = getattr(exc, "diag", None)
    name = getattr(diag, "constraint_name", None) if diag is not None else None
    if name == "media_files_storage_path_key":
        return True
    return "media_files_storage_path_key" in str(exc)


def _reuse_media_after_storage_path_conflict(
    cur,
    *,
    sha256: str,
    rel_path: str,
    source_url: str,
) -> Optional[StoredImage]:
    """Return an existing supplier media row after a storage_path race (23505).

    The physical file must exist; a DB row alone is not enough to reuse.
    """
    dup = lookup_by_sha256(cur, sha256) or lookup_by_storage_path(cur, rel_path)
    if not dup:
        return None
    cur.execute(
        "UPDATE media_files SET source_url = COALESCE(source_url, %s) WHERE id = %s",
        (source_url, dup.media_id),
    )
    return dup


def _failure_product_key(product_id: Optional[int]) -> int:
    return int(product_id) if product_id else 0


def record_fetch_failure(
    cur,
    *,
    source_url: str,
    product_id: Optional[int],
    code: str,
    message: str,
) -> None:
    pid = _failure_product_key(product_id)
    try:
        cur.execute(
            """INSERT INTO product_image_fetch_failures
                   (source_url, product_id, error_code, error_message,
                    last_attempt_at, attempt_count, created_at, updated_at)
               VALUES (%s, %s, %s, %s, NOW(), 1, NOW(), NOW())
               ON CONFLICT (source_url, product_id)
               DO UPDATE SET
                   error_code = EXCLUDED.error_code,
                   error_message = EXCLUDED.error_message,
                   last_attempt_at = NOW(),
                   attempt_count = product_image_fetch_failures.attempt_count + 1,
                   updated_at = NOW()""",
            (source_url, pid, code, message[:2000]),
        )
    except Exception:
        logger.debug("Could not record image fetch failure", exc_info=True)


def clear_fetch_failure(cur, source_url: str, product_id: Optional[int]) -> None:
    try:
        cur.execute(
            """DELETE FROM product_image_fetch_failures
               WHERE source_url = %s AND product_id = %s""",
            (source_url, _failure_product_key(product_id)),
        )
    except Exception:
        pass


def _insert_media(
    cur,
    *,
    filename: str,
    rel_path: str,
    local_url: str,
    mime: str,
    size: int,
    sha256: str,
    source_url: str,
    width: Optional[int],
    height: Optional[int],
) -> int:
    cur.execute(
        """INSERT INTO media_files
               (filename, storage_path, url, mime_type, size_bytes,
                width, height, sha256, source_url, created_at, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
           RETURNING id""",
        (filename, rel_path, local_url, mime, size, width, height, sha256, source_url),
    )
    return cur.fetchone()["id"]


def _image_dimensions(body: bytes) -> tuple[Optional[int], Optional[int]]:
    try:
        from PIL import Image
        import io

        with Image.open(io.BytesIO(body)) as im:
            return im.size
    except Exception:
        return None, None


def download_and_store(
    image_url: str,
    cur,
    *,
    product_id: Optional[int] = None,
    http_get: Optional[HttpGet] = None,
    supplier_code: Optional[str] = None,
) -> FetchOutcome:
    """Download ``image_url`` or reuse an existing ``media_files`` row.

    ``supplier_code`` selects the ``supplier-images/<supplier_code>/`` folder
    the file is written to. Deduplication is by ``source_url`` / ``sha256`` and
    is scoped to the supplier tree, so a supplier image can never resolve to a
    manual ``custom-uploads/`` file.
    """
    source_url = image_url.strip()
    if not source_url:
        return FetchFailure(False, "empty_url", "empty URL")

    existing = lookup_by_source_url(cur, source_url)
    if existing:
        return existing

    err = validate_remote_url(source_url)
    if err:
        fail = FetchFailure(False, "ssrf_blocked", err)
        record_fetch_failure(cur, source_url=source_url, product_id=product_id,
                             code=fail.code, message=fail.message)
        return fail

    getter: HttpGet = http_get or (lambda url, timeout=DOWNLOAD_TIMEOUT, stream=True: requests.get(  # noqa: E731
        url, timeout=timeout, stream=True, allow_redirects=True
    ))

    media_root = settings.resolved_media_dir()
    lock_key = f"src:{source_url}"
    with _FileLock(_lock_path(media_root, lock_key)):
        existing = lookup_by_source_url(cur, source_url)
        if existing:
            return existing

        last_fail: Optional[FetchFailure] = None
        for attempt in range(MAX_RETRIES):
            if attempt:
                time.sleep(RETRY_BACKOFF_SEC * attempt)
            try:
                outcome = _download_once(
                    source_url, cur, getter, product_id, media_root,
                    supplier_code,
                )
                if isinstance(outcome, StoredImage):
                    clear_fetch_failure(cur, source_url, product_id)
                return outcome
            except _TransientDownloadError as exc:
                last_fail = FetchFailure(True, exc.code, exc.message)
            except _PermanentDownloadError as exc:
                last_fail = FetchFailure(False, exc.code, exc.message)
                break

        if last_fail:
            record_fetch_failure(
                cur,
                source_url=source_url,
                product_id=product_id,
                code=last_fail.code,
                message=last_fail.message,
            )
            logger.warning(
                "Image download failed (%s): %s — %s",
                last_fail.code,
                source_url,
                last_fail.message,
            )
        return last_fail


class _TransientDownloadError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


class _PermanentDownloadError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _download_once(
    source_url: str,
    cur,
    getter: HttpGet,
    product_id: Optional[int],
    media_root: str,
    supplier_code: Optional[str] = None,
) -> FetchOutcome:
    try:
        response = getter(source_url, timeout=DOWNLOAD_TIMEOUT, stream=True)
    except requests.exceptions.Timeout as exc:
        raise _TransientDownloadError("timeout", str(exc)) from exc
    except requests.exceptions.ConnectionError as exc:
        raise _TransientDownloadError("connection", str(exc)) from exc
    except requests.exceptions.RequestException as exc:
        raise _TransientDownloadError("request", str(exc)) from exc

    if response.status_code == 404:
        raise _PermanentDownloadError("http_404", f"HTTP 404")
    if response.status_code != 200:
        if response.status_code >= 500:
            raise _TransientDownloadError("http_5xx", f"HTTP {response.status_code}")
        raise _PermanentDownloadError("http_error", f"HTTP {response.status_code}")

    # Re-check redirect target
    final_url = response.url or source_url
    if final_url != source_url:
        redir_err = validate_remote_url(final_url)
        if redir_err:
            raise _PermanentDownloadError("ssrf_redirect", redir_err)

    supplier_dir = os.path.join(media_root, supplier_rel_dir(supplier_code))
    os.makedirs(supplier_dir, exist_ok=True)
    part_path = os.path.join(supplier_dir, f".{uuid.uuid4().hex}.part")
    hasher = hashlib.sha256()
    size = 0
    header = b""

    try:
        with open(part_path, "wb") as out:
            for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                if not chunk:
                    continue
                if not header:
                    header = chunk[:32]
                hasher.update(chunk)
                size += len(chunk)
                if size > MAX_BYTES:
                    raise _PermanentDownloadError("too_large", f"exceeds {MAX_BYTES} bytes")
                out.write(chunk)
    except OSError as exc:
        if os.path.exists(part_path):
            os.remove(part_path)
        raise _PermanentDownloadError("disk_error", str(exc)) from exc
    finally:
        response.close()

    if size == 0:
        os.remove(part_path)
        raise _PermanentDownloadError("empty_body", "empty response body")

    mime = detect_mime(header)
    if not mime or mime not in ALLOWED_MIME:
        os.remove(part_path)
        raise _PermanentDownloadError("invalid_format", f"unsupported image format (magic)")

    sha256 = hasher.hexdigest()
    dup = lookup_by_sha256(cur, sha256)
    if dup:
        os.remove(part_path)
        cur.execute(
            "UPDATE media_files SET source_url = COALESCE(source_url, %s) WHERE id = %s",
            (source_url, dup.media_id),
        )
        return dup

    ext = EXT_BY_MIME[mime]
    filename = f"{sha256}{ext}"
    rel_path = f"{supplier_rel_dir(supplier_code)}/{filename}"
    abs_path = os.path.join(media_root, rel_path)

    with open(part_path, "rb") as f:
        body_for_dims = f.read(min(size, 512 * 1024))

    sha_lock = _FileLock(_lock_path(media_root, f"sha:{sha256}"))
    with sha_lock:
        dup = lookup_by_sha256(cur, sha256)
        if dup:
            os.remove(part_path)
            cur.execute(
                "UPDATE media_files SET source_url = COALESCE(source_url, %s) WHERE id = %s",
                (source_url, dup.media_id),
            )
            return dup
        if os.path.exists(abs_path):
            os.remove(part_path)
        else:
            try:
                os.replace(part_path, abs_path)
            except OSError as exc:
                if os.path.exists(part_path):
                    os.remove(part_path)
                raise _PermanentDownloadError("disk_error", str(exc)) from exc

    base_url = (settings.MEDIA_BASE_URL or "/media").rstrip("/")
    local_url = f"{base_url}/{rel_path}"
    width, height = _image_dimensions(body_for_dims)

    try:
        with savepoint(cur.connection):
            media_id = _insert_media(
                cur,
                filename=filename,
                rel_path=rel_path,
                local_url=local_url,
                mime=mime,
                size=size,
                sha256=sha256,
                source_url=source_url,
                width=width,
                height=height,
            )
    except psycopg2.errors.UniqueViolation as exc:
        if not _is_media_storage_path_unique_violation(exc):
            raise
        dup = _reuse_media_after_storage_path_conflict(
            cur,
            sha256=sha256,
            rel_path=rel_path,
            source_url=source_url,
        )
        if dup:
            return dup
        raise _PermanentDownloadError("db_error", str(exc)) from exc

    logger.info("Stored product image %s -> %s", source_url, local_url)
    return StoredImage(url=local_url, media_id=media_id, storage_path=rel_path, sha256=sha256)


def download_supplier_image(
    image_url: str,
    cur,
    *,
    product_id: Optional[int] = None,
    http_get: Optional[HttpGet] = None,
    supplier_code: Optional[str] = None,
) -> Optional[dict]:
    """Backward-compatible wrapper used by import code.

    ``supplier_code`` is forwarded to ``download_and_store`` so the physical
    file is written under ``supplier-images/<supplier_code>/``.
    """
    outcome = download_and_store(
        image_url, cur, product_id=product_id, http_get=http_get,
        supplier_code=supplier_code,
    )
    if isinstance(outcome, StoredImage):
        return {"url": outcome.url, "media_id": outcome.media_id}
    return None
