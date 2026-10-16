"""067: Add Google OAuth account linking.

Adds ``google_sub`` to ``users`` so a Gadgeto account can be linked to a
Google account (identified by Google's immutable ``sub`` claim), and makes
``password_hash`` nullable so users who register/sign in solely via Google
do not need a password.

A unique constraint on ``google_sub`` guarantees one Google account cannot
be linked to multiple Gadgeto users. NULL values are distinct in PostgreSQL,
so the constraint does not affect users without a Google link.

Prepared only — NOT applied to any database by this change.
"""

from alembic import op
import sqlalchemy as sa

revision = "067_google_auth"
down_revision = "066_min_order_amount"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("google_sub", sa.String(length=255), nullable=True),
    )
    op.create_unique_constraint("uq_users_google_sub", "users", ["google_sub"])
    op.alter_column(
        "users",
        "password_hash",
        existing_type=sa.String(length=255),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "users",
        "password_hash",
        existing_type=sa.String(length=255),
        nullable=False,
    )
    op.drop_constraint("uq_users_google_sub", "users", type_="unique")
    op.drop_column("users", "google_sub")
