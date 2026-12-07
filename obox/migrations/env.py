from typing import Literal

from alembic import context

from obox.contrib.files.fields import AttachmentList

config = context.config
options = config.attributes["obox_options"]


def render_item(kind: str, item: object, _context: object) -> str | Literal[False]:
    return "sa.JSON()" if kind == "type" and isinstance(item, AttachmentList) else False


if context.is_offline_mode():
    context.configure(
        url=options.url,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table=options.version_table,
        render_as_batch=options.sqlite,
    )
else:
    context.configure(
        connection=config.attributes["connection"],
        target_metadata=options.metadata,
        include_name=options.include_name,
        include_object=options.include_object,
        version_table=options.version_table,
        render_as_batch=options.sqlite,
        compare_type=True,
        compare_server_default=True,
        render_item=render_item,
    )

with context.begin_transaction():
    context.run_migrations()
