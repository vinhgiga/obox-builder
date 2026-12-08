from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class UTCDateTime(sa.TypeDecorator[datetime]):
    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)


class JobsBase(DeclarativeBase):
    pass


class Task(JobsBase):
    __tablename__ = "obox_task"

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(155))
    queue: Mapped[str] = mapped_column(sa.String(155), default="default")
    args: Mapped[list[Any]] = mapped_column(sa.JSON, default=list)
    kwargs: Mapped[dict[str, Any]] = mapped_column(sa.JSON, default=dict)
    status: Mapped[str] = mapped_column(sa.String(8), default="PENDING")
    result: Mapped[Any | None] = mapped_column(sa.JSON(none_as_null=True))
    traceback: Mapped[str | None] = mapped_column(sa.Text)
    worker: Mapped[str | None] = mapped_column(sa.String(155))
    retries: Mapped[int] = mapped_column(default=0)
    max_retries: Mapped[int] = mapped_column(default=3)
    eta: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    expires: Mapped[datetime | None] = mapped_column(UTCDateTime())
    priority: Mapped[int] = mapped_column(default=0)
    date_created: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    date_done: Mapped[datetime | None] = mapped_column(UTCDateTime())
    lock_token: Mapped[UUID | None] = mapped_column()
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    dedup_key: Mapped[str | None] = mapped_column(sa.String(255), unique=True)

    __table_args__ = (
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
        sa.Index("ix_obox_task_due", "queue", "status", "eta"),
        sa.Index("ix_obox_task_expiry", "queue", "status", "expires"),
        sa.Index("ix_obox_task_lease", "queue", "status", "locked_until"),
        sa.Index("ix_obox_task_date_done", "date_done"),
    )


class TaskAttempt(JobsBase):
    __tablename__ = "obox_task_attempt"

    id: Mapped[int] = mapped_column(
        sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True
    )
    task_id: Mapped[str] = mapped_column(sa.ForeignKey("obox_task.id", ondelete="CASCADE"))
    retries: Mapped[int] = mapped_column()
    worker: Mapped[str] = mapped_column(sa.String(155))
    status: Mapped[str] = mapped_column(sa.String(9), default="STARTED")
    date_started: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    date_done: Mapped[datetime | None] = mapped_column(UTCDateTime())
    traceback: Mapped[str | None] = mapped_column(sa.Text)

    __table_args__ = (
        sa.UniqueConstraint("task_id", "retries"),
        sa.CheckConstraint("retries >= 0", name="ck_obox_task_attempt_retries"),
        sa.CheckConstraint(
            "status IN ('STARTED', 'SUCCESS', 'FAILURE', 'ABANDONED', 'REVOKED')",
            name="ck_obox_task_attempt_status",
        ),
    )


class Worker(JobsBase):
    __tablename__ = "obox_worker"

    hostname: Mapped[str] = mapped_column(sa.String(155), primary_key=True)
    pid: Mapped[int] = mapped_column()
    queues: Mapped[list[str]] = mapped_column(sa.JSON)
    concurrency: Mapped[int] = mapped_column()
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    heartbeat_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    stopped_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (sa.CheckConstraint("concurrency >= 1", name="ck_obox_worker_concurrency"),)
