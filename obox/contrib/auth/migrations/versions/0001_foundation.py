import sqlalchemy as sa
from alembic import op

revision = "obox_auth_0001"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "obox_user",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("username", sa.String(150), nullable=False),
        sa.Column("password_hash", sa.String(512), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("superuser", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("username", name="uq_obox_user_username"),
    )
    op.create_table(
        "obox_role",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(150), nullable=False),
        sa.UniqueConstraint("name", name="uq_obox_role_name"),
    )
    op.create_table(
        "obox_user_role",
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("obox_user.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "role_id",
            sa.Integer(),
            sa.ForeignKey("obox_role.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_table(
        "obox_role_permission",
        sa.Column(
            "role_id",
            sa.Integer(),
            sa.ForeignKey("obox_role.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("permission", sa.String(200), primary_key=True),
    )
    op.create_table(
        "obox_login_session",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("obox_user.id", ondelete="CASCADE")),
        sa.Column("csrf_token", sa.String(64), nullable=False),
        sa.Column("expires", sa.Integer(), nullable=False),
    )
    op.create_index("ix_obox_login_session_expires", "obox_login_session", ["expires"])


def downgrade() -> None:
    op.drop_table("obox_login_session")
    op.drop_table("obox_role_permission")
    op.drop_table("obox_user_role")
    op.drop_table("obox_role")
    op.drop_table("obox_user")
