# Obox

Obox is a code-first, async-first framework for data applications. Declare
SQLAlchemy models and opt in to REST routes, Jinja views and permissions.

## Run the reference app

From a checkout with Python 3.12+ and uv:

```sh
uv sync
cd examples/polls_project
uv run obox migrate
uv run obox createsuperuser
uv run uvicorn main:app --reload
```

Open `http://127.0.0.1:8000`, sign in, and select **Question**. Use
**Administration** to create regular users and grant them permissions through
roles. A reader viewing the Question grid needs `polls.question.list` and
`polls.choice.list` because the grid displays the associated choices.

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
Superusers can fetch the enabled REST schema at `/v0/openapi.json`.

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

Run `just lint`, `just typecheck` and `just test`. Set
`OBOX_TEST_DATABASE_URL` to an **empty database dedicated to tests** to run
the PostgreSQL integration tests. Add `OBOX_BENCHMARK=1` to benchmark 100-row
grid blocks. Browser tests use the optional `browser` dependency group:

```sh
uv run --group browser playwright install chromium
OBOX_BROWSER=1 uv run --group browser pytest tests/test_browser.py
```
