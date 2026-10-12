"""065: Product image local storage metadata.

- ``media_files.source_url`` — normalized supplier URL for skip-redownload
- ``product_image_fetch_failures`` — recorded download errors for retry/migration
"""

from __future__ import annotations

from alembic import op

revision = "065_product_image_storage"
down_revision = "064_deployment_pipeline_safety"
branch_labels = None
depends_on = None

# Executed one statement per op.execute() call. asyncpg (the driver used by
# migrations/env.py) rejects multiple commands in a single prepared statement
# ("cannot insert multiple commands into a prepared statement"), so the DDL
# must be split. Statements and their order are unchanged.
UPGRADE_STATEMENTS = [
    "ALTER TABLE media_files"
    " ADD COLUMN IF NOT EXISTS source_url VARCHAR(1000) NULL",
    "CREATE INDEX IF NOT EXISTS ix_media_files_source_url"
    " ON media_files (source_url)"
    " WHERE source_url IS NOT NULL",
    "CREATE TABLE IF NOT EXISTS product_image_fetch_failures ("
    " id SERIAL PRIMARY KEY,"
    " source_url VARCHAR(1000) NOT NULL,"
    " product_id INTEGER NOT NULL DEFAULT 0,"
    " error_code VARCHAR(64) NOT NULL,"
    " error_message TEXT NOT NULL,"
    " last_attempt_at TIMESTAMP NOT NULL DEFAULT NOW(),"
    " attempt_count INTEGER NOT NULL DEFAULT 1,"
    " created_at TIMESTAMP NOT NULL DEFAULT NOW(),"
    " updated_at TIMESTAMP NOT NULL DEFAULT NOW(),"
    " CONSTRAINT uq_product_image_fetch_failures_source_product"
    " UNIQUE (source_url, product_id))",
    "CREATE INDEX IF NOT EXISTS ix_product_image_fetch_failures_product"
    " ON product_image_fetch_failures (product_id)"
    " WHERE product_id <> 0",
]


def upgrade() -> None:
    for stmt in UPGRADE_STATEMENTS:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS product_image_fetch_failures")
    op.execute("DROP INDEX IF EXISTS ix_media_files_source_url")
    op.execute("ALTER TABLE media_files DROP COLUMN IF EXISTS source_url")
