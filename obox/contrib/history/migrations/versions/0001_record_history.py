import sqlalchemy as sa
from alembic import op

revision = "obox_history_0001"
down_revision = None


def upgrade() -> None:
    # Early installs created the same table in the auth migration chain.
    op.create_table(
        "obox_history",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True),
        sa.Column("resource", sa.String(), nullable=False),
        sa.Column("record_id", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.Integer()),
        sa.Column("actor_label", sa.String()),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("request_id", sa.String(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        if_not_exists=True,
    )
    op.create_index(
        "ix_obox_history_record",
        "obox_history",
        ["resource", "record_id", "id"],
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("obox_history")
