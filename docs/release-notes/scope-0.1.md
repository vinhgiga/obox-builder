# Scope 0.1: Foundation

## 1. Goal and non-goals

**Goal.** obox is a code-first, async-first application framework built on FastAPI and SQLAlchemy. A developer declares models, and optionally schemas, resources and views. obox derives from them:

- a REST API,
- a server-rendered UI with a spreadsheet-style grid (hide/show columns, filter, sort, group, search, summaries), detail pages and forms,
- permission names and flat role-based access control,
- database migrations.

The developer writes as little code as possible. Nothing is exposed unless the developer declares it.

**Non-goals for 0.1.**

- Runtime schema editing (no-code field creation).
- Real-time collaboration.
- Multi-tenancy and a row-level-permission framework (only a query-scope hook is provided).
- Per-link share tokens and public sharing of arbitrary data.
- Kanban, calendar, gallery and timeline views.
- File upload and attachments, record history, background jobs, new widgets (date picker, tree select, multi-select beyond native HTML controls), pivot tables and charts. These belong to scopes 0.2–0.6.

## 2. Acceptance criteria

| ID | Criterion |
|---|---|
| AC-1 | **Less code.** The reference `polls` app (§6) delivers CRUD forms, the full grid feature set, the REST API and RBAC in ≤ 40 non-blank, non-comment lines across `apps.py`, `models.py` and `views.py`. |
| AC-2 | **Pluggable apps.** An app directory copied into another obox project runs without edits, provided the target project lists it in `apps` and installs the apps it declares in `depends_on`. |
| AC-3 | **Scaffolding CLI.** `obox startproject demo`, then `obox startapp polls`, then `just dev`. Add the app to `Settings.apps` to enable it. |
| AC-4 | **Migrations CLI on Alembic.** `makemigrations`, `migrate`, `downgrade`, `showmigrations` work per app. A fresh database migrates all apps in dependency order. `obox check` fails when models and migrations drift. |
| AC-5 | **Type hints and editor support.** The framework ships `py.typed` and passes `pyright --strict`. |
| AC-6 | **Relationships.** Many-to-one, one-to-many and many-to-many work in the model, API, grid, filter, group and forms with no lazy-load errors under `AsyncSession`. |
| AC-7 | **Async.** No synchronous DB I/O anywhere in `obox/`. |
| AC-8 | **Jinja2 views.** All HTML is rendered by Jinja2 templates on the server. |
| AC-9 | **Smooth navigation.** Navigating between any two obox pages never reloads the document. |
| AC-10 | **Grid features.** Hide/show columns, filter (up to 3 nested levels), multi-column sort, group (up to 3 levels, collapsible), search and summaries (min, max, count, sum, average) work through the UI and the API, and both return identical data. |
| AC-11 | **Every route is guarded or explicitly public.** Each obox-generated route (HTML and API) depends on a permission check or is declared public in code. |
| AC-12 | **Virtual grid.** Rows load automatically while scrolling. A 100-row block responds in under 300 ms (p95) on PostgreSQL with an indexed sort. |
| AC-13 | **Public access.** A public view serves anonymous visitors only for its declared actions. It never exposes a model-derived schema, and `update` and `delete` can never be public. |

## 3. Design principles

1. Everything optional, explicit wins.
2. Fail fast at startup.
3. No build step for developers.
4. Async core, flexible user code. Framework internals are async. User hooks methods may be `def` or `async def`; sync ones run in a threadpool.
5. One query compiler. Filter, sort, search, group and summaries compile once into SQLAlchemy statements. The API list, grid, summaries and (later) pivot and chart all use it.
6. Secure by default. Allowlists everywhere: exposed views and APIs (§7), and the filterable, sortable, searchable and groupable fields. Nothing is exposed because it merely exists on the model.

## 4. Technical baseline

| Area | Choice |
|---|---|
| Python | ≥ 3.12 (PEP 695 generics for `ModelView[Question]`) |
| Web | FastAPI (public API only; lower bound a recent minor, upper bound `<1.0`) |
| Validation | Pydantic v2 only |
| ORM | `sqlalchemy[asyncio]` ≥ 2.0 (the `asyncio` extra is required: recent releases no longer install `greenlet` implicitly). `expire_on_commit=False`. |
| Drivers | `asyncpg` (PostgreSQL), `aiosqlite` (SQLite, dev and test) |
| Migrations | Alembic, driven programmatically by the obox CLI |
| Templates | Jinja2 with `enable_async=True` |
| CLI | Typer |
| Server | uvicorn |
| Settings | pydantic-settings, read lazily through `obox.conf.settings` |
| Passwords | Argon2 through a maintained library |
| Frontend | htmx for navigation, forms and fragments |
| Tooling | uv, ruff, pyright, pytest (+ anyio or pytest-asyncio), httpx, Playwright (CI only), just |

## 5. Layouts

### 5.1 Framework repository

```
<repo>/
  obox/
    __init__.py
    conf/
    core/
    db/
    schema/
    resource/
    query/
    views/
    apps/
    auth/
    web/
    migrations/
    cli/
    testing/
  examples/
  tests/  tools/  docs/
  pyproject.toml  justfile  README.md  .editorconfig  .gitignore  .gitattributes
```

### 5.2 Developer project (created by `obox startproject`)

```
<project>/
  main.py            # FastAPI app with obox.router included
  settings.py        # Settings class (pydantic-settings); lists installed apps; read through obox.conf
  pyproject.toml  .editorconfig  .gitignore  .gitattributes  README.md  justfile  .env.example
  <app>/             # created by `obox startapp`
```

The generated `justfile` provides `dev`, `test`, `lint`, `typecheck`.

### 5.3 App package (created by `obox startapp polls`)

```
polls/
  __init__.py
  apps.py            # AppConfig subclass
  models.py          # Base models and Schema classes
  views.py           # ModelView, GridView, FormView, custom API methods
  migrations/versions/   # this app's Alembic revisions
  templates/polls/       # optional template overrides
  static/polls/          # optional assets
  tests/                 # optional
```

## 6. Target developer experience (reference app)

`polls/apps.py`

```python
from obox import AppConfig


class PollsConfig(AppConfig):
    name = "polls"
```

`polls/models.py`

```python
from datetime import datetime
from sqlalchemy.orm import Mapped, mapped_column, relationship
from obox.db import Base, fk


class Question(Base):
    text: Mapped[str]
    pub_date: Mapped[datetime]
    choices: Mapped[list["Choice"]] = relationship(back_populates="question")


class Choice(Base):
    text: Mapped[str]
    votes: Mapped[int] = mapped_column(default=0)
    question_id: Mapped[int] = fk(Question)
    question: Mapped[Question] = relationship(back_populates="choices")
```

`Base` supplies `id`, the table name (`polls_question`) and the shared naming convention. `fk(Question)` is `mapped_column(ForeignKey(Question.id))`, so nobody needs to know the generated table name. Everything else is plain SQLAlchemy.

`polls/views.py`

The smallest grid and collection API share one permission:

```python
from obox import GridView, ModelView
from .models import Question


class QuestionView(ModelView[Question]):
    views = [GridView]
    apis = ["list"]
```

`GET /polls/question`, its HTML grid fragment, and `GET /v0/polls/question`
require `polls.question.list`. Add `"query"` to `apis` to expose
`POST /v0/polls/question:query` under the same permission. Add `"read"` to
either declaration to expose the corresponding GET by ID.

```python
from datetime import datetime
from sqlalchemy import func, select
from obox import (
    ModelView,
    ModelResource,
    GridView,
    FormView,
    Schema,
    Context,
    Html,
    computed,
    slot,
    action,
)
from .models import Question, Choice
from shop.models import Order  # illustrative; a cross-app import requires depends_on = ["shop"]


class QuestionSchema(Schema):  # one schema for read, create, update
    id: int  # PK is read-only on input automatically
    text: str
    pub_date: datetime


class QuestionResource(ModelResource[Question]):
    schema = QuestionSchema
    hidden = []  # columns never exposed, e.g. ["password_hash"]
    filter = ["text", "pub_date"]  # allowlists; default = all readable fields
    sort = ["pub_date"]
    search = ["text"]
    group = ["pub_date"]


class QuestionGrid(GridView[Question]):
    name = "recent"
    fields = ["text", "pub_date", "choice_count", "actions"]
    pin_left = ["text"]
    pin_right = ["actions"]
    sort = ["-pub_date"]
    summaries = {"choice_count": "sum"}

    @slot.sql(name="choice_count", label="Choice", filterable=True, sortable=True)
    def query_choice(self):
        return select(func.count()).where(Choice.question_id == Question.id).scalar_subquery()

    @slot.field(label="Actions")  # Python-only: display, no filter/sort
    def actions(self, obj: Question, ctx: Context) -> Html:
        return Html(...)


class QuestionCreateView(FormView[Question]):
    action = "create"


class QuestionView(ModelView[Question]):
    name = "question"  # default: class name without "View", snake_case
    resource = QuestionResource  # optional; auto-created from the model if omitted
    views = [QuestionGrid, QuestionCreateView]  # HTML: exactly these two pages are exposed

    @action.post(
        permission="sync"
    )  # POST /v0/polls/question/sync-data, permission polls.question.sync
    async def sync_data(self, since: datetime | None = None) -> dict[str, int]:
        return {"synchronized": 0}


class OrderGrid(GridView[Order]):
    total = computed(
        Order.quantity * Order.unit_price, label="Total"
    )  # filter/sort/group/sum all work
```

Notes:

- **Field names are plain strings** (`"text"`, `"-pub_date"`). This is less code and needs no model imports in views. Attribute references (`Question.text`) are accepted wherever a string is, for developers who want editor completion.
- A Python-only `@slot.field` cannot be filterable.

## 7. Route and access contracts

- `views` and `apis` declare distinct routes. REST uses GET for list and read, POST for create and query, PATCH for update, and DELETE for delete. HTML grids use their own fragment route.
- HTML and REST share session cookies and flat role grants. Mutating requests require a session-bound CSRF token. REST clients bootstrap a token with `GET /v0/auth/csrf` and submit it via `X-CSRF-Token`.
- `public_views` and `public_apis` explicitly enable anonymous actions on their respective surfaces. Only list, read, query and create are eligible. Public actions require explicit read and applicable input schemas.
- All named permissions use three identifier segments in the form `app.resource.action`.
- Enable `admin_enabled` to expose the admin at `/_obox/admin`. Its reserved `admin.auth.superuser` permission is granted by superuser status. The admin manages regular users, roles, route permission grants and memberships.
- Include `obox.router` in a FastAPI app. The host configures its docs and OpenAPI URLs. Obox contributes its exposed API routes to that schema and serves its HTML home at `/_obox`.

## 8. Architecture

```
HTTP request
   │
Obox route handling: request-id → session → CSRF → security headers
   │
Router generated per ModelView (one API router, one HTML router)
   │   dependencies: authenticate → Context → require(permission)
   ▼
ModelView ── builds a validated QueryState ── allowlists from ──► ModelResource
   │  write: Schema.validate ───────────────────────────────────►│
   ▼                                                             ▼
ModelResource (scope, hooks, persistence) ──► AsyncSession ──► SQLAlchemy Base ──► database
   │
   ▼
Schema.serialize → JSON      or      Jinja2 template → HTML
```

Execution order:

- **Create / update:** request body or form → **schema validation** → **resource** (relationship resolution and persistence) → flush → serialize with the read schema → commit. Persistence hooks are deferred to a later scope. If no resource is declared, obox uses an auto-created `ModelResource` for the model.
- **Read:** **resource** (scope plus allowlist-checked filter, sort, search, group, eager loading) → database → model instances → **schema serialisation** (read schema) → JSON or template.
- One `AsyncSession` per request. A successful request commits once at the end; any exception rolls back. Custom methods receive the same session through `self.session`.

## 9. ModelResource

```python
class ModelResource[T]:
    model: type[T]
    schema = Schema  # optional; shared by all operations
    # read_schema / create_schema / update_schema: optional per-operation overrides
    hidden: Sequence[str] = []  # columns never exposed in any schema, form, grid or API
    filter: Sequence[str] = ...  # default: all readable scalar columns plus many-to-one labels
    sort: Sequence[str] = ...  # default: same
    search: Sequence[str] = ...  # default: all str columns
    group: Sequence[str] = ...  # default: readable scalar columns
    relations: Sequence[str] = []  # opt in to relationship projection and relationship IDs
```

Automatically generated schemas use lower camel case for JSON request and response
fields. Declared schemas control their own validation and serialization aliases.
Query field names use the read schema's serialization names. Keys inside free-form
JSON values retain their original spelling. PATCH accepts partial updates with
generated schemas and applies the validation rules of any explicit update schema.

## 10. Query model (shared by API, grid and, later, pivot and charts)

Endpoint `POST /v0/app/resource:query`

A single endpoint for filtering, searching, sorting, paginating and grouping items.

### 10.1 Request body

```jsonc
{
  "where":     { },    // filter
  "search":    { },    // multi-field text search
  "orderBy":   [ ],    // sort
  "skip":      0,      // offset
  "take":      20,     // limit (max 100)
  "cursor":    { },    // cursor pagination (optional)
  "select":    { },    // fields to return
  "include":   { },    // relations to return
  "withTotal": true,   // include meta.total in the response

  // group mode only
  "by":     [ ],
  "_count": { },
  "_sum":   { },
  "_avg":   { },
  "_min":   { },
  "_max":   { },
  "having": { }
}
```

**Modes:**
- If `by` is present, the endpoint runs in **group mode** and returns aggregated rows.
- Otherwise it runs in **list mode** and returns items.

All fields are optional. An empty body `{}` returns the first page of items with default sorting.

### 10.2 Filtering (`where`)

Shorthand: `{ "status": "ACTIVE" }` is equivalent to `{ "status": { "equals": "ACTIVE" } }`.

| Field type | Operators |
|---|---|
| All types | `equals`, `not`, `in`, `notIn` |
| Number, Date | `lt`, `lte`, `gt`, `gte` |
| String | `contains`, `startsWith`, `endsWith`, `mode` (`"default"` or `"insensitive"`) |
| Array | `has`, `hasSome`, `hasEvery`, `isEmpty` |
| To-one relation | `is`, `isNot` |
| To-many relation | `some`, `every`, `none` |
| Null checks | `{ "equals": null }`, `{ "not": null }` |

**Logical operators:** `AND`, `OR`, `NOT`. Each accepts an object or an array of objects and can be nested. Multiple keys at the same level of an object are combined with `AND`.

**Example:**

```json
{
  "where": {
    "AND": [
      { "status": { "in": ["ACTIVE", "DRAFT"] } },
      { "price": { "gte": 100000, "lte": 500000 } },
      {
        "OR": [
          { "category": { "is": { "slug": "phone" } } },
          { "tags": { "hasSome": ["hot", "sale"] } }
        ]
      }
    ],
    "NOT": { "deletedAt": { "not": null } },
    "name": { "contains": "iphone", "mode": "insensitive" },
    "createdAt": { "gte": "2026-01-01T00:00:00Z" },
    "variants": { "some": { "stock": { "gt": 0 } } }
  }
}
```

### 10.3 Search (`search`)

`search` is a single search box applied across several fields (combined with `OR`). It is separate from `where` and the two are combined with `AND`.

```json
{
  "search": {
    "query": "iphone 15 pro",
    "fields": ["name", "sku", "description", "category.name"],
    "mode": "insensitive",
    "match": "contains"
  }
}
```

| Property | Type | Description |
|---|---|---|
| `query` | string | Required. Search text. |
| `fields` | string[] | Required. Must be in the server's searchable-field whitelist. Dot notation is allowed for relations. |
| `mode` | `"default"` \| `"insensitive"` | Case sensitivity. Default: `"default"`. |
| `match` | `"contains"` \| `"startsWith"` \| `"fulltext"` | Matching strategy. Default: `"contains"`. `fulltext` uses the database's full-text index. |

### 10.4 Sorting (`orderBy`)

An array of sort rules, applied in order of priority.

```json
{
  "orderBy": [
    { "price": "desc" },
    { "createdAt": { "sort": "asc", "nulls": "last" } },
    { "category": { "name": "asc" } }
  ]
}
```

- Direction: `"asc"` or `"desc"`.
- Extended form: `{ "sort": "asc" | "desc", "nulls": "first" | "last" }`.
- Sorting by a to-one relation's field is supported by nesting.
- If `orderBy` is omitted, use readable and sortable `createdAt` descending when available, then the primary key descending.

### 10.5 Pagination

**Offset-based:**

```json
{ "skip": 40, "take": 20, "withTotal": true }
```

**Cursor-based** (recommended for large datasets):

```json
{
  "cursor": { "id": "itm_123" },
  "skip": 1,
  "take": 20,
  "orderBy": [{ "id": "asc" }]
}
```

| Property | Default | Notes |
|---|---|---|
| `skip` | `0` | Number of records to skip. Use `1` with `cursor` to exclude the cursor record itself. |
| `take` | `20` | Maximum `100`. Values above the maximum are rejected with `400`. |
| `cursor` | none | A unique field of the last item from the previous page. Requires a deterministic `orderBy`. |
| `withTotal` | `false` | Adds `meta.total` (an extra `COUNT` query). Not supported in group mode. |

### 10.6 Grouping

Group mode follows Prisma's `groupBy`.

```json
{
  "where": { "status": "ACTIVE" },
  "by": ["categoryId", "brand"],
  "_count": { "_all": true },
  "_sum": { "price": true, "stock": true },
  "_avg": { "price": true },
  "_max": { "createdAt": true },
  "having": {
    "price": { "_avg": { "gt": 100000 } }
  },
  "orderBy": [{ "_sum": { "price": "desc" } }],
  "skip": 0,
  "take": 10
}
```

| Property | Description |
|---|---|
| `by` | Required. Array of fields to group by. |
| `_count` | `{ "_all": true }` and/or `{ "<field>": true }`. |
| `_sum`, `_avg` | Numeric fields only. |
| `_min`, `_max` | Number, Date and String fields. |
| `having` | Filter on aggregated results, e.g. `{ "price": { "_avg": { "gt": 100 } } }`. |

**Rules:**
- `by: []` with at least one aggregate returns one total over the filtered result.
- To-one fields may be grouped when explicitly allowed. Use a SQL computed field to group by a value derived from a to-many relationship.
- `where` (and `search`) filter rows **before** grouping. `having` filters **after** grouping.
- Fields used in `orderBy` must be either in `by` or an aggregate (e.g. `{ "_sum": { "price": "desc" } }`).
- `having` may only reference fields in `by` or aggregate expressions.
- `skip` and `take` require `orderBy`.
- At least one aggregate (`_count`, `_sum`, `_avg`, `_min`, `_max`) is recommended. With none, the endpoint returns the distinct combinations of `by`.
- `select`, `include`, `cursor` and `withTotal` are not allowed in group mode.

**Extension (not in Prisma): date bucketing**

```json
{
  "by": [{ "field": "createdAt", "interval": "month" }],
  "_count": { "_all": true }
}
```

Supported intervals: `day`, `week`, `month`, `quarter`, `year`. The bucket key is returned as an ISO date string in the same position as the field.

### 10.7 Response

#### List mode

```json
{
  "data": [
    { "id": "itm_1", "name": "iPhone 15", "price": 22000000 }
  ],
  "meta": { "total": 134, "skip": 0, "take": 20 }
}
```

`meta.total` is present only when `withTotal` is `true`.

#### Group mode

```json
{
  "data": [
    {
      "categoryId": "cat_1",
      "brand": "Apple",
      "_count": { "_all": 12 },
      "_sum": { "price": 264000000, "stock": 340 },
      "_avg": { "price": 22000000 },
      "_max": { "createdAt": "2026-11-30T08:00:00Z" }
    }
  ],
  "meta": { "skip": 0, "take": 10 }
}
```

### 10.8 Errors

| Status | Code | When |
|---|---|---|
| 400 | `INVALID_QUERY` | Malformed body, unknown operator, wrong value type, or a rule violation (e.g. `take` too large, `having` on a non-grouped field). |
| 400 | `FIELD_NOT_ALLOWED` | The field is not filterable, sortable, searchable or groupable. |
| 401 | `UNAUTHORIZED` | Missing or invalid credentials. |
| 403 | `FORBIDDEN` | The caller cannot read the requested resource or relation. |
| 422 | `QUERY_TOO_COMPLEX` | Nesting depth or condition count exceeds the limits. |
| 500 | `INTERNAL_ERROR` | Unexpected server error. |

```json
{
  "error": {
    "code": "FIELD_NOT_ALLOWED",
    "message": "Field 'secretNote' is not filterable",
    "path": "where.secretNote"
  }
}
```

`path` points to the offending location in the request body.

### 10.9 Constraints

| Constraint | Value |
|---|---|
| Max `take` | 100 |
| Max nesting depth of `AND`/`OR`/`NOT` | 5 |
| Max total conditions in `where` | 50 |
| Max `fields` in `search` | 10 |
| Max `by` fields | 5 |
| Max request body size | 100 KB |

`fulltext` uses a configured PostgreSQL index. SQLite returns `INVALID_QUERY` for this
strategy. Array operators support JSON arrays on both databases and native arrays on
PostgreSQL.

**Security and behavior notes:**
- **Whitelisting:** each of filter, sort, search and group operates only on explicitly allowed fields. Internal fields are never exposed.
- **Server-side scoping:** tenant, ownership and soft-delete conditions are always added by the server with `AND`. They cannot be removed or overridden by the client.
- **Idempotent:** this is a read-only operation. `POST` is used only to support complex bodies.
- **Performance:** `contains` on large tables may be slow without a trigram or full-text index. Prefer `startsWith` or `fulltext` for large datasets.


## 11. CLI (`obox`, built with Typer)

The CLI configures `obox.conf` from `OBOX_SETTINGS_MODULE` (default `settings`, the `settings.py` in the current directory; `--settings <module>` overrides it), builds the app registry without starting a server, then runs the command.

| Command | Behavior |
|---|---|
| `obox startproject PATH` | Creates the project layout of §5.2. |
| `obox startapp NAME` | Creates the app layout |
| `obox makemigrations [APP] -m MSG [--empty]` | Autogenerates a revision for one app, or for every app with changes. |
| `obox migrate [APP] [REVISION=head] [--sql]` | Upgrades. With no arguments, upgrades all apps in dependency order. `--sql` prints offline SQL. |
| `obox downgrade APP REVISION` | Downgrades one app. |
| `obox showmigrations [APP]` | Shows heads, current revisions and pending revisions. |
| `obox createsuperuser` | Interactive, or via flags and environment for CI. |
| `obox check` | Static and boot validation (below). Non-zero exit on any error. |
| `obox routes [--format text\|json]` | Lists every exposed route with its surface (HTML or API), action, permission and public flag. This output is what `tests/exposed_routes.txt` snapshots for AC-11. |

**`obox check` validates:** views that expose nothing (a warning); two declarations that produce the same route; duplicate app, view or permission names; unknown fields in allowlists, `fields`, `sort` and `group`; `filterable` on Python-only computed fields; import boundary violations; stale role grants (when a database is reachable); models that differ from migrations.

## 12. Extension points that must exist now (for scopes 0.2–0.6)

| Scope | What 0.1 must provide |
|---|---|
| 0.2 widgets and form templates | Widget registry keyed by widget key. `FormView` supports a custom `handle()` for template-style forms (for example, upload then import). `AppConfig` and views can declare extra ES modules and CSS, loaded through the import map. Design tokens. |
| 0.3 record history | The single write choke point `_persist` (§8). `ctx.user` available in every write. Table prefix `obox_` reserved for framework tables. |
| 0.4 resumable upload and attachments | Field-type registry so an attachment kind can register schema, widget, cell and filter behavior. `settings.media_root` reserved. |
| 0.5 background jobs | `AppConfig.on_startup` and `on_shutdown` inside `lifespan`. Hooks are async. The database targets (PostgreSQL and SQLite) are fixed, so a queue built on PostgreSQL features needs a documented SQLite fallback. |
| 0.6 pivot and charts | `QueryState` and the compiler are generic over grouping dimensions and metrics. |
