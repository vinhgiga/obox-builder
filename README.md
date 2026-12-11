# Obox

Obox is a code-first, async-first framework for data applications. Declare
SQLAlchemy models and opt in to REST routes, Jinja views and permissions.

## Add Obox to FastAPI

```python
from fastapi import FastAPI
from obox import IndexView, Obox

app = FastAPI()
obox = Obox()
app.include_router(obox.router)
app.add_api_route("/", obox.index_view(IndexView), methods=["GET"], include_in_schema=False)
```

FastAPI serves the OpenAPI schema and docs at the URLs configured by the host.
The project index is also available at `/obox`. Application home pages at
`/obox/apps/{app}` list accessible resources. To customize
it, declare a `HomeView` subclass in that app's `views.py` and set `template`
to a file in the app's `templates` directory.

## Contrib apps

List the built-in apps you use in `Settings.apps` alongside your own apps.

```python
apps = ["obox.contrib.auth", "obox.contrib.history", "polls"]
```

`obox.contrib.auth` provides sessions, sign-in, permissions, and administration.
`obox.contrib.history` adds record history and requires auth. After
changing the installed apps, run `uv run obox migrate`. Each contrib app has
its own migration history. The project scaffold includes auth by default.

## Run the reference app

From a checkout with Python 3.12+ and uv:

```sh
uv sync
cd examples/polls_project
uv run obox migrate
uv run obox createsuperuser
uv run obox dev
```

Open `http://127.0.0.1:8000/`, sign in, and select **Polls**, then **Question**. Use
**Users** (`/user`) and **Roles** (`/role`) under **Administration** to create
regular users and grant them permissions through roles. A reader viewing the
Question grid needs `polls.question.list` and `polls.choice.list` because the
grid displays the associated choices.

The account menu opens your profile at `/profile`. You can change your
password there using your current password. Superusers can reset a regular
user's password from the user grid.

New and Edit Question let you add, edit, and remove choices in the same save.
Each inline row has a choice text field and a vote count that starts at zero. A Question's
delete form lists the choices it will remove. The inline editor checks the
corresponding Choice permissions for each change.

`QuestionSchema` declares `choices: list[ChoiceSchema]` using the SQLAlchemy
relationship name. The polls resource sets `schema = QuestionSchema` to share
these fields, and overrides `update_schema` to allow partial updates.
Each write operation uses its own schema override, then the shared `schema`
as a fallback. With neither configured, Obox generates inputs from model
columns and the relationships listed in `relations`. A field declared only in
`read_schema` does not enable writes to that relationship.

A create form gets its fields from the selected create schema. Use
`FormView.fields` to choose or reorder fields, and declare `widgets` with or
without a field list. On create, inline rows use the child resource's create
schema, and attachments can be uploaded through fields declared for create.

Override the async `ModelResource.save_model(self, item, data, *, operation)`
method to customize model-backed form, API, and inline writes. The model
already has its validated input assigned. For example, set `item.created_by`
from `self.ctx.user` when `operation == "create"`, then await
`super().save_model(item, data, operation=operation)` to flush the model and
obtain its ID. Flush any further model changes before returning so history
records them. Inline rows and attachments are saved after the hook, and Obox
commits the request transaction.

In REST, a `choices` array
replaces the current set of choices in scope. An entry with an `id` edits an
existing choice, and an entry without an `id` creates one. A PATCH that omits
`choices` leaves the collection unchanged.

The HTML UI serves Tabler UI 1.8.1 and the Tabler Icons 3.55.0 glyphs used by
Obox's built-in templates. Apps that use additional icons can supply a
stylesheet through `AppConfig.styles`.

## Create a project

From an Obox checkout, run `uv build --wheel`. From the directory where you
want to create the project, set `UV_FIND_LINKS` to the absolute path of the
wheel's directory so uv can resolve Obox in the generated project.

```sh
uvx --from /path/to/obox-0.8.0-py3-none-any.whl obox createproject demo
cd demo
uv run obox migrate
uv run obox dev
```

With pip, create and activate a Python 3.12+ virtual environment outside the new
project directory. Run `python -m venv .venv`, then `source .venv/bin/activate`
on Unix or `.\.venv\Scripts\Activate.ps1` in PowerShell. Install the wheel and
run the same commands with that environment's Python.

```sh
python -m pip install /path/to/obox-0.8.0-py3-none-any.whl
python -m obox createproject demo
cd demo
python -m obox migrate
python -m obox dev
```

The generated `main.py` serves `app = Obox()` directly and loads `settings.py`
by default. Open `http://127.0.0.1:8000/`. Use `uv run obox createsuperuser`
after migrations to create a sign-in account and `uv run obox check` to check
the project. Set `OBOX_SETTINGS_MODULE` to use a different settings module.
On Windows, run `obox dev` in a terminal so the reloader can restart the server.

To add an app, run `uv run obox createapp polls` and add `"polls"` to
`Settings.apps` in `settings.py`. Declare your models and views, then run
`uv run obox makemigrations -m initial` and `uv run obox migrate`.

The default database is SQLite. Set `OBOX_DATABASE_URL` to a
`postgresql+asyncpg://` URL to use PostgreSQL. Enable `OBOX_ADMIN_ENABLED=true`
to expose the superuser administration pages. For deployment, serve `main:app`
with your ASGI server, for example `python -m uvicorn main:app`. Enable secure
cookies when serving the application over HTTPS.

## Internationalization and localization

Obox selects the HTML language from the browser's `Accept-Language` header.
Set the default and enable additional locales in your project settings.

```python
from obox.conf import Settings as OboxSettings


class Settings(OboxSettings):
    default_locale: str = "en"
    supported_locales: list[str] = ["vi"]
    timezone: str = "Asia/Ho_Chi_Minh"
```

Obox includes English source text and a Vietnamese gettext catalog.
Run `just extract-messages` after changing framework messages. It regenerates
`obox/web/locale/messages.pot` from Python and Jinja and updates the existing
framework `.po` files.

An installed app can provide its own catalog at
`myapp/locale/vi/LC_MESSAGES/messages.po`. Create `myapp/locale`, then use
Babel to extract the app's message template and initialize the Vietnamese catalog.

```sh
uv run pybabel extract -F babel.cfg -o myapp/locale/messages.pot myapp
uv run pybabel init -i myapp/locale/messages.pot -d myapp/locale -l vi
```

Edit the translations in `messages.po`. Run `pybabel update` in place of
`pybabel init` when refreshing an existing catalog. To deploy compiled
catalogs, run `uv run pybabel compile -d myapp/locale`. Obox loads a
`messages.mo` when present and compiles `messages.po` in memory otherwise.
Recompile after editing a `.po` with an associated `.mo`.

Use `{{ _("Welcome, {name}", name=ctx.user.username) }}` in Jinja or
`ctx.locale.gettext("Orders")` in Python view callbacks. For strings translated
later by Obox, such as a view title, wrap the source string in
`gettext_noop()` from `obox.core.i18n` so Babel can extract it. Use
`pgettext(context, message)` for phrases whose translation depends on context,
and `ngettext(singular, plural, count)` for plurals with a localized `{count}`.

For `vi-VN`, Obox looks in `vi_VN/LC_MESSAGES`, then `vi/LC_MESSAGES`, then
uses the source text. For each locale, later installed app catalogs take
precedence over earlier ones and the framework catalog.

The grid and read-only forms format numbers and dates using the selected
locale. Custom templates can use `{{ localize(value) }}`. Displayed datetimes
use the configured IANA time zone (UTC by default), with naive datetimes
interpreted as UTC for display. Native form fields and REST payloads use
machine-readable values.

## REST and query

A model is exposed by a `ModelView`. Set `apis = ["list", "query", "read"]`
to open the default-order collection, the POST query, and GET by ID.
Generated URL segments use hyphens in place of underscores, such as
`/v0/sales/return-request` for the `sales.return_request` resource.
Collection and query share the `app.resource.list` permission. Generated
schemas use camelCase, so a model's `pub_date` is `pubDate` on the wire.
Declared schemas use their own aliases.

REST clients obtain a session cookie and token from `GET /v0/auth/csrf`.
Post credentials as JSON to `/v0/auth/login` with the cookie and the token in
`X-CSRF-Token`. Fetch a fresh CSRF token after login and send it with mutations.
FastAPI includes the exposed REST routes in the host application's OpenAPI schema.

```json
{
  "where": {"text": {"contains": "question", "mode": "insensitive"}},
  "orderBy": [{"pubDate": "desc"}],
  "include": {"choices": {"select": {"text": true}}},
  "take": 100
}
```

See the [0.1 scope](docs/release-notes/scope-0.1.md) for the DSL and limits.

## Development

Run `uv run --locked pre-commit install` once per checkout to run `just lint`
before each commit.

After changing a `ti-*` class in a built-in template, run `just build-font` to
regenerate the vendored icon CSS and WOFF2 font. The command uses pnpm and uv
to fetch the pinned Tabler Icons and FontTools versions.

Run `just lint`, `just typecheck` and `just test`. Set
`OBOX_TEST_DATABASE_URL` to an **empty database dedicated to tests** to run
the PostgreSQL integration tests. Add `OBOX_BENCHMARK=1` to benchmark 100-row
grid blocks. Browser tests use the optional `browser` dependency group:

```sh
uv run --group browser playwright install chromium
OBOX_BROWSER=1 uv run --group browser pytest tests/test_browser.py
```
