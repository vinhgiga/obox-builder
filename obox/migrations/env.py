from alembic import context

config = context.config
options = config.attributes["obox_options"]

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
    )

with context.begin_transaction():
    context.run_migrations()
