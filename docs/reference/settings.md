# Settings

Obox settings are process configuration. Set `OBOX_SETTINGS_MODULE` to a
Python module before accessing `obox.conf.settings`:

```sh
export OBOX_SETTINGS_MODULE=project.settings
```

The settings object loads the module on first access, copies its uppercase
attributes, and fills missing values from Obox defaults. Access without a
settings module raises `ImproperlyConfigured`. Alternatively, call
`settings.configure(**options)` once before accessing settings. Names must be
uppercase; a second call raises `RuntimeError`. Settings are not request-local
state.

## Core settings

| Setting | Default | Runtime effect |
| --- | --- | --- |
| `DEBUG` | `False` | Used as the default for the Auth feature's secure cookie setting. |
| `SECRET_KEY` | `""` | Signing key for CSRF, password reset links, Activity cursors, and Analytics selectors. Configure a random key of at least 32 bytes and share it across deployed workers. |
| `API_PREFIX` | `"/v0"` | Default prefix for REST API routes, including the Auth API. |
| `INSTALLED_APPS` | `[]` | App configuration classes loaded during Obox setup. |
| `DATABASES` | `{}` | Database configuration. Obox supports only the `default` alias. |
| `TEMPLATE_DIRS` | `[]` | Directories searched before application and bundled templates. |
| `STATIC_ROOT` | `None` | Persistent output directory used for collected assets. |
| `MEDIA_ROOT` | `""` | Default root passed to the Files feature. |
| `LOGIN_REDIRECT_URL` | `None` | Optional destination used by the Auth feature after login. When unset, Auth redirects to its profile route or the site root. |
| `AUTH_PASSWORD_VALIDATORS` | `[]` | Password validator declarations passed to the Auth feature. |
| `PASSWORD_RESET_TIMEOUT` | `259200` | Lifetime in seconds for password reset links. |
| `PASSWORD_RESET_BASE_URL` | `None` | Public HTTP(S) origin used in reset emails. Set this in production to the canonical site origin. |
| `SECRET_KEY_FALLBACKS` | `[]` | Previous signing secrets accepted while validating password reset links during key rotation. |
| `EMAIL_HOST` / `EMAIL_PORT` | `localhost` / `25` | SMTP server used for password reset messages. |
| `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | `""` / `""` | Optional SMTP credentials. |
| `EMAIL_USE_TLS` / `EMAIL_USE_SSL` | `False` / `False` | Enable SMTP STARTTLS or implicit TLS; do not enable both. |
| `DEFAULT_FROM_EMAIL` | `webmaster@localhost` | Sender address for reset emails. |
| `TIME_ZONE` | `"UTC"` | Time zone used to interpret naive datetimes when `USE_TZ` is enabled. |
| `USE_TZ` | `True` | Controls time-zone handling for form `DateTimeField` values. |

Obox serves framework assets under `/_static/` relative to the UI prefix.
`STATIC_ROOT` controls the output directory for collected assets.

Obox also declares defaults for `MEDIA_URL` and `LANGUAGE_CODE`. Media routes
and UI language use application configuration. Auth routes, user models, and
backends use the Auth feature configuration.

The Auth feature accepts a `login_redirect` callback in the `AUTH` dictionary.
It receives `(request, principal)` after successful login and can return a path,
route name, or `None` to use `LOGIN_REDIRECT_URL` (or the profile route/site root
when that setting is unset). The callback can be synchronous or asynchronous.
A safe same-site `next` URL takes precedence. Redirects only choose a landing
page; protect each page with its own permission checks.

## Database configuration

Configure a `default` database. When `ENGINE` is omitted, SQLite is used. The
SQLite engine uses `aiosqlite`; the PostgreSQL engine uses `asyncpg`.

```python
DATABASES = {
    "default": {
        "ENGINE": "obox.db.backends.sqlite3",
        "NAME": "db.sqlite3",
    },
}
```

For PostgreSQL, set `ENGINE` to `obox.db.backends.postgresql` and configure
`NAME`, `USER`, `PASSWORD`, `HOST`, and optional `PORT`. `OPTIONS` is passed to
SQLAlchemy as driver connection arguments.

```python
DATABASES = {
    "default": {
        "ENGINE": "obox.db.backends.postgresql",
        "NAME": "app",
        "USER": "app",
        "PASSWORD": "load-from-the-environment",
        "HOST": "localhost",
        "PORT": "5432",
        "OPTIONS": {},
    },
}
```

Obox uses asynchronous SQLAlchemy sessions and transactions. The CLI does not
create database tables; run `uv run obox migrate` before using
database-backed features.

SQLite connections enforce foreign key constraints. Set `OPTIONS["timeout"]`
to change how long the SQLite driver waits on a locked database.

## Templates

Obox uses Jinja2. Set `TEMPLATE_DIRS` to search your template directories before
installed app `templates/` directories and the bundled templates.

```python
TEMPLATE_DIRS = [BASE_DIR / "templates"]
```

## CSRF cookie settings

These settings control the cookie used by HTML and cookie-authenticated APIs.

| Setting | Default |
| --- | --- |
| `CSRF_COOKIE_NAME` | `"csrftoken"` |
| `CSRF_COOKIE_AGE` | `31449600` seconds |
| `CSRF_COOKIE_PATH` | `"/"` |
| `CSRF_COOKIE_DOMAIN` | `None` |
| `CSRF_COOKIE_HTTPONLY` | `False` |
| `CSRF_COOKIE_SAMESITE` | `"lax"` |
| `CSRF_COOKIE_SECURE` | `False` |
| `CSRF_TRUSTED_ORIGINS` | `[]` |

Use secure cookies over HTTPS and add external origins only when the application
needs cross-origin unsafe requests. HTML views check CSRF on unsafe methods by
default. JSON API writes authenticated by cookies require `X-CSRFToken`.

## Feature settings

Optional feature apps read uppercase dictionaries named for the feature, such
as `AUTH`, `FILES`, `ACTIVITY`, `ANALYTICS`, and `WEBHOOKS`. Their entries are
passed to the corresponding feature constructor. `AUTH.secure` defaults to
`not DEBUG`; `FILES.root` defaults to `MEDIA_ROOT` and can be overridden in the
`FILES` dictionary. See the [feature reference](../features/index.md) for the
options exposed by each feature.

## Generated project settings

`obox startproject` writes a `Settings` class in `main.py` that inherits from
`obox.conf.BaseSettings`, validating setting types and rejecting unknown fields.
It supplies values that
differ from the library defaults: `DEBUG` reads `OBOX_DEBUG` and defaults to `True`,
`SECRET_KEY` reads `OBOX_SECRET_KEY` and falls back to a generated secret,
`API_PREFIX` is set to `"/v0"`, SQLite uses
`OBOX_DATABASE_NAME` or a project-local `db.sqlite3`, and the project sets
`TIME_ZONE = "UTC"`. The generated project sets `CSRF_COOKIE_SECURE = not DEBUG`.
`PROJECT_NAME` is generated from the project name and is
used as the FastAPI application title.
