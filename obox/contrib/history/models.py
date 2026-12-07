from sqlalchemy import JSON, BigInteger, Column, DateTime, Index, Integer, MetaData, String, Table

from obox.db.base import NAMING

history_table = Table(
    "obox_history",
    MetaData(naming_convention=NAMING),
    Column("id", BigInteger().with_variant(Integer(), "sqlite"), primary_key=True),
    Column("resource", String, nullable=False),
    Column("record_id", String, nullable=False),
    Column("action", String, nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("actor_id", Integer),
    Column("actor_label", String),
    Column("source", String, nullable=False),
    Column("request_id", String, nullable=False),
    Column("changes", JSON, nullable=False),
    Index("ix_obox_history_record", "resource", "record_id", "id"),
)
