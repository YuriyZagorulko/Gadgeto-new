# LIVE backfill against gadgeto_test using the REAL marketplace APIs.
import json, os, time
os.environ["DATABASE_URL"] = (
    "postgresql+asyncpg://gadgeto_test:gadgeto_test@host.docker.internal:5432/gadgeto_test"
)
from app.channels.orders_run import start_order_sync, run_order_sync, RUN_TYPE_BACKFILL
from app.core.db_connect import admin_cursor

def run(channel, frm, to, label):
    rid = start_order_sync(channel, None, run_type=RUN_TYPE_BACKFILL,
                            date_from=frm, date_to=to)
    print(f"{label}: channel={channel} run={rid} window={frm}..{to}", flush=True)
    for _ in range(120):
        time.sleep(0.5)
        conn, cur = admin_cursor()
        cur.execute("SELECT status,total_count,processed_count,progress_json FROM sync_runs WHERE id=%s", (rid,))
        r = cur.fetchone(); conn.close()
        if r["status"] in ("SUCCEEDED", "PARTIAL", "FAILED"):
            p = json.loads(r["progress_json"] or "{}")
            print(f"  -> {r['status']}: processed={r['processed_count']} created={p.get('created')} "
                  f"updated={p.get('updated')} items={p.get('items')} errors={p.get('errors')} "
                  f"total={r['total_count'] or 'n/a'}", flush=True)
            return
    print("  -> TIMEOUT", flush=True)

run("prom",    "2026-09-24", "2026-09-30", "BACKFILL-1")
run("rozetka", "2026-09-24", "2026-09-30", "BACKFILL-2")
run("rozetka", "2026-09-24", "2026-09-30", "BACKFILL-3-repeat")
