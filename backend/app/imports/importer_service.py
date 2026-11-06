"""Full import pipeline service."""
import json
import os
import threading
from typing import Optional
import psycopg2

from app.core.db_connect import DB
from app.imports.registry import SUPPLIERS
from app.imports.job_health import is_cancelled, refresh_heartbeat


_STAGE_LABELS = {
    "initializing": "Ініціалізація імпорту",
    "authenticating": "Авторизація",
    "downloading": "Завантаження каталогу",
    "parsing": "Розбір каталогу",
    "products": "Обробка товарів",
    "content": "Контент-імпорт (характеристики)",
    "finalizing": "Завершення",
    "completed": "Імпорт завершено",
    "failed": "Імпорт завершився помилкою",
}

# Progress flush cadence (products) — lightweight, throttled DB updates.
PROGRESS_EVERY = 20

# Suppliers whose technical characteristics live in a SEPARATE content feed
# that must be applied after the price products are persisted.  The content
# import joins on the price-feed row (supplier_products.product_id), so it can
# only run once the price import has written its products.  Keyed by supplier
# code; an empty mapping means "price feed only, nothing extra to do".
CONTENT_IMPORT_SUPPLIERS = {
    "yugcontract": "yugcontract_content_import:import_content",
    # ERC: connect.erc.ua publishes no characteristics (and api.erc.ua no
    # price/stock), so ERC needs BOTH feeds. The price importer stays the
    # source of commercial data; this pass only adds characteristics.
    "erc": "erc_content_import:import_content",
}


def _run_content_import(supplier_code: str, conn, job_id: int,
                        progress=None,
                        price_counters: Optional[dict] = None) -> dict | None:
    """Apply the supplier's technical-characteristics content feed.

    Best-effort by design: the price products are ALREADY persisted when this
    runs, so a content failure must never fail the import or roll back good
    price data.  Errors are logged to ``import_logs`` and reported, never
    swallowed silently.

    ``price_counters`` are the finished price-pass counters.  They are echoed
    back through every content-pass progress callback so the job row keeps
    showing real cumulative numbers instead of dropping to zero.

    Returns the content stats dict, or None when the supplier has no content
    feed / the pass could not start.
    """
    target = CONTENT_IMPORT_SUPPLIERS.get(supplier_code)
    if not target:
        return None
    module_path, func_name = target.split(":")
    try:
        import importlib

        module = importlib.import_module(f"app.imports.{module_path}")
        import_func = getattr(module, func_name)
    except Exception as exc:
        _log(conn, job_id, "ERROR",
             f"Контент-імпорт {supplier_code}: модуль недоступний ({exc})")
        return None

    # The client is built by the supplier importer so the content pass reuses
    # the SAME authenticated session/config as the price pass.
    try:
        from app.core.config import settings

        if supplier_code == "yugcontract":
            from app.imports.yugcontract import YUGContractClient

            client = YUGContractClient(
                api_url=settings.YUG_CONTRACT_API_URL,
                auth_url=settings.YUG_CONTRACT_AUTH_URL,
                user_key=settings.YUG_CONTRACT_KEY,
                secret=settings.YUG_CONTRACT_SECRET,
            )
        elif supplier_code == "erc":
            # A SEPARATE account from ERC_LOGIN/ERC_PASSWORD: the content
            # service is api.erc.ua and authenticates with a token exchange.
            from app.imports.erc_content_client import ERCContentClient

            client = ERCContentClient(
                base_url=settings.ERC_CONTENT_API_URL,
                login=settings.ERC_CONTENT_LOGIN,
                password=settings.ERC_CONTENT_PASSWORD,
            )
        else:
            client = None
    except Exception as exc:
        _log(conn, job_id, "ERROR",
             f"Контент-імпорт {supplier_code}: клієнт не створено ({exc})")
        return None

    # The PRICE counters are retained ONLY as a nested, clearly-labelled
    # snapshot of what the price phase already achieved.  They are
    # deliberately NOT republished as the content pass's own progress:
    # doing that is what made a healthy multi-hour content pass display as a
    # frozen "36 002 / 36 962 (97%)" in the admin UI (jobs #170 and #171).
    # The content pass has its own real counters (page / matched / written)
    # and no total at all, so no percentage is ever computed for it.
    price_snapshot = {
        "total": (price_counters or {}).get("total") or 0,
        "processed": (price_counters or {}).get("processed") or 0,
        "created": (price_counters or {}).get("created") or 0,
        "updated": (price_counters or {}).get("updated") or 0,
        "skipped": (price_counters or {}).get("skipped") or 0,
        "failed": (price_counters or {}).get("failed") or 0,
    }

    def _on_progress(message: str, info: Optional[dict] = None) -> None:
        # Keep the job alive: this pass can run for minutes over many
        # categories and the heartbeat watchdog would otherwise kill the job.
        try:
            refresh_heartbeat(job_id)
        except Exception:
            pass
        if progress:
            try:
                # A dedicated "content" stage, not "finalizing": the content
                # pass can run for a long time over the whole supplier
                # catalogue, and reporting it as finalizing made a busy job
                # indistinguishable from one stuck at the end.  ``current_item``
                # carries the live page marker so the admin UI shows movement.
                #
                # The top-level counters are 0/0 on purpose: with no honest
                # total for the content pass, any processed/total pair shown
                # here would be either meaningless or - far worse - the stale
                # price numbers.  Real content numbers ride in ``extra``.
                progress("content",
                         0, 0, 0, 0, 0, 0, message,
                         current_item=message,
                         extra={
                             "content": dict(info or {}),
                             "price": price_snapshot,
                         })
            except Exception:
                pass

    try:
        _log(conn, job_id, "INFO",
             f"Контент-імпорт {supplier_code}: завантаження технічних "
             f"характеристик")
        content_stats = import_func(client, progress=_on_progress)
        as_dict = (content_stats.as_dict()
                   if hasattr(content_stats, "as_dict") else dict(content_stats))
        # Suppliers name this counter differently (yugcontract: params_unmapped,
        # erc: attributes_unmapped) - report whichever the pass exposes.
        unmapped = as_dict.get("params_unmapped")
        if unmapped is None:
            unmapped = as_dict.get("attributes_unmapped", 0)
        _log(conn, job_id, "INFO",
             f"Контент-імпорт {supplier_code}: "
             f"товарів оновлено {as_dict.get('products_updated', 0)}, "
             f"атрибутів записано {as_dict.get('attributes_written', 0)}, "
             f"без маппінгу {unmapped}")
        return as_dict
    except Exception as exc:
        _log(conn, job_id, "ERROR",
             f"Контент-імпорт {supplier_code} не завершено: "
             f"{type(exc).__name__}: {exc}")
        return None


def _failure_reason(result_stats: dict) -> str:
    """Build a short, human-readable cause for a FAILED import.

    Prefers the first structured supplier/API error so the real reason (e.g.
    ERC code 107 with the IP reported by the API) reaches the job log, the
    progress message and ``error_details_json``. Falls back to the
    "nothing was created" case that the shared status logic also flags.
    Never invents a product-level error count.
    """
    errors = result_stats.get("errors") or []
    for err in errors:
        if isinstance(err, dict):
            message = err.get("error") or err.get("message")
        else:
            message = err
        message = " ".join(str(message or "").split())
        if message:
            return message

    created = result_stats.get("created", 0) or 0
    updated = result_stats.get("updated", 0) or 0
    failed = result_stats.get("failed", 0) or 0
    if failed:
        return f"Помилок обробки товарів: {failed}"
    if not created and not updated:
        return ("Не створено жодного товару: усі позиції пропущено "
                "(немає активного маппінгу категорій) або каталог порожній.")
    return f"Створено: {created}, Оновлено: {updated}"


class ImportCancelled(Exception):
    """Raised internally when an administrator cancels a running import."""


def _log(conn, job_id, level, message):
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO import_logs (job_id, level, message, created_at, updated_at)"
            " VALUES (%s, %s, %s, NOW(), NOW())",
            (job_id, level, message),
        )
        conn.commit()
    except Exception:
        pass
    finally:
        cur.close()


def _make_progress(conn, job_id):
    last_stage = {"v": None}

    def _progress(stage, total, processed, created, updated, skipped, failed,
                  message, current_item=None, error_count=None, warning_count=None,
                  extra=None):
        cur = conn.cursor()
        try:
            prog = {
                "stage": stage, "total": total or 0, "processed": processed or 0,
                "created": created or 0, "updated": updated or 0,
                "skipped": skipped or 0, "failed": failed or 0, "message": message,
            }
            # Stage-specific, machine-readable counters.  The content pass uses
            # this to publish its REAL progress (page / matched / written)
            # instead of borrowing the price phase's frozen numbers.
            if extra:
                for key, value in extra.items():
                    if isinstance(value, dict):
                        prog[key] = {k: v for k, v in value.items()}
            cur.execute(
                "UPDATE import_jobs SET progress_json=%s, current_stage=%s,"
                " current_item=%s, heartbeat_at=NOW(), last_activity_at=NOW(),"
                " total_count=%s, processed_count=%s, created_count=%s,"
                " updated_count=%s, skipped_count=%s, failed_count=%s,"
                " error_count=%s, warning_count=%s, updated_at=NOW()"
                " WHERE id=%s",
                (json.dumps(prog, ensure_ascii=False), stage,
                 current_item or None,
                 total or 0, processed or 0, created or 0,
                 updated or 0, skipped or 0, failed or 0,
                 error_count or 0, warning_count or 0, job_id),
            )
            conn.commit()
            if stage != last_stage["v"]:
                last_stage["v"] = stage
                label = _STAGE_LABELS.get(stage, message or stage)
                _log(conn, job_id, "INFO", label)
        except Exception:
            pass
        finally:
            cur.close()
    return _progress


def _cleanup_supplier_temp_files(supplier_code: str, job_id: int | None = None):
    """Remove temporary working files created during a supplier import."""
    from app.core.config import settings as app_settings
    feeds_dir = app_settings.SUPPLIER_FEEDS_DIR or "/data/feeds"
    if supplier_code == "itlink":
        itlink_dir = os.path.join(feeds_dir, "itlink")
        if os.path.isdir(itlink_dir):
            for fn in os.listdir(itlink_dir):
                if fn.startswith("itlink_") and (fn.endswith(".yml") or fn.endswith(".yml.tmp")):
                    path = os.path.join(itlink_dir, fn)
                    try:
                        if os.path.isfile(path):
                            os.remove(path)
                    except OSError:
                        pass
    elif supplier_code == "royaltoys" and job_id is not None:
        base = os.path.join(feeds_dir, "royaltoys", f"royaltoys_{job_id}.xml")
        for path in (base, base + ".tmp"):
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass


def _prepare_importer(importer, supplier_code: str, job_id: int):
    """Supplier-specific setup before dictionary sync / run."""
    if supplier_code == "royaltoys":
        assign = getattr(importer, "assign_job_feed_path", None)
        if assign is None:
            raise RuntimeError("Royal Toys importer missing assign_job_feed_path")
        assign(job_id)


def _start_heartbeat(job_id: int, run_id=None):
    """Background daemon thread that keeps heartbeat_at fresh.

    The importer reports real progress every N products, but long stages
    (feed download/parse, finalize) may not emit progress for a while. The
    heartbeat guarantees the stale detector never fires for a genuinely
    working job, while a dead process stops heartbeating immediately.

    Additionally bumps the parent `catalog_sync_runs.heartbeat_at` when a
    `run_id` is supplied (i.e. the import runs as part of an automated
    synchronization), so a long-running supplier import never gets
    falsely marked stale by `reconcile_catalog_sync_runs`.
    """
    stop = threading.Event()
    run_id = run_id or 0

    def _loop():
        while not stop.wait(30):
            try:
                refresh_heartbeat(job_id)
            except Exception:
                break
            if run_id:
                try:
                    # Lazy import avoids any module-load ordering concerns.
                    from app.tasks.state import touch_catalog_run
                    touch_catalog_run(run_id)
                except Exception:
                    pass

    t = threading.Thread(target=_loop, daemon=True, name=f"import-heartbeat-{job_id}")
    t.start()
    return stop, t


def _cancelled(job_id: int) -> bool:
    try:
        return is_cancelled(job_id)
    except Exception:
        return False


def _flush_error_counts(conn, job_id, runner):
    """Sync error/warning counters to the job row (throttled by caller)."""
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE import_jobs SET error_count=%s, warning_count=%s WHERE id=%s",
            (len(runner.errors), len(runner.warnings), job_id),
        )
        conn.commit()
        cur.close()
    except Exception:
        pass


def run_full_import(supplier_code, job_id, supplier_id, import_type="full",
                    run_id=None):
    """Run a full import for one job and drive its lifecycle in import_jobs.

    Status flow: QUEUED -> RUNNING -> SUCCEEDED / FAILED / CANCELLED.
    Progress counters and heartbeat are persisted in a throttled fashion.
    """
    from app.imports.import_runner import ImportRunner
    from app.imports.mapping_resolver import MappingResolver
    from app.imports.attribute_processor import set_db_resolver

    conn = psycopg2.connect(DB)
    heartbeat_stop = None
    cancelled = False
    importer = None
    runner = None
    try:
        entry = SUPPLIERS.get(supplier_code)
        if not entry:
            raise ValueError(f"Unknown supplier: {supplier_code}")

        # DB mappings first: install the strictly supplier-scoped, ID-based
        # resolver (no category map / name fallback).
        try:
            resolver = MappingResolver(supplier_code)
            if resolver.has_rules():
                set_db_resolver(resolver)
        except Exception:
            set_db_resolver(None)

        progress = _make_progress(conn, job_id)

        cur = conn.cursor()
        cur.execute(
            "UPDATE import_jobs SET status='RUNNING', started_at=COALESCE(started_at, NOW()),"
            " heartbeat_at=NOW(), last_activity_at=NOW(), updated_at=NOW()"
            " WHERE id=%s", (job_id,),
        )
        conn.commit()
        cur.close()
        _log(conn, job_id, "INFO", f"Початок імпорту {supplier_code.upper()}")

        heartbeat_stop, _ = _start_heartbeat(job_id, run_id)


        progress("authenticating", 0, 0, 0, 0, 0, 0, "Авторизація...")
        progress("downloading", 0, 0, 0, 0, 0, 0, "Завантаження каталогу...")
        importer = entry["importer"]()
        _prepare_importer(importer, supplier_code, job_id)

        # ── Step 1: Synchronize supplier dictionaries ───────────────────────
        # Download/parse the feed and upsert supplier_categories /
        # supplier_attributes / supplier_attribute_values with external IDs.
        # This happens BEFORE the resolver is built so the resolver sees the
        # current dictionary state.  The downloaded feed is cached on the
        # importer and reused by run() to avoid a second download.
        try:
            sync_method = getattr(importer, "sync_dictionaries", None)
            if sync_method is not None:
                dict_stats = sync_method(import_type)
                progress("downloading", 0, 0, 0, 0, 0, 0,
                         f"Словники постачальника синхронізовано "
                         f"(категорії: {dict_stats.get('categories_synced', 0)}, "
                         f"атрибути: {dict_stats.get('attributes_synced', 0)})")
        except Exception:
            # Dictionary sync is best-effort — a failure must not abort imports.
            pass

        # ── Step 2: Build the resolver AFTER dictionary sync ────────────────
        resolver = None
        try:
            from app.imports.mapping_resolver import MappingResolver as _MappingResolver
            resolver = _MappingResolver(supplier_code)
        except Exception:
            resolver = None
        if resolver is not None:
            importer.resolver = resolver
        try:
            stats = importer.run(import_type)
        finally:
            pass  # temp feed cleanup runs in outer ``finally``

        if _cancelled(job_id):
            raise ImportCancelled()

        progress("parsing", 0, 0, 0, 0, 0, 0, "Розбір каталогу...")

        normalized_products = []
        if hasattr(stats, "products"):
            normalized_products = stats.products

        image_storage_mode = "supplier_url"
        supplier_enabled = True
        try:
            sup_cur = conn.cursor()
            sup_cur.execute(
                "SELECT config_json, enabled FROM suppliers WHERE id = %s",
                (supplier_id,),
            )
            sup_row = sup_cur.fetchone()
            sup_cur.close()
            if sup_row:
                if sup_row[0]:
                    sup_config = json.loads(sup_row[0])
                    image_storage_mode = sup_config.get(
                        "image_storage_mode", "supplier_url"
                    )
                supplier_enabled = bool(sup_row[1])
        except Exception:
            pass
        from app.services.image_storage_mode import effective_image_storage_mode

        image_storage_mode = effective_image_storage_mode(image_storage_mode)

        # When the supplier is disabled, force all products to out-of-stock
        # so the storefront never shows them as available.
        if not supplier_enabled and normalized_products is not None:
            from app.imports.job_health import refresh_heartbeat
            try:
                refresh_heartbeat(job_id)
                cur = conn.cursor()
                cur.execute(
                    "INSERT INTO import_logs (job_id, level, message, created_at, updated_at)"
                    " VALUES (%s, 'INFO', 'Постачальника вимкнено — усі товари позначаються як немає в наявності', NOW(), NOW())",
                    (job_id,),
                )
                conn.commit()
                cur.close()
            except Exception:
                pass
            # The stock write itself joins the catalog transaction below, so a
            # failed import does not leave this supplier half-cleared.
            _orig = normalized_products

            def _force_out_of_stock(gen):
                for p in gen:
                    if p is not None:
                        p.in_stock = False
                    yield p

            normalized_products = _force_out_of_stock(_orig)

        runner = ImportRunner(supplier_id=supplier_id,
                              supplier_code=supplier_code,
                              progress_cb=progress,
                              mark_removed_products=True,
                              image_storage_mode=image_storage_mode,
                              job_id=job_id)
        # Use stats.total as the upper bound for progress (generators don't
        # expose len()).  The final processed count will be at most stats.total.
        runner.total = stats.total or stats.processed or 0
        runner.initialize()
        # One transaction for every stock and offer write of this run.
        # Committed only after the price list is fully processed.  The job
        # connection above is separate, so rolling this back does not undo
        # the job status or the import log.
        runner.begin_catalog_transaction()
        if not supplier_enabled and normalized_products is not None:
            dcur = runner._catalog_conn.cursor()
            dcur.execute(
                "UPDATE products SET stock_status = 'out_of_stock', updated_at = NOW()"
                " WHERE supplier_id = %s AND is_active = true AND stock_status = 'in_stock'",
                (supplier_id,),
            )
            dcur.close()

        # Batches share the catalog transaction: a savepoint per product, no
        # commit until the price list has been processed to the end.
        _pending: list = []

        def _drain_pending(force: bool = False):
            if not _pending:
                return
            if not force and len(_pending) < (runner.persist_batch_size or 1000):
                return
            chunk = _pending[:]
            del _pending[:]
            if len(chunk) == 1:
                runner.persist_product(chunk[0])
            else:
                runner.persist_batch(chunk)

        for prod in normalized_products:
            if prod is None:
                continue
            # Record the SKU as SEEN IN THE FEED, independently of whether the
            # product is later persisted, skipped (e.g. empty name) or fails.
            # The availability absence set must be derived from the FEED, not
            # from our own write results: a product the supplier still publishes
            # must never be treated as disappeared just because we did not
            # store it this run.
            feed_sku = getattr(prod, "supplier_sku", None)
            if feed_sku:
                runner.seen_feed_skus.add(str(feed_sku))
            _pending.append(prod)
            runner.processed += 1
            _drain_pending()
            if runner.processed % PROGRESS_EVERY == 0 or runner.processed == runner.total:
                if _cancelled(job_id):
                    raise ImportCancelled()
                progress("products", runner.total, runner.processed,
                         runner.created, runner.updated, runner.skipped,
                         runner.failed,
                         f"Оброблено {runner.processed}/{runner.total}",
                         current_item=getattr(prod, "supplier_sku", None) or getattr(prod, "sku", None) or "",
                         error_count=len(runner.errors), warning_count=len(runner.warnings))

        # Drain the trailing partial batch before final cancellation check.
        _drain_pending(force=True)

        if _cancelled(job_id):
            raise ImportCancelled()

        # ── Availability synchronization ────────────────────────────────────
        # A price list that skipped a page or a category is not a successful
        # import.  Raise before finalize so the job is FAILED and previous
        # stock is left as it was.  No size threshold is consulted.
        if getattr(importer, "feed_is_complete", True) is False:
            runner.rollback_catalog_transaction()
            raise RuntimeError(
                "Прайс постачальника отримано не повністю. "
                "Імпорт зупинено, наявність не змінювалась."
            )
        price_failed = int(getattr(stats, "failed", 0) or 0)
        feed_complete = (
            not _cancelled(job_id)
            and not runner.failed
            and price_failed == 0
        )
        if not feed_complete:
            _log(conn, job_id, "ERROR",
                 "Імпорт прайса не завершено — наявність товарів, "
                 "яких немає у фіді, не змінювалася")
        runner.finalize(feed_complete=feed_complete)
        if feed_complete:
            runner.commit_catalog_transaction()
        else:
            runner.rollback_catalog_transaction()
            runner.errors.append(
                "Зміни наявності цього імпорту скасовано. "
                "Каталог залишився у стані до початку імпорту."
            )

        # ── Content pass: technical characteristics ─────────────────────────
        # Runs AFTER the price transaction has committed, because the content
        # feed joins to products through supplier_products.product_id.
        # Best-effort: a failure here must never discard the price data already
        # written.  A price import that rolled back has nothing committed for
        # this pass to update, so it does not run.
        content_stats = None
        if feed_complete:
            content_stats = _run_content_import(
                supplier_code, conn, job_id, progress=progress,
                price_counters={
                    "total": runner.total,
                    "processed": runner.processed,
                    "created": runner.created,
                    "updated": runner.updated,
                    "skipped": runner.skipped,
                    "failed": runner.failed,
                },
            )
        if content_stats:
            _unmapped = content_stats.get("params_unmapped")
            if _unmapped is None:
                _unmapped = content_stats.get("attributes_unmapped", 0)
            stats.warnings.append(
                f"Контент-імпорт: товарів оновлено "
                f"{content_stats.get('products_updated', 0)}, атрибутів "
                f"записано {content_stats.get('attributes_written', 0)}, "
                f"без маппінгу {_unmapped}"
            )
        elif supplier_code in CONTENT_IMPORT_SUPPLIERS:
            stats.warnings.append(
                "Контент-імпорт не виконано — технічні характеристики "
                "не оновлено (перегляньте журнал імпорту)"
            )

        for w in runner.warnings:
            _log(conn, job_id, "WARNING", w)

        if hasattr(stats, "warnings") and stats.warnings:
            for w in stats.warnings:
                _log(conn, job_id, "WARNING", w)

        if hasattr(stats, "warnings") and stats.warnings:
            for w in stats.warnings:
                _log(conn, job_id, "WARNING", w)

        # Log structured unmapped data warnings
        if hasattr(stats, "has_unmapped") and stats.has_unmapped:
            n_cats = len(stats.unmapped_categories)
            n_attrs = len(stats.unmapped_attributes)
            n_vals = sum(len(inner) for inner in stats.unmapped_attribute_values.values())
            if n_cats:
                _log(conn, job_id, "WARNING",
                     f"Категорій без маппінгу: {stats.skipped} товарів, {n_cats} унікальних категорій")
            if n_attrs:
                _log(conn, job_id, "WARNING",
                     f"Атрибутів без маппінгу: {n_attrs} унікальних назв")
            if n_vals:
                _log(conn, job_id, "WARNING",
                     f"Значень атрибутів без маппінгу: {n_vals} унікальних пар (атрибут, значення)")

        for e in runner.errors:
            _log(conn, job_id, "ERROR", str(e))

        # Build structured result_stats from the shared ImportStats.
        result_stats = stats.merge_runner_stats(runner)
        if content_stats:
            result_stats["content"] = content_stats

        # Determine the DB status: map new statuses to the importjobstatus enum.
        # COMPLETED -> SUCCEEDED, COMPLETED_WITH_WARNINGS -> SUCCEEDED (stored
        # in stats_json for the admin report).  FAILED stays FAILED.
        db_status = "SUCCEEDED"
        if result_stats["status"] == "FAILED":
            db_status = "FAILED"

        # A failed run must never be announced as a successful completion.  The
        # admin UI renders progress.message verbatim, so emitting "Імпорт
        # завершено" here made a failed job (e.g. supplier API error 107, or a
        # snapshot where nothing could be created) look successful.  Surface the
        # real reason instead.  Counters are NOT inflated: processed/created/
        # updated/failed keep whatever actually happened.
        failure_reason = _failure_reason(result_stats)
        if db_status == "FAILED":
            progress_msg = f"Імпорт завершився помилкою. {failure_reason}"
            stage = "failed"
        else:
            progress_msg = f"Імпорт завершено. Створено: {result_stats['created']}, Оновлено: {result_stats['updated']}"
            if result_stats["status"] == "COMPLETED_WITH_WARNINGS":
                progress_msg += " (з попередженнями: невідображені дані)"
            stage = "completed"

        progress(stage, result_stats["total"], result_stats["processed"],
                 result_stats["created"], result_stats["updated"],
                 result_stats["skipped"], result_stats["failed"],
                 progress_msg,
                 error_count=len(result_stats["errors"]),
                 warning_count=len(result_stats["warnings"]))
        _log(conn, job_id, db_status, progress_msg)

        # Persist the real cause so the report can show it via error_message.
        error_details = (
            {"error": progress_msg} if db_status == "FAILED" else None
        )

        cur = conn.cursor()
        cur.execute(
            "UPDATE import_jobs SET status=%s, finished_at=NOW(),"
            " updated_at=NOW(), heartbeat_at=NOW(), last_activity_at=NOW(),"
            " stats_json=%s, total_count=%s, processed_count=%s, created_count=%s,"
            " updated_count=%s, skipped_count=%s, failed_count=%s,"
            " error_count=%s, warning_count=%s, error_details_json=%s"
            " WHERE id=%s",
            (db_status, json.dumps(result_stats, ensure_ascii=False),
             result_stats["total"], result_stats["processed"],
             result_stats["created"], result_stats["updated"],
             result_stats["skipped"], result_stats["failed"],
             len(result_stats["errors"]), len(result_stats["warnings"]),
             json.dumps(error_details, ensure_ascii=False) if error_details else None,
             job_id),
        )
        conn.commit()
        cur.close()

        return {"success": db_status == "SUCCEEDED", "supplier": supplier_code,
                "import_type": import_type, "stats": result_stats}

    except ImportCancelled:
        cancelled = True
        if runner is not None:
            try:
                runner.rollback_catalog_transaction()
            except Exception:
                pass
        from app.imports.job_health import CANCEL_DONE_MSG
        try:
            _log(conn, job_id, "INFO", CANCEL_DONE_MSG)
            cur = conn.cursor()
            cur.execute(
                "UPDATE import_jobs SET status='CANCELLED', finished_at=NOW(),"
                " updated_at=NOW(), cancel_requested=TRUE, error_details_json=%s"
                " WHERE id=%s AND status IN ('QUEUED','RUNNING')",
                (json.dumps({"reason": CANCEL_DONE_MSG}, ensure_ascii=False), job_id),
            )
            conn.commit()
            cur.close()
        except Exception:
            pass
        return {"success": False, "cancelled": True}

    except Exception as exc:
        if runner is not None:
            try:
                runner.rollback_catalog_transaction()
            except Exception:
                pass
        try:
            _log(conn, job_id, "ERROR", f"Помилка імпорту: {exc}")
            cur = conn.cursor()
            cur.execute(
                "UPDATE import_jobs SET status='FAILED', finished_at=NOW(),"
                " updated_at=NOW(), error_details_json=%s WHERE id=%s",
                (json.dumps({"error": str(exc)}, ensure_ascii=False), job_id),
            )
            conn.commit()
            cur.close()
        except Exception:
            pass
        return {"success": False, "error": str(exc)}

    finally:
        if heartbeat_stop is not None:
            heartbeat_stop.set()
            del heartbeat_stop
        try:
            set_db_resolver(None)
        except Exception:
            pass
        try:
            _cleanup_supplier_temp_files(supplier_code, job_id=job_id)
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass
