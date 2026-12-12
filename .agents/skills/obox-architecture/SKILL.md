---
name: obox-architecture
description: Explain, extend, debug, or review the Obox framework and its apps in this repository. Use when tracing how app declarations become HTML, APIs, permissions, and database operations, or deciding which layer owns a change.
---

# Obox architecture

Obox is an async, code-first framework for data applications. An app declares
its models, data policies, and screens once. Obox binds those declarations to
HTML pages and JSON APIs that share the same query and persistence code.
It runs directly as an ASGI app or through `Obox.router` in a FastAPI host.

Read the root `AGENTS.md` for coding conventions and import rules. All paths
below are relative to the repository root. Start with the smallest declaration
that exercises the requested behavior. Prefer extending an existing declaration
or shared implementation over adding another route or abstraction.

## Trace a real resource

In `examples/polls_project/`, follow `settings.py` into `polls/apps.py` and
`polls/views.py`. Compare `ChoiceView`, which uses
`ModelView[Choice]` with generated defaults, with `QuestionView`, which sets
`resource = QuestionResource` and supplies explicit schemas. The latter's
model comes from `QuestionResource.model`.

| Declaration on QuestionView | Request | Permission |
| --- | --- | --- |
| `views` includes `QuestionGrid` | `GET /polls/question` | `polls.question.list` |
| `views` includes `"detail"` | `GET /polls/question/7` | `polls.question.read` |
| `apis` includes `"list"` | `GET /v0/polls/question` and `POST /v0/polls/question:query` | `polls.question.list` |
| `apis` includes `"update"` | `PATCH /v0/polls/question/7` | `polls.question.update` |

Use `ctx.url_for` with the registered route to build links so a host's
mount prefix survives. The paths above assume a root mount.

## Follow the binding process

1. `Settings.apps` lists Python package paths. Each package defines one
   `AppConfig` subclass in `apps.py`. Its `name` is the service identifier,
   defaulting to the final package segment. Use service names in `depends_on`.
   During lifespan, dependencies run `startup()` first and `shutdown()` last.
2. `AppConfig.routes` orders model views, standalone forms, and pages such as
   dashboards. In `obox/apps/registry.py`, `Registry.add_page` binds the service
   to the view's `name` or the snake_case model name. The resulting `ModelPage`
   holds the view, runtime `Resource`, and routes. Keep this binding in the
   registry so models and resources can be reused across services.
3. `Registry.add_page_routes` generates routes from independent `views` and
   `apis` allowlists. Both default to empty. URL segments replace underscores
   with hyphens. Permissions retain underscores in `service.resource.action`.
   Use `ResourceName.permission()` in framework code.
4. `obox/web/application.py` registers the routes, builds the request context,
   checks access, and dispatches to the handler. HTML can have a route-specific
   schema. Preserve `route.bound or route.page.resource` when building `Records`.

## Choose the owning layer

Follow the import direction in `AGENTS.md`, including under `TYPE_CHECKING`.
Framework modules import concrete module paths. Application code can import
the public exports from `obox`.

| Change | Start here |
| --- | --- |
| Shared names, permission syntax, errors | `obox/core/` stays standard-library only |
| Storage, field types, validation, widgets | `obox/db/`, `obox/schema/`, `obox/widgets.py` |
| Resource policy, generated schemas, persistence | In `obox/resource/`, inspect `ModelResource`, `meta.Resource`, and `service.Records` |
| Query payload, allowed paths, SQL, operators | In `obox/query/`, inspect `state.py`, `fields.py`, `compiler.py`, and `operators.py` |
| App-facing view classes and decorators | `obox/views/__init__.py` |
| Installation, route validation, migration ownership, scaffolding | `obox/apps/`, `obox/conf/`, `obox/migrations/`, `obox/cli/` |
| HTTP, OpenAPI, grid, forms, inline rows, rendering | `obox/web/` and its `templates/` and `static/` directories |

For auth, history, comments, files, jobs, or analytics, start in the matching
`obox/contrib/<app>/apps.py`. Check its dependencies and registration hooks
before changing the core registry. Keep provider-specific behavior in contrib.

## Preserve the contract

- **Exposure.** HTML uses `grid` and `detail` where the API uses `list` and
  `read`. API `list` includes `:query`. For `@action(permission="sync")` on
  `sync_data`, put `"sync_data"` in `apis`. The permission ends in `.sync`.
- **Public access.** `public_views` and `public_apis` must be subsets of their
  respective allowlists. Public reads require an explicit read schema.
  Public creation also needs an explicit create schema and auth for CSRF.
  Inline creation, attachment writes, updates, and deletes require authentication.
  Check `Registry.resolve_relation` when traversing related records so public
  access respects the exposed schema and surface.
- **Schemas.** Put optional `read_schema`, `create_schema`, and `update_schema`
  on `ModelView`. Obox derives missing schemas from the model. Override
  `schema` on an individual HTML view for local changes. Keep aliases,
  relation visibility, and field permissions isolated between views.
- **Grids.** Multiple `GridView` classes share one resource tab and `list`
  permission. The first uses the root URL. Others use `/grid/{slug}`.
  `fields`, `where`, `sort`, and `group` seed editable UI state. Enforce row
  restrictions in `ModelResource.scope()` and field access with `hidden`,
  `relations`, and query allowlists. For `filter`, `sort`, `search`, and
  `group`, `None` derives defaults and `[]` disables the operation.
- **Queries.** Trace grid and API inputs through `parse_query` into
  `Records.query`. `Fields` resolves aliases and checks field paths.
  `Compiler` combines scope with filters, search, grouping, and ordering.
  Use model field names in grid declarations. Check `Registry.seed_filter`
  and `Resource.public_name` when the wire format uses a different alias.
- **Columns.** Use `computed(expr)` for a SQL expression subject to query
  policy. Use `@field` for display-only cells. Treat `Html` as trusted markup.
  Put shared labels and widgets on `ModelView`.
- **Writes.** Trace generated forms and API mutations into `Records.persist`.
  Put shared hooks on `ModelResource`. Await the base `save_model` or
  `perform_delete` when extending the default behavior. Keep hooks in the
  request transaction so failures can roll back inline rows and history too.

## Verify the affected behavior

Run focused tests with `uv run pytest -q`. Start with `tests/test_contract.py`
for binding and schema isolation, `tests/test_foundation.py` for query and
access rules, `tests/test_polls.py` for inline writes, or
`tests/test_fastapi_integration.py` for mounting and lifecycle. For exposure
changes, check both allowed and denied requests and confirm omitted actions
stay unregistered. Run `just lint` for Ruff and import boundaries and
`just typecheck` for Pyright when changing framework code.
