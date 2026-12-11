# Scope 0.8: Improvements and fixes

## Breaking changes

Use `obox createproject` and `obox createapp` to scaffold projects and apps.
Update scripts that call `obox startproject` or `obox startapp`.

## Improvements

Use `obox dev` from the project directory to run `main:app` with reload, or
specify a different ASGI app with `--entrypoint`. The CLI also runs with
`python -m obox`.

Select an auth configuration class in `Settings.apps` to customize the login
form, password policy, or landing page. Add SSO to Obox sessions or use the
host application's session with Obox accounts and permissions.

## Fixes
