import sqlalchemy as sa
from alembic import op

revision = "obox_files_0001"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "obox_file",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("table_name", sa.String(), nullable=False),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("uploader", sa.BigInteger(), nullable=False),
        sa.Column("target_id", sa.String()),
        sa.Column("owner_id", sa.String()),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(127), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("offset", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_obox_file_owner", "obox_file", ["table_name", "owner_id", "field"])
    op.create_index("ix_obox_file_cleanup", "obox_file", ["owner_id", "updated_at"])


def downgrade() -> None:
    op.drop_table("obox_file")
