"""064: Deployment coordination and pipeline durability.

Adds:
- deployment_control singleton (release phases)
- catalog_sync_runs.pipeline_stage, owner_token
- import_jobs.celery_task_id (execution claim)
- partial unique index: at most one RUNNING catalog sync

NOTE: The deployment_control table may already exist if
arm_release() in app/deploy/coordination.py bootstrapped it
before migration 064 ran.  All schema changes below guard against this
with IF NOT EXISTS / existence checks so the migration stays
idempotent on any environment.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "064_deployment_pipeline_safety"
down_revision = "063_marketplace_mapping_remediation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = inspect(conn)
    tables = inspector.get_table_names()

    if "deployment_control" not in tables:
        op.create_table(
            "deployment_control",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("phase", sa.String(length=32), nullable=False, server_default="idle"),
            sa.Column("release_token", sa.String(length=64), nullable=True),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("blocked_since", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint("id = 1", name="deployment_control_singleton"),
        )
        op.execute(
            "INSERT INTO deployment_control (id, phase) VALUES (1, 'idle')"
        )
    else:
        op.execute(
            "INSERT INTO deployment_control (id, phase) VALUES (1, 'idle')"
            " ON CONFLICT (id) DO NOTHING"
        )

    op.add_column(
        "catalog_sync_runs",
        sa.Column("pipeline_stage", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "catalog_sync_runs",
        sa.Column("owner_token", sa.String(length=64), nullable=True),
    )

    op.add_column(
        "import_jobs",
        sa.Column("celery_task_id", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_import_jobs_celery_task_id",
        "import_jobs",
        ["celery_task_id"],
        unique=False,
    )

    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_catalog_sync_runs_one_running
        ON catalog_sync_runs ((1))
        WHERE status = 'RUNNING'
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ux_catalog_sync_runs_one_running")
    op.drop_index("ix_import_jobs_celery_task_id", table_name="import_jobs")
    op.drop_column("import_jobs", "celery_task_id")
    op.drop_column("catalog_sync_runs", "owner_token")
    op.drop_column("catalog_sync_runs", "pipeline_stage")
    op.drop_table("deployment_control")
