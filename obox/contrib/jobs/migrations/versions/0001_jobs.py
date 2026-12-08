import sqlalchemy as sa
from alembic import op

revision = "obox_jobs_0001"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "obox_task",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(155), nullable=False),
        sa.Column("queue", sa.String(155), nullable=False),
        sa.Column("args", sa.JSON(), nullable=False),
        sa.Column("kwargs", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("result", sa.JSON()),
        sa.Column("traceback", sa.Text()),
        sa.Column("worker", sa.String(155)),
        sa.Column("retries", sa.Integer(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("eta", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires", sa.DateTime(timezone=True)),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("date_created", sa.DateTime(timezone=True), nullable=False),
        sa.Column("date_done", sa.DateTime(timezone=True)),
        sa.Column("lock_token", sa.Uuid()),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("dedup_key", sa.String(255), unique=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'STARTED', 'RETRY', 'SUCCESS', 'FAILURE', 'REVOKED')",
            name="ck_obox_task_status",
        ),
        sa.CheckConstraint("retries >= 0 AND max_retries >= retries", name="ck_obox_task_retries"),
        sa.CheckConstraint("priority BETWEEN 0 AND 255", name="ck_obox_task_priority"),
        sa.CheckConstraint(
            "(status = 'STARTED' AND lock_token IS NOT NULL AND locked_until IS NOT NULL) OR "
            "(status <> 'STARTED' AND lock_token IS NULL AND locked_until IS NULL)",
            name="ck_obox_task_lease",
        ),
    )
    op.create_index("ix_obox_task_due", "obox_task", ["queue", "status", "eta"])
    op.create_index("ix_obox_task_expiry", "obox_task", ["queue", "status", "expires"])
    op.create_index("ix_obox_task_lease", "obox_task", ["queue", "status", "locked_until"])
    op.create_index("ix_obox_task_date_done", "obox_task", ["date_done"])
    op.create_table(
        "obox_task_attempt",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(36),
            sa.ForeignKey("obox_task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("retries", sa.Integer(), nullable=False),
        sa.Column("worker", sa.String(155), nullable=False),
        sa.Column("status", sa.String(9), nullable=False),
        sa.Column("date_started", sa.DateTime(timezone=True), nullable=False),
        sa.Column("date_done", sa.DateTime(timezone=True)),
        sa.Column("traceback", sa.Text()),
        sa.UniqueConstraint("task_id", "retries"),
        sa.CheckConstraint("retries >= 0", name="ck_obox_task_attempt_retries"),
        sa.CheckConstraint(
            "status IN ('STARTED', 'SUCCESS', 'FAILURE', 'ABANDONED', 'REVOKED')",
            name="ck_obox_task_attempt_status",
        ),
    )
    op.create_table(
        "obox_worker",
        sa.Column("hostname", sa.String(155), primary_key=True),
        sa.Column("pid", sa.Integer(), nullable=False),
        sa.Column("queues", sa.JSON(), nullable=False),
        sa.Column("concurrency", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stopped_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("concurrency >= 1", name="ck_obox_worker_concurrency"),
    )
    op.create_index("ix_obox_worker_heartbeat_at", "obox_worker", ["heartbeat_at"])


def downgrade() -> None:
    op.drop_table("obox_worker")
    op.drop_table("obox_task_attempt")
    op.drop_table("obox_task")
