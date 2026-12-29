"""PostgreSQL tenant, identity and conversation foundation."""

from alembic import op

from app.db.base import Base
from app.db.models import core

revision = "0001_postgres_foundation"
down_revision = None
branch_labels = None
depends_on = None


# Listed, so tables added to the models later are left to their own migrations.
TABLES = [
    model.__table__
    for model in (core.Tenant, core.User, core.Conversation, core.Message, core.ChannelIdentity)
]


def upgrade():
    Base.metadata.create_all(bind=op.get_bind(), tables=TABLES)


def downgrade():
    Base.metadata.drop_all(bind=op.get_bind(), tables=TABLES)
