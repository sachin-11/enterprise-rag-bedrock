"""Groups of members that documents can be shared with."""

import sqlalchemy as sa
from alembic import op

revision = "0005_user_groups"
down_revision = "0004_eval_cases"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_groups",
        sa.Column("group_id", sa.String(40), primary_key=True),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("uq_user_groups_tenant_name", "user_groups", ["tenant_id", sa.text("lower(name)")], unique=True)
    op.create_table(
        "user_group_members",
        sa.Column(
            "group_id", sa.String(40), sa.ForeignKey("user_groups.group_id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("user_id", sa.String(128), primary_key=True),
    )
    op.create_index("ix_user_group_members_user_id", "user_group_members", ["user_id"])


def downgrade():
    op.drop_table("user_group_members")
    op.drop_table("user_groups")
