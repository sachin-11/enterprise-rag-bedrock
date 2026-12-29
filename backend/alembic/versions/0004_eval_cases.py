"""Test cases made from downvoted answers."""

import sqlalchemy as sa
from alembic import op

revision = "0004_eval_cases"
down_revision = "0003_api_tokens"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "eval_cases",
        sa.Column("tenant_id", sa.String(128), primary_key=True),
        sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("history", sa.JSON(), nullable=False),
        sa.Column("history_summary", sa.Text(), nullable=False),
        sa.Column("document_key", sa.Text(), nullable=True),
        sa.Column("asked_by", sa.String(128), nullable=False),
        sa.Column("asked_as_admin", sa.Boolean(), nullable=False),
        sa.Column("answerable", sa.Boolean(), nullable=False),
        sa.Column("expected_answer", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("eval_cases")
