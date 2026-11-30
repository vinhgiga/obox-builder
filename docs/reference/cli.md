# Command-line reference

The `obox` command provides project and app scaffolding, database migrations,
static asset collection, user administration, background jobs, and webhook
maintenance.

Use `obox COMMAND --help` or `obox jobs ACTION --help` to see the options for
your installed version.

## `startproject`

```text
obox startproject NAME [DIRECTORY]
```

Create a project skeleton. `NAME` must be a valid Python identifier. If
`DIRECTORY` is omitted, Obox creates a new directory named `NAME`. If it is
provided, it may be an existing directory; unrelated files are preserved and
generated files are never overwritten.

The command creates:

- `settings.py` and `main.py`
- `.editorconfig` and `justfile`

The generated settings use SQLite and a generated secret key. Apply the initial
schema before creating an administrator:

```sh
uv run obox migrate
uv run obox createsuperuser
```

## `startapp`

```text
obox startapp NAME [DIRECTORY]
```

Create an app package for a valid Python identifier or dotted import path, such
as `app.products`. Without `DIRECTORY`, dotted name parts become directories in
the current working directory. Intermediate directories are namespace
packages, and the app directory contains `__init__.py`, `apps.py`, and
`models.py`.

An explicit `DIRECTORY` may already exist. Unrelated files are preserved, and
generated files are never overwritten. The app config is not added to
`INSTALLED_APPS` automatically; add the printed config path yourself. The last
name part becomes the app label, which determines the default UI and API URL
prefixes. Use lowercase `snake_case` names for lowercase URL prefixes.

```sh
uv run obox startapp app.products
```

## Database migrations

```text
obox makemigrations [app ...] [-m MESSAGE] [--empty | --check | --dry-run]
obox migrate [app [target]] [--plan] [--yes]
obox showmigrations [app ...]
```

Migration commands accept `--settings MODULE` and use the default database.
App arguments are labels from `INSTALLED_APPS`. Revisions live in each app's
`migrations/` directory and share the database's `alembic_version` table.

Run `obox migrate` before generating revisions against a development database.
`makemigrations` compares the selected apps' model tables with that database.
It writes a revision only when there are changes. Review and commit the output.
`--dry-run` previews changes and `--check` exits with status 1 if changes are
pending or the database is behind. Use `--empty` with one app for data
migrations, table renames and drops, or schema changes Alembic cannot detect.

Models inheriting from `obox.db.Base` share metadata with contrib models.
Use a foreign key such as `ForeignKey("obox_auth_users.id")` for references
to auth. For a `relationship()` across ORM registries, pass the target model
class or a callable. Calls to `Base.metadata.create_all()` and `drop_all()`
target every table in the shared metadata unless given an explicit `tables=`
argument.

Declare standalone SQLAlchemy tables in `AppConfig.migration_tables`.
Model-owned tables from installed apps are identified through their
`AppConfig`. Table names must be unique within a database schema.

`migrate` applies all pending revisions by default. Give an app label to apply
its branch and prerequisites. The optional target accepts `head`, `zero`, a
revision ID, or a unique ID prefix. Use `--plan` to see the affected revisions
before running a downgrade, which can also revert dependent apps. A downgrade
requires explicit confirmation. Pass `--yes` for unattended use.
`showmigrations` lists applied and pending revisions by app.

## `collectstatic`

```text
obox collectstatic DIRECTORY
```

Copy Obox's packaged static assets into `DIRECTORY`. The command prints the
asset manifest as JSON. Configure the same persistent directory as
`STATIC_ROOT` when the application serves collected assets.

## `createsuperuser`

```text
obox createsuperuser [--settings MODULE] [--username NAME] [--noinput]
```

The interactive mode prompts for a username and password. Passwords are checked
with the configured `AUTH_PASSWORD_VALIDATORS`.

With `--noinput`, supply the username with
`--username` or `OBOX_SUPERUSER_USERNAME`, and the password with
`OBOX_SUPERUSER_PASSWORD`. This mode is intended for controlled provisioning;
keep the password out of command arguments and logs.

`--settings` chooses the settings module. The default is
`OBOX_SETTINGS_MODULE`, or `settings` when the environment variable is unset.
Apply the database schema with `uv run obox migrate` before using the command.

## `jobs`

```text
obox jobs [--settings MODULE] [--module MODULE] ACTION
```

`--settings` chooses the settings module, defaulting to `OBOX_SETTINGS_MODULE`
or `settings`. `--module` may be repeated to import task modules. If omitted,
Obox imports `<settings-package>.jobs.tasks`, or `tasks` for a top-level
`settings` module, when that module exists. Importing a task module registers
its task functions.

### `jobs worker`

```text
obox jobs [--settings MODULE] [--module MODULE] worker
    [--queue NAME ...] [--concurrency N] [--once]
```

Run a worker. `--queue` may be repeated; the default queue is `default`.
`--concurrency` sets the worker concurrency and defaults to `1`. `--once` checks
for one task, processes it if available, and exits instead of waiting for
shutdown.

### `jobs enqueue`

```text
obox jobs [--settings MODULE] [--module MODULE] enqueue NAME
    [--args JSON] [--kwargs JSON]
```

Enqueue a registered task. `--args` is a JSON array of positional arguments and
defaults to `[]`. `--kwargs` is a JSON object and defaults to `{}`. The command
prints the new task ID.

### `jobs status`, `jobs retry`, and `jobs revoke`

```text
obox jobs [--settings MODULE] [--module MODULE] status ID
obox jobs [--settings MODULE] [--module MODULE] retry ID
obox jobs [--settings MODULE] [--module MODULE] revoke ID
```

`status` prints the task record as JSON. `retry` requests another attempt for a
task, and `revoke` prevents further execution according to the task state; both
print the result of the operation.

### `jobs purge`

```text
obox jobs [--settings MODULE] [--module MODULE] purge [--days N]
```

Delete completed tasks and their attempt records older than `N` days. `N`
defaults to `30` and must be non-negative. The command prints the number of
deleted tasks.

Add `obox.contrib.jobs.apps.JobsConfig` to `INSTALLED_APPS` and apply its
schema with `uv run obox migrate` before using the worker or management commands.

## `webhooks`

```text
obox webhooks {worker,prune} --app MODULE:ATTRIBUTE [--factory] [--once]
```

The host application must install the Webhooks feature. `--app` identifies the
FastAPI app or Obox runtime; `--factory` calls the named attribute before
loading the runtime.

```text
obox webhooks worker --app app.main:app [--factory] [--once]
obox webhooks prune --app app.main:app [--factory]
```

`worker` runs the delivery loop until it receives a shutdown signal. With
`--once`, it performs one pass and exits. `prune` removes eligible historical
delivery records once, then exits. Apply the database schema with
`uv run obox migrate` before running either command.
