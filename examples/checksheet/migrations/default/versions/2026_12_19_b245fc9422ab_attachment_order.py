"""Persist attachment order."""

import sqlalchemy as sa
from alembic import op

revision = "b245fc9422ab"
down_revision = "8bebc46a4391"


def upgrade() -> None:
    op.add_column(
        "obox_attachment", sa.Column("position", sa.Integer(), server_default="0", nullable=False)
    )


def downgrade() -> None:
    op.drop_column("obox_attachment", "position")
