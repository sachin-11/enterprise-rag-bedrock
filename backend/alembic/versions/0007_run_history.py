"""Copies of LangSmith run data that the admin page reads."""

import sqlalchemy as sa
from alembic import op

revision = "0007_run_history"
down_revision = "0006_drive_sync"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "run_history",
        sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("user_id", sa.String(128)),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True)),
        sa.Column("is_error", sa.Boolean(), nullable=False),
        sa.Column("total_cost", sa.Float(), nullable=False),
        sa.Column("cache_hit", sa.Boolean()),
        sa.Column("gap_question", sa.Text()),
        sa.Column("rating_count", sa.Integer(), nullable=False),
        sa.Column("positive_count", sa.Integer(), nullable=False),
    )
    op.create_index("ix_run_history_tenant_start", "run_history", ["tenant_id", "start_time"])
    op.create_table(
        "run_history_sync",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("synced_through", sa.DateTime(timezone=True)),
        sa.Column("covered_from", sa.DateTime(timezone=True)),
    )


def downgrade():
    op.drop_table("run_history_sync")
    op.drop_table("run_history")
