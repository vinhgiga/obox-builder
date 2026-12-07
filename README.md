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
The project index is also available at `/_obox`. Each installed app gets a
home page at `/_obox/apps/{app}` that lists accessible resources. To customize
it, declare a `HomeView` subclass in that app's `views.py` and set `template`
to a file in the app's `templates` directory.

## Run the reference app

From a checkout with Python 3.12+ and uv:

```sh
uv sync
cd examples/polls_project
uv run obox migrate
uv run obox createsuperuser
uv run uvicorn main:app --reload
```

Open `http://127.0.0.1:8000/`, sign in, and select **Polls**, then **Question**. Use
**Administration** to create regular users and grant them permissions through
roles. A reader viewing the Question grid needs `polls.question.list` and
`polls.choice.list` because the grid displays the associated choices.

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

In REST, a `choices` array
replaces the current set of choices in scope. An entry with an `id` edits an
existing choice, and an entry without an `id` creates one. A PATCH that omits
`choices` leaves the collection unchanged.

The HTML UI serves Tabler UI 1.8.1 and the Tabler Icons 3.55.0 glyphs used by
Obox's built-in templates. Apps that use additional icons can supply a
stylesheet through `AppConfig.styles`.

## Start a project

Install the Obox wheel in your uv environment and run:

```sh
obox startproject demo
cd demo
obox startapp polls
```

Add `"polls"` to `Settings.apps` in `settings.py`. Declare your models and
views, then run `uv run obox makemigrations -m initial`, `uv run obox migrate`
and `just dev`. The default database is SQLite. Set `OBOX_DATABASE_URL` to
a `postgresql+asyncpg://` URL to use PostgreSQL. Enable
`OBOX_ADMIN_ENABLED=true` to expose the superuser administration pages. Use
secure cookies when serving the application over HTTPS.

## REST and query

A model is exposed by a `ModelView`. Set `apis = ["list", "query", "read"]`
to open the default-order collection, the POST query, and GET by ID.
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
