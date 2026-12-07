from alembic import op

revision = "obox_auth_0002"
down_revision = "obox_auth_0001"


def upgrade() -> None:
    op.execute(
        "UPDATE obox_role_permission SET permission = 'admin.auth.superuser' "
        "WHERE permission = 'obox.superuser'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE obox_role_permission SET permission = 'obox.superuser' "
        "WHERE permission = 'admin.auth.superuser'"
    )
