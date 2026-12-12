import sqlalchemy as sa
from alembic import op

revision = "obox_comments_0001"
down_revision = None

ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "obox_discussion",
        sa.Column("id", ID, primary_key=True),
        sa.Column("resource", sa.String(), nullable=False),
        sa.Column("table_name", sa.String(), nullable=False),
        sa.Column("record_id", sa.String(), nullable=False),
        sa.UniqueConstraint("resource", "record_id", name="uq_obox_discussion_resource"),
    )
    op.create_index("ix_obox_discussion_record", "obox_discussion", ["table_name", "record_id"])
    op.create_table(
        "obox_comment",
        sa.Column("id", ID, primary_key=True),
        sa.Column(
            "discussion_id",
            ID,
            sa.ForeignKey("obox_discussion.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("parent_id", ID, sa.ForeignKey("obox_comment.id", ondelete="CASCADE")),
        sa.Column("author_id", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("attachments", sa.JSON(), nullable=False),
        sa.Column("created_at", TIME, nullable=False),
        sa.Column("edited_at", TIME),
        sa.Column("resolved_at", TIME),
        sa.Column("deleted", sa.Boolean(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_obox_comment_thread", "obox_comment", ["discussion_id", "parent_id", "id"])
    op.create_index("ix_obox_comment_parent", "obox_comment", ["parent_id"])


def downgrade() -> None:
    op.drop_table("obox_comment")
    op.drop_table("obox_discussion")
