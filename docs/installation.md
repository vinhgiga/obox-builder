# Installation

Python 3.11 or newer is required. Use `uv` for Python dependencies.

```sh
uv add obox-builder uvicorn
# PostgreSQL driver support:
uv add 'obox-builder[postgres]'
```

The distribution version is `0.1.0`. All application imports start with `obox`.
Uvicorn is the host server used by the examples and scaffold. Obox keeps the
server dependency in the host application. See [FastAPI deployment](https://fastapi.tiangolo.com/deployment/manually/).

SQLite's asynchronous driver is included. PostgreSQL uses asyncpg at runtime;
Obox runs Alembic migrations through its CLI. Obox does not create application
tables on startup.

```sh
uv run obox startproject example
cd example
uv run obox migrate
uv run obox createsuperuser
uv run uvicorn main:app --reload
```

The scaffold creates `main.py` with a `Settings` class and enables the bundled
auth migrations. Use `obox startapp` to create the package for your models and
register its `AppConfig` in `INSTALLED_APPS`, then run `uv run obox makemigrations` and review the generated
revisions before applying them.

Configure database credentials, `DEBUG = False`, and secure cookies in production.
The scaffold serves `/docs`, `/redoc`, and `/openapi.json` while `DEBUG` is
enabled; Obox protects them with the `site.view_api_docs` permission. Setting
`DEBUG = False` disables them. Pass a value such as
`docs_permission="site.api_docs"` to `Obox` to use another permission. Set
`SECRET_KEY` for Activity or Analytics and a persistent directory for Files.
See [settings](reference/settings.md) and [quickstart](examples/quickstart.md).
