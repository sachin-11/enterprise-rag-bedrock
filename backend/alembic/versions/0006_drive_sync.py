"""Google Drive folders whose files are kept as documents."""

import sqlalchemy as sa
from alembic import op

revision = "0006_drive_sync"
down_revision = "0005_user_groups"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "drive_folders",
        sa.Column("folder_id", sa.String(128), primary_key=True),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("connected_by", sa.String(128), nullable=False),
        sa.Column("group_ids", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sync_started_at", sa.DateTime(timezone=True)),
        sa.Column("last_synced_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.String(500)),
        sa.Column("unindexed_since", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_drive_folders_tenant_id", "drive_folders", ["tenant_id"])
    op.create_table(
        "drive_files",
        sa.Column(
            "folder_id", sa.String(128), sa.ForeignKey("drive_folders.folder_id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("file_id", sa.String(128), primary_key=True),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("document_id", sa.String(64)),
        sa.Column("revision", sa.String(128)),
        sa.Column("problem", sa.String(255)),
    )


def downgrade():
    op.drop_table("drive_files")
    op.drop_table("drive_folders")
