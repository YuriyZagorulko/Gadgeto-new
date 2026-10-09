# Staging: deployment during long catalog-sync pipeline

**Do not run against production.** Use staging Coolify project + disposable DB.

## Prerequisites

- Migration `064_deployment_pipeline_safety` applied.
- Coolify **pre-deployment command** configured (see `docs/DEPLOYMENT.md`).
- Admin access to staging; automation enabled with a **short interval** or manual run.

## Procedure

1. **Start a long pipeline (synthetic)**  
   - Option A: manual «Запустити зараз» on `/admin` automation.  
   - Option B: enable one small supplier + one feed channel only to limit blast radius.  
   - Record `run_id` from `GET /admin/deployment/status` or automation status.

2. **Verify progress**  
   - `GET /admin/automation/runs/{run_id}` — phase `import`, heartbeats updating.  
   - `GET /admin/deployment/status` — `pipeline_active: true`, `deploy_permitted: false`.

3. **Trigger release while pipeline active**  
   - Run pre-deploy hook manually first:  
     `python -m app.cli release-gate wait-for-idle --timeout 120`  
     → expect exit **2** (timeout) if pipeline still running.  
   - Push/trigger Coolify deploy **without** skipping pre-hook → deploy must **not** complete while pipeline active.

4. **After pre-hook wait succeeds** (pipeline finished or test cancelled cooperatively)  
   - Deploy should: `release-gate arm` → `enter-migrate` → alembic → `complete`.  
   - New worker image active; `deployment.phase` = `idle`.

5. **Verify no duplicate success**  
   - Interrupted run must be `INTERRUPTED`, not `SUCCEEDED`.  
   - No second `RUNNING` row (partial unique index).

6. **Beat consistency**  
   - Compare worker and beat image IDs (`docker inspect`).  
   - Beat schedule file on `beat_schedule_data` volume only.

7. **Controlled worker crash**  
   - During synthetic run: `docker kill -s TERM gadgeto-celery-worker` (staging).  
   - Expect run → `INTERRUPTED`, lock released, `deploy_permitted` reflects idle after reconcile.

8. **Recovery**  
   - If `deployment.phase` = `failed`: `POST /admin/deployment/reset-failed-gate` (admin role).  
   - Rerun catalog sync manually after verifying supplier data.

## Pass criteria

- Pre-hook blocks deploy while `RUNNING` pipeline exists.  
- No premature `SUCCEEDED` on partial work.  
- No orphaned `deployment_control` in `migrating` after successful deploy.  
- Beat uses current application image (not stale `/app` volume).
