# Authentication and permissions

Include `obox.contrib.auth.apps.AuthConfig` in `INSTALLED_APPS` and run
`uv run obox migrate`. Create the first administrator with
`uv run obox createsuperuser`.

Open `/auth/login`, then use `/auth/users` and `/auth/roles` to grant model and
custom route permissions. The account page is governed by `auth.use_account`.
Installing the API token feature with `AUTH = {"api_tokens": True}` allows
users with account access to create scoped tokens.

Use a callback in `settings.py` when landing pages depend on the signed-in user:

```python
def login_redirect(request, user):
    if user.is_superuser:
        return "/admin"
    if "guest" in user.roles:
        return "/guest"
    if "employee" in user.roles:
        return "/employee"
    return None


LOGIN_REDIRECT_URL = "/"
AUTH = {"login_redirect": login_redirect}
```

A safe `next` URL takes precedence. Return `None` for users who should use the
configured fallback; add this option to an existing `AUTH` dictionary if needed.

The login page links to `/auth/password_reset/`. Configure `PASSWORD_RESET_BASE_URL`
and the `EMAIL_*` settings to send password reset links through SMTP. Reset links
expire after `PASSWORD_RESET_TIMEOUT` seconds (three days by default). The reset
pages follow Django's `/password_reset/`, `/password_reset/done/`,
`/reset/<uidb64>/<token>/`, and `/reset/done/` route pattern under `/auth`.

See [access control](../../features/access-control.md) for a protected native
FastAPI route and the default model permission names.
