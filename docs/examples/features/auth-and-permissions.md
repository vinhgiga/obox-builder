# Authentication and permissions

Include `obox.contrib.auth.apps.AuthConfig` in `INSTALLED_APPS` and run
`uv run obox migrate`. Create the first administrator with
`uv run obox createsuperuser`.

Open `/auth/login`, then use `/auth/users` and `/auth/roles` to grant model and
custom route permissions. The account page is governed by `auth.use_account`.
Installing the API token feature with `AUTH = {"api_tokens": True}` allows
users with account access to create scoped tokens.

The login page links to `/auth/password_reset/`. Configure `PASSWORD_RESET_BASE_URL`
and the `EMAIL_*` settings to send password reset links through SMTP. Reset links
expire after `PASSWORD_RESET_TIMEOUT` seconds (three days by default). The reset
pages follow Django's `/password_reset/`, `/password_reset/done/`,
`/reset/<uidb64>/<token>/`, and `/reset/done/` route pattern under `/auth`.

See [access control](../../features/access-control.md) for a protected native
FastAPI route and the default model permission names.
