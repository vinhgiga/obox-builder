"""Alembic environment used by the Obox migration commands."""

from alembic import context

from obox.db.migrations.autogenerate import render_item

config = context.config
context.configure(
    connection=config.attributes.get("connection"),
    dialect_name=config.attributes.get("dialect_name"),
    render_as_batch=True,
    render_item=render_item,
    transaction_per_migration=True,
)
with context.begin_transaction():
    context.run_migrations()
