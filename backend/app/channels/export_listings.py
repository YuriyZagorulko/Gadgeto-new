"""Listing-state persistence helpers for the export engine (Phase 6.3).

All channel_listings / channel_validation_issues writes used by
export_run.py live here.  Duplicates are impossible thanks to the existing
uq_channel_listing unique constraint on (product_id, channel_id).

publication_status = admin intent ('published' once exported successfully);
sync_status        = outcome of the last attempt (syncing/success/error);
last_error_*       = free-form error info safe to show in the admin UI.
"""

from __future__ import annotations

import json

ENUM_PUBLICATION = "channelpublicationstatus"
ENUM_SYNC = "channelsyncstatus"


def upsert_listing_pending(cur, channel_id: int, product_id: int) -> dict:
    """Create-or-fetch the listing row and mark it SYNCING for this attempt."""
    cur.execute(
        "SELECT id, external_id, rz_item_id, content_hash, commercial_hash"
        " FROM channel_listings WHERE channel_id=%s AND product_id=%s",
        (channel_id, product_id),
    )
    row = cur.fetchone()
    if row is None:
        cur.execute(
            f"""INSERT INTO channel_listings
                (product_id, channel_id, publication_status, sync_status,
                 last_attempt_at, created_at, updated_at)
                VALUES (%s, %s, 'DRAFT'::{ENUM_PUBLICATION},
                        'SYNCING'::{ENUM_SYNC}, NOW(), NOW(), NOW())
                ON CONFLICT (channel_id, product_id) DO UPDATE
                   SET last_attempt_at=NOW(),
                       sync_status='SYNCING'::{ENUM_SYNC},
                       updated_at=NOW()
                RETURNING id, external_id, rz_item_id, content_hash, commercial_hash""",
            (product_id, channel_id),
        )
    else:
        cur.execute(
            f"""UPDATE channel_listings
                SET last_attempt_at=NOW(),
                    sync_status='SYNCING'::{ENUM_SYNC},
                    updated_at=NOW()
                WHERE id=%s
                RETURNING id, external_id, rz_item_id, content_hash, commercial_hash""",
            (row["id"],),
        )
    return cur.fetchone()


def store_validation_issues(cur, listing_id: int, issues: list[dict]) -> None:
    """Replace the stored blocking-issue set for a listing."""
    cur.execute("DELETE FROM channel_validation_issues WHERE listing_id=%s",
                (listing_id,))
    for issue in issues:
        if issue.get("severity") != "error":
            continue
        code = str(issue.get("code") or "UNKNOWN")[:100]
        message = str(issue.get("message") or issue.get("code") or "")[:2000]
        details = json.dumps(issue.get("details") or {}, ensure_ascii=False)
        cur.execute(
            """INSERT INTO channel_validation_issues
               (listing_id, code, message, details_json, created_at, updated_at)
               VALUES (%s, %s, %s, %s, NOW(), NOW())
               ON CONFLICT (listing_id, code) DO NOTHING""",
            (listing_id, code, message, details),
        )


def finish_listing_ok(cur, listing: dict, external_id, content_hash: str,
                      commercial_hash: str = None, remote_status=None,
                      rz_item_id=None) -> None:
    """Success state for one attempt (clears errors + stale issue rows).

    ``rz_item_id`` is saved when provided (even if the subsequent content
    or commercial push fails) because it is an independent fact about the
    Rozetka listing.  A NULL value never overwrites a previously stored
    ``rz_item_id`` — existing identifiers are preserved.

    When ``commercial_hash`` is None (batch-commercial path where the
    price/stock update is enqueued for later), the existing stored
    commercial_hash is preserved so the next export retries the update
    if the batch later fails.

    ``last_synced_at`` is intentionally not written here.  Stock is
    confirmed only by ``confirm_listing_stock`` after the marketplace
    accepts that quantity for the same product version.
    """
    new_rz = rz_item_id if rz_item_id is not None else listing.get("rz_item_id")
    # Normalize rz_item_id: empty string, "None", whitespace-only, and
    # invalid values are collapsed to NULL so the column never stores
    # sentinel strings that would crash int() conversions downstream.
    if new_rz is not None:
        try:
            cleaned = str(new_rz).strip()
            int(cleaned)  # validate it's a valid integer
            new_rz = cleaned
        except (ValueError, TypeError):
            new_rz = None
    # Preserve existing commercial_hash when the batch-commercial update
    # has not been sent yet — the value is overwritten separately after
    # the batch succeeds.
    if commercial_hash is not None:
        set_ch = "commercial_hash=%s"
        params = (external_id, new_rz, content_hash, commercial_hash,
                  remote_status, listing["id"])
    else:
        set_ch = "commercial_hash=commercial_hash"
        params = (external_id, new_rz, content_hash,
                  remote_status, listing["id"])
    cur.execute(
        f"""UPDATE channel_listings
            SET sync_status='SUCCESS'::{ENUM_SYNC},
                publication_status='PUBLISHED'::{ENUM_PUBLICATION},
                external_id=%s, rz_item_id=%s,
                content_hash=%s, {set_ch},
                remote_status=%s, last_error_type=NULL,
                last_error_message=NULL, updated_at=NOW()
            WHERE id=%s""",
        params,
    )
    cur.execute("DELETE FROM channel_validation_issues WHERE listing_id=%s",
                (listing["id"],))


def finish_listing_error(cur, listing_id: int, error_type: str,
                         message: str) -> None:
    message = (message or "")[:2000]
    error_type = (error_type or "invalid_data")[:50]
    cur.execute(
        f"""UPDATE channel_listings
            SET sync_status='ERROR'::{ENUM_SYNC},
                last_error_type=%s, last_error_message=%s, updated_at=NOW()
            WHERE id=%s""",
        (error_type, message, listing_id),
    )
