# Obox: Web Framework Requirements

## 0. Overview

obox is a Python web framework for data-centric business applications.

- **Stack:** Python 3.12+, Starlette 1.x, Uvicorn, SQLAlchemy 2.x (`sqlalchemy[asyncio]`), Alembic, Jinja2, htmx 4, Bootstrap, Tabler Icons, Babel, Argon2, Typer, openpyxl.
- **Platform:** PostgreSQL (`asyncpg`), SQLite (`aiosqlite`); Linux and Windows.
- **Principles:** Python-first and component-first, every convention can be overridden, no build step.
- **Rules:** async end to end (blocking work goes to a thread or task)

```text
project_name/
├── main.py, settings.py, pyproject.toml, .env, .editorconfig, justfile
├── migrations/
└── app1/    apps.py, models.py, views.py, locale/; optional: forms.py, services.py, tasks.py
```

`templates/` and `static/` are not scaffolded, but override the defaults when present. Code snippets are sketches and may change.

---

## 1. CLI

| ID | Command | Purpose |
|---|---|---|
| UC1.1 | `uvx obox createproject <name>` | Create a project |
| UC1.2 | `uv run obox createapp <name>` | Create an app |
| UC1.3 | `uv run obox dev` | Run the dev server; reload on changes |
| UC1.4 | `uv run obox check` | Validate settings, databases, routes, permissions, migrations and unsafe production settings |
| UC1.5 | `uv run obox makemigrations` | Generate a migration (see §5) |
| UC1.6 | `uv run obox migrate` | Apply or roll back migrations on the `default` database |
| UC1.7 | `uv run obox inspectdb [--database <alias>]` | Generate `models.py` from an existing database |
| UC1.8 | `uv run obox makemessages` | Extract translatable messages |
| UC1.9 | `uv run obox compilemessages` | Compile messages |
| UC1.10 | `uv run obox createsuperuser` | Create a superuser |
| UC1.11 | `uv run obox changepassword <user>` | Change a user's password |
| UC1.12 | `uv run obox collectstatic` | Collect static files |
| UC1.13 | `uv run obox worker` | Run the background task worker (see §28) |
| UC1.14 | `uv run obox scheduler` | Trigger periodic tasks |
| UC1.15 | `uv run obox run` | Run the production server |
| UC1.16 | `uv run obox shell` | Interactive async shell with app context |
| UC1.17 | `uv run obox routes` | List every route with its path, name, permission and class |

**UC1.18** Apps and plugins can register their own Typer commands.

## 2. Project settings and plugins

- **UC2.1** Configure the secret key and installed apps.
- **UC2.2** Configure databases: a required `default`, optional named databases and database routers (see §6).
- **UC2.3** Configure authentication backends (see §24).
- **UC2.4** Enable plugins.
- **UC2.5** Override settings from environment variables or `.env`. Secrets are never committed.
- **UC2.6** Configure the email backend: console in development, SMTP in production, or any other backend by import path.
- **UC2.7** Configure debug mode, allowed hosts, session, cache, file storage, task queue, languages and time zone.
- **UC2.8** A plugin is an installable Python package that can add apps, components, middleware, auth backends, email backends, CLI commands and menu items without changing the framework.

## 3. App configuration and routing

- **UC3.1** Declare menus and submenus.
- **UC3.2** Register custom views and routers.
- **UC3.3** Hide menu items the user has no permission for, and hide empty groups.
- **UC3.4** Declare app metadata (label, icon), custom permissions and startup logic.
- **UC3.5** Page classes get their `path`, `name` and `perm` generated from the app, the model and the view class.
- **UC3.6** `obox check` rejects duplicate paths and route names, and app names that clash with reserved paths (`auth`, `static`, `api`). Fixed paths (`/item/calendar`) take priority over dynamic ones (`/item/{id}`).

### Generated path, name and permission

| Part | Source |
|---|---|
| `app` | `name` of the `AppConfig` whose package contains the page class |
| `resource` | `ModelConfig(resource=...)` of the page's model if set, otherwise the model name in snake_case (`TemplateItem` gives `template_item`) |
| `page`, `action` | The view class |

- path: `/{app}/{resource}{suffix}`
- name: `{app}.{resource}.{page}`
- perm: `{app}.{resource}.{action}`

`resource` is used exactly as configured in all three; it is never pluralised. For model `Item` in `app1`:

| View class | Path | Name | Perm |
|---|---|---|---|
| `GridView` | `/app1/item` | `app1.item.grid` | `app1.item.view` |
| `DetailView` | `/app1/item/{id}` | `app1.item.detail` | `app1.item.view` |
| `CreateView` | `/app1/item/create` | `app1.item.create` | `app1.item.create` |
| `UpdateView` | `/app1/item/{id}/update` | `app1.item.update` | `app1.item.update` |
| `DeleteView` | `/app1/item/{id}/delete` | `app1.item.delete` | `app1.item.delete` |
| `CalendarView` | `/app1/item/calendar` | `app1.item.calendar` | `app1.item.view` |
| `AnalyticsView` | `/app1/item/analytics` | `app1.item.analytics` | `app1.item.view` |
| `ImportView` | `/app1/item/import` | `app1.item.import` | `app1.item.import` |

- **UC3.7** Any of `path`, `name` and `perm` can be written explicitly and is then used exactly as written.
- **UC3.8** A second page of the same class for one model writes `path`, `name` and `perm` explicitly.
- **UC3.9** A model can set its resource: `ModelConfig(resource="items")` gives `/app1/items`, `app1.items.grid` and `app1.items.view`.
- **UC3.10** A custom page class writes `path`, `name` and `perm` explicitly.
- **UC3.11** Renaming a model changes generated paths, names and permissions. `obox check` reports role permissions that no longer exist; set `resource` to the old value to keep them.

```python
@route()
class ItemGrid(GridView, model=Item): ...
# /app1/item            app1.item.grid       app1.item.view

@route(path="/app1/item/approval", name="app1.item.approval", perm="app1.item.approve")
class ItemApprovalGrid(GridView, model=Item): ...
# /app1/item/approval   app1.item.approval   app1.item.approve

@route(path="/catalogue/products")
class ProductGrid(GridView, model=Product): ...
# /catalogue/products   app1.product.grid    app1.product.view
```

### App configuration example

```python
class App1Config(AppConfig):
    name = "app1"
    menu = [
        Menu(_("Products"), icon="package")["app1.item.grid", "app1.item.calendar"],
        Menu(_("Shop"))["app1.shop.grid"],
    ]
    routes = [Route("/app1/health-detail", health_detail)]
```

## 4. Models

```python
class TemplateItem(Model):
    model_config = ModelConfig(unique=[("template_id", "order")])

    template_id: Mapped[int] = fk(Template, ondelete="CASCADE")
    template: Mapped[Template] = rel(back_populates="items")
    name: Mapped[str] = col(String(200), label=_("Item name"))
    order: Mapped[int] = col(label=_("Order"))
    note: Mapped[str | None] = col(label=_("Note"))  # nullable
```

- **UC4.1** `Model` is a SQLAlchemy declarative base. Everything SQLAlchemy supports stays available.
- **UC4.2** Defaults: table name `<app>_<model>` in snake_case and an integer `id`. Both can be overridden (own `__tablename__`, UUID or composite primary key).
- **UC4.3** `col()`, `fk()` and `rel()` are thin wrappers over `mapped_column()`, `ForeignKey` and `relationship()`. All SQLAlchemy arguments pass through. They add UI metadata such as `label`, `help_text` and `choices`.
- **UC4.4** Column type and nullability come from the annotation.
- **UC4.5** `fk()` accepts a model class, an `"app.Model"` string or `"self"`. `ondelete` defaults to `RESTRICT`.
- **UC4.6** Relationships are declared explicitly and default to `lazy="raise"`. Lazy loading does not work with async, so a missing eager load fails with a clear error.
- **UC4.7** `ModelConfig` covers common options: `unique`, `indexes`, `ordering`, `label`, `history`, `comments`, `managed`, `database`, `resource`.
- **UC4.8** Complex constraints (check, partial or expression index, deferrable) use `__table_args__`, which is merged with `ModelConfig`.
- **UC4.9** Built-in mixins: timestamps, soft delete, version.
- **UC4.10** Enum choices have translatable labels, used by selects, badges and filters.
- **UC4.11** Money uses `Decimal`; datetimes are timezone-aware.
- **UC4.12** Many-to-many (including link models with extra columns), trees and inheritance use standard SQLAlchemy.
- **UC4.13** Computed values use `hybrid_property` or `column_property`.
- **UC4.14** `managed=False` maps an existing table that obox never migrates.
- **UC4.15** Foreign keys are enforced on SQLite too (SQLite disables them by default).
- **UC4.16** Constraint violations, such as duplicates, are shown as form errors.
- **UC4.17** On soft-delete models, unique constraints ignore deleted rows.
- **UC4.18** Provide a reorder helper. With `unique(template_id, order)`, naively swapping two rows fails; the helper updates in two steps on both databases.

## 5. Migrations

obox migrates **only the `default` database**, with one linear history in `migrations/` for apps, plugins and built-in tables. Other databases and `managed=False` models are managed outside obox.

- `makemigrations` creates a revision to review. Destructive changes need confirmation; tables without a model are never dropped automatically. Constraint names follow a fixed convention.
- Migrations never run at startup. `check` reports pending revisions and multiple heads (`makemigrations --merge` joins them).
- SQL can be previewed and revisions rolled back. Data migrations are hand-written and do not import app models.
- On SQLite, use batch mode: disable foreign keys before the migration transaction starts, check them before commit and roll back on violations, or a table rebuild can cascade-delete rows. Test migrations on PostgreSQL.

## 6. Database sessions, routing, transactions and services

- **UC6.1** One `AsyncSession` per request, opened lazily.
- **UC6.2** A write request runs in one transaction: commit on success, roll back on error or failed validation.
- **UC6.3** Developers can use nested transactions or manage a transaction manually.
- **UC6.4** `on_commit()` runs callbacks only after a successful commit.
- **UC6.5** Tasks and CLI commands get their own session.
- **UC6.6** Each model has a default `ModelService`; override only what is needed.
- **UC6.7** An optional version column detects concurrent edits (optimistic locking).
- **UC6.8** A service can define row-level scope (`scope(user)`). All framework pages, actions and downloads apply it.
- **UC6.9** A session is never shared between concurrent coroutines. Objects stay readable after commit.

### Database routing

- **UC6.10** Configure a `default` database and any number of named ones.
- **UC6.11** Bind a model to a database with `ModelConfig(database="legacy")`.
- **UC6.12** Routers choose the database for reads and writes per model. If none answers, the model's `database` is used (`default` unless set).
- **UC6.13** Code can select a database explicitly for a query or block.
- **UC6.14** In a write request, reads use the write database, so code sees its own changes.
- **UC6.15** After a write, the user keeps reading from the write database for a configurable time, so a lagging replica does not show old data after a redirect.
- **UC6.16** Built-in tables (auth, sessions, tasks, history, comments, attachments) always use `default`.
- **UC6.17** Foreign keys, joins, filtering, sorting and grouping cannot cross databases. Related rows can be loaded with separate queries (`selectinload`).
- **UC6.18** Each database commits separately; there is no atomic transaction across them. The history (§26) and task (§28) guarantees hold only for data in `default`.
- **UC6.19** `check` tests every connection. Test fixtures can create tables for models that obox does not migrate.
- **UC6.20** `check` rejects SQLite as the `default` database when debug mode is off.

```python
# settings.py
DATABASES = {"default": PRIMARY_URL, "replica": REPLICA_URL, "legacy": LEGACY_URL}
DATABASE_ROUTERS = ["project_name.routers.ReplicaRouter"]

# routers.py: plain functions, because SQLAlchemy selects the engine synchronously
class ReplicaRouter(Router):
    def db_for_read(self, model):
        if model in (Item, Category):
            return "replica"

    def db_for_write(self, model):
        return None  # use the model's database
```

### Where business logic lives

| Concern | Place |
|---|---|
| Field validation and data cleaning | Form: `clean_<field>()`, `clean()` |
| Business rules, before/after create, update, delete | Service hooks |
| HTTP behaviour (redirect, flash message) | Page: `form_valid()`, `get_success_url()` |
| Side effects (email, webhook) | Service enqueues a task (see §28) |
| Data integrity | Database constraints |

Pages, CRUD views, bulk actions, APIs and tasks all write through the service. Do not put business logic in SQLAlchemy ORM events: it is hard to trace, and bulk statements can bypass it.

```python
class ItemService(ModelService, model=Item):
    def scope(self, user):
        return select(Item).where(Item.owner_id == user.id)

    async def before_create(self, item, data):
        item.code = item.code.upper()

    async def after_create(self, item):
        await notify_new_item.enqueue(item_id=item.id)
```

---

# Core runtime

## 7. Middleware

Default order: request ID and access log, trusted host, security headers, compression, static files, database session, HTTP session, CSRF, authentication, locale and time zone. `settings.py` can add, replace, remove or reorder them, and any ASGI middleware works. htmx requests get error fragments or toasts instead of full 403/404/500 pages.

## 8. Request context

Request, user, database session, locale and time zone are available anywhere (`contextvars`), never leak between requests or tasks, and can be set in tasks, CLI and tests (`async with obox.context(user=admin):`). Templates receive the request, user, menu, CSRF token, messages and `static()`.

## 9. HTTP session and messages

Server-side sessions in the database (signed cookie optional), with idle and absolute timeouts, "remember me" and cleanup. The ID rotates on login; sessions end on logout and are revoked on password change or reset. Cookies are `HttpOnly`, `Secure` in production and `SameSite=Lax`. Flash messages show as toasts.

## 10. Caching

Async `get`, `set`, `delete` and `get_or_set` with TTL, `@cached` with tag invalidation and fragment caching. Backends: in-memory (default, per process), database. User, permissions and menu are cached per request. Keys include permission scope and locale where relevant; shared caches never store authenticated HTML.

## 11. Static files

`static()` returns content-hashed URLs that are cached long-term; development needs no collect step. `collectstatic` writes a manifest and rewrites CSS references. Override order: project, app, plugin, framework. Third-party assets are vendored and pinned; no CDN.

## 12. Internationalisation and localisation

- gettext catalogs per app for Python, templates and JavaScript, with lazy labels and plurals. English and Vietnamese are built in; `dev` compiles changes.
- Language comes from URL, the user profile, then session or cookie, `Accept-Language` and the default, with a switcher.
- Dates and numbers are formatted and parsed by locale. Datetimes are stored in UTC and shown in the user's time zone; emails and tasks use the recipient's. Excel exports keep typed values.
- Search is case-insensitive for Vietnamese on both databases, optionally accent-insensitive. Input is normalised to NFC.

## 13. Forms

- **UC13.1** Declare standalone forms and model-based forms.
- **UC13.2** Each field type has a default widget that can be replaced.
- **UC13.3** Arrange fields with layout components.
- **UC13.4** Set initial and default values (static, computed, or from the query string).
- **UC13.5** Validate and clean data per field and across fields. Clean methods are async, so they can query the database.
- **UC13.6** Show errors next to fields, including database errors. Keep user input.
- **UC13.7** Dynamic behaviour: dependent options, show/hide, server-computed values.
- **UC13.8** Edit child rows inline (one-to-many).
- **UC13.9** CSRF protection is automatic; double submission is prevented.
- **UC13.10** Read-only and hidden fields are enforced on the server; unlisted fields are never written.

```python
class ItemForm(ModelForm, model=Item):
    fields = ["name", "category", "price"]
    widgets = {"category": TreeSelect}
    layout = Stack()[Flex(gap="sm")["name", "category"], "price"]

    async def clean_name(self, value):
        return value.strip()
```

## 14. Components

- **UC14.1** Ship ready-made components so developers do not write markup by hand.
- **UC14.2** Component names and props follow Mantine UI where sensible. Components are rendered on the server with Bootstrap; React is not used.
- **UC14.3** Components can load their data from the database.
- **UC14.4** Compose pages from layout components: `Stack()[Flex(gap="sm")[c1, c2], c3, c4]`.
- **UC14.5** Developers can extend components, create new ones and override their templates.
- **UC14.6** Components can interact with each other.

### Catalogue

| Group | Components |
|---|---|
| Display | Text, Icon, Badge, Card, Alert, Tooltip, Stat, Skeleton |
| Inputs | TextInput, NumberInput, Textarea, Select, MultiSelect, TreeSelect, Autocomplete, SegmentedControl, Radio, Checkbox, Switch, DatePickerInput, DateRangePicker, BarcodeInput |
| Files | Dropzone, FileInput, FileButton |
| Actions and navigation | Button, NavLink, Menu, Tabs, Pagination |
| Layout | Stack, Flex, Splitter, Grid, Group, Divider |
| Complex | Modal, Drawer, Toast, BarChart, DonutChart, Table, PivotTable |

### Interaction scenarios

- A button sets every SegmentedControl in a form to "OK".
- "Smart fill" sends the form to the backend, which upper-cases values and generates a description.
- Selecting a category filters a table; a reset button clears the select and the table filter.
- A refresh button reloads a table and chart; a close button hides them.

- **UC14.7** Client-only actions (set, clear, show, hide) run in the browser. Server actions can update several components in one response (htmx 4 partials).
- **UC14.8** Components escape output by default, work with a keyboard and adapt to mobile screens.
- **UC14.9** Components that need JavaScript use vendored, bundler-free libraries and re-initialise after htmx swaps.

```python
category = Select("category", options=category_options)
table = Table("items", queryset=select(Item)).filter_by(category_id=category)
reset = Button("Reset").on_click(category.clear(), table.refresh())
```

## 15. Common view behaviour

All views are subclasses of `View` registered with `@route()`. `path`, `name` and `perm` are generated for standard model views and written explicitly otherwise (see §3).

| Attribute | Meaning |
|---|---|
| `model`, `queryset` | Data source. `queryset` is a SQLAlchemy `select()` and takes priority over `model` |
| `form_class` | Form used by detail, create, update and delete pages |
| `template_name` | Template path |
| `context_object_name` | Name of the object or list in the template |
| `extra_context` | Static data passed to the template |

Overridable async methods: `get_queryset`, `get_ordering`, `get_context_data`, `get_context_object_name`, `setup`, `dispatch`.

- **UC15.1** Configure page layout.
- **UC15.2** Configure top and bottom toolbars with any component, including custom buttons and panels.
- **UC15.3** Check permissions on the page and on every action and fragment endpoint.
- **UC15.4** Apply the service's row-level scope (UC6.8); `get_queryset()` can only narrow it. Records outside the scope return 404.
- **UC15.5** Pages require a logged-in user unless declared with `@route(public=True)`.

## 16. Filter DSL

Filters follow the syntax of Prisma's `where`.

```python
filtering = {
    "status": {"in": ["active", "draft"]},
    "price": {"gte": 100, "lt": 500},
    "category": {"is": {"name": {"contains": "tool", "mode": "insensitive"}}},
    "tags": {"some": {"name": "new"}},
    "OR": [{"stock": 0}, {"archived_at": {"not": None}}],
}
```

- **UC16.1** Operators: `equals`, `not`, `in`, `notIn`, `lt`, `lte`, `gt`, `gte`, `contains`, `startsWith`, `endsWith`, and `mode: "insensitive"`. A plain value means `equals`.
- **UC16.2** Logic: `AND`, `OR`, `NOT`. Relations: `is`, `isNot`, `some`, `every`, `none`.
- **UC16.3** The same structure (JSON in URLs) is used by grids, calendars, "select all matching" and analytics drill-down.
- **UC16.4** Only whitelisted fields and relation paths can be filtered from the client.
- **UC16.5** Values are converted to the column type, nesting depth is limited and invalid filters return 400.
- **UC16.6** Client filters are combined with the row-level scope using AND, so they can never widen it.

## 17. Grid page

- **UC17.1** Configure filtering, sorting, grouping and pagination (`filtering`, `ordering`, `grouping`, `paginate_by`, `paginator_class`).
- **UC17.2** Configure the top toolbar (quick filters, quick statistics).
- **UC17.3** Configure the bottom toolbar (pagination info, total count).
- **UC17.4** Show column summaries, calculated over all filtered records, not just loaded rows.
- **UC17.5** Show group aggregates: count, sum, min, max.
- **UC17.6** Add SQL columns (sortable and filterable) and Python columns (display only).
- **UC17.7** Bulk actions receive the selection. They run immediately (delete) or open a form first (send email, Excel export options, print).
- **UC17.8** Row actions: link (approval page), run immediately (send email) or open a form first.
- **UC17.9** Row height presets (sm, md, lg, xl) and left-pinned columns.
- **UC17.10** Reorder columns by drag and drop, and resize them.
- **UC17.11** Click a column header to cycle the sort: ascending, descending, none.
- **UC17.12** Load the next page automatically while scrolling.
- **UC17.13** `filterable` whitelists the fields that can be filtered or sorted from the client.
- **UC17.14** Keep filter, sort and group state in the URL, so links can be shared and Back works.
- **UC17.15** Save column order, width and pinning per user and grid, with a reset option.
- **UC17.16** "Select all matching" passes the filter to the action, not only the loaded IDs.
- **UC17.17** Large exports and bulk actions run as background tasks with progress.
- **UC17.18** Provide a search box with search match highlighting in grid cells, and empty, loading and error states.
- **UC17.19** Relationships used in `fields` and `grouping` are eager-loaded automatically; declare others in `load`.
- **UC17.20** Virtualize table rows in the browser so large grids and infinite scroll stay responsive without DOM lag.
- **UC17.21** Provide a visual nested group filter builder supporting AND/OR filter groups in addition to URL `where` queries.

### Infinite scroll with grouping

- Order by group fields first, then `ordering`, then the primary key as a tie-breaker.
- Prefer keyset pagination so that inserted or deleted rows do not cause duplicates or gaps.
- A group header appears once, even if the group spans several pages.
- Group aggregates are computed in SQL over the whole filtered group.
- Collapsed groups load no rows until expanded.
- NULL values have an explicit sort position and group label.

```python
@route()
class ItemGrid(GridView, model=Item):
    fields = ["name", "category", "price", "amount", "stock_badge"]
    filterable = ["name", "category.name", "status"]
    filtering = {"status": "active"}
    ordering = ["category", "-id"]
    grouping = ["category"]
    summary = {"amount": "sum"}
    group_summary = {"id": "count", "amount": ["sum", "max"]}
    paginate_by = 50

    @grid.annotate(label=_("Amount"))
    def amount(self):
        return Item.price * Item.quantity

    @grid.display(label=_("Stock"))
    def stock_badge(self, item):
        return Badge(_("Low") if item.quantity < 5 else _("OK"))

    @grid.action(label=_("Send email"), form=SendEmailForm)  # perm: app1.item.send_email
    async def send_email(self, selection, form):
        await send_items.enqueue(ids=await selection.ids(), **form.cleaned_data)

    @grid.row_action(label=_("Approve"), confirm=_("Approve this item?"))  # perm: app1.item.approve
    async def approve(self, item):
        await ItemService().approve(item)
```

### Excel import

`ImportView` imports `.xlsx` files at `/{app}/{resource}/import` (name and perm `{app}.{resource}.import`, plus `create` or `update`).

- Download a template, upload, preview errors per row, then confirm. Rows go through the form and service in one transaction; with `key`, matching records are updated.
- Values follow the user's locale and time zone. Size is limited and large files run in the background.
- Relationships and foreign keys are not imported; write custom logic for them.

## 18. Detail page

- **UC18.1** Configure the layout.
- **UC18.2** Configure field widgets (read-only by default).
- **UC18.3** Configure the top toolbar: title, toggles for the secondary panel (record history, comments, custom panels) and extra actions (send email, print record).
- **UC18.4** Configure the bottom toolbar: previous and next record, back to grid, custom buttons.
- **UC18.5** Previous, next and back preserve the grid's filter and sort. When opened directly, `get_ordering()` defines the sequence.
- **UC18.6** Provide a print-friendly view.

## 19. Create and update pages

- **UC19.1** Configure layout and field widgets.
- **UC19.2** Configure the top toolbar: title and custom buttons.
- **UC19.3** Configure the bottom toolbar: save, save and add another, save and continue editing, back to grid.
- **UC19.4** Configure initial values, defaults, validation and cleaning (see §13).
- **UC19.5** Run logic before and after saving (service hooks, see §6).
- **UC19.6** Warn before leaving with unsaved changes.
- **UC19.7** On update, report a conflict if someone else changed the record.
- **UC19.8** Validation failures return status 422 and re-render the form with errors.
- **UC19.9** Support creating multiple records at once when a scalar field is overridden with `MultiSelect` in `form_overrides`.

## 20. Delete page

- **UC20.1** Configure layout and toolbars (confirm, cancel).
- **UC20.2** Show related records that will also be deleted or changed.
- **UC20.3** Block deletion when protected relations exist and explain why.
- **UC20.4** Delete only through a CSRF-protected POST.
- **UC20.5** Optional soft delete with restore.
- **UC20.6** Provide before/after delete hooks and a policy for attachments, comments and history.

## 21. Calendar page

Month (default), week and 3-day views with previous, next and today. Only `date_field` is required; `end_field` adds multi-day events, range selection and resizing. Click a day to create, drag to move (permission and validation apply), click an event to preview. Filters, ordering, color and shown fields are configurable. A side panel shows a timeline and undated records that can be dragged onto the calendar. Only the visible range is queried.

## 22. Quick CRUD view

- **UC22.1** One class provides grid, detail, create, update and delete views.
- **UC22.2** Disable any view that is not needed.
- **UC22.3** Paths, names and permissions are generated as in §3. `path` and `resource` can be overridden for all five views together.

Individual views cannot be replaced. When configuration is not enough, write an ordinary view class.

```python
@crud()
class ItemCrud(CrudView, model=Item):
    fields = ["name", "category", "price"]
    exclude_views = ["delete"]
```

## 23. Analytics

Number, bar, donut and pivot widgets, combined on a page with shared filters. Clicking a value opens the matching records. Queries run after page load, respect permissions and row-level scope, and can be cached. Pivot rows, columns and measures are selectable and exportable.

## 24. Authentication and authorization

- **UC24.1** Login, logout, change password and profile.
- **UC24.2** Reset a forgotten password by email with a single-use, expiring link. The response does not reveal whether the account exists.
- **UC24.3** Manage users and roles.
- **UC24.4** Role-based access control with three-level permissions, `app.resource.action`, e.g. `app1.item.view`.
- **UC24.5** Standard actions are `view`, `create`, `update`, `delete` and `import`; a grid action takes its method name (e.g. `approve`). Permissions are collected from routes and actions and offered in role management (see §3).
- **UC24.6** Configure password validators, e.g. minimum length.
- **UC24.7** Replace or add authentication backends.
- **UC24.8** Extend the user model.
- **UC24.9** Deactivate users without deleting them.
- **UC24.10** Log logins, failures and permission changes.

### API tokens

Users create, list and revoke tokens for devices and external systems, sent as `Authorization: Bearer <token>`.

- A token acts as its user (a password-less service account for integrations) with the same row-level scope, optionally fewer permissions, including on FastAPI routes.
- It has a name, expiry and last-used time, is shown once and stored as a SHA-256 hash. Deactivating the user disables it; a password reset revokes it.
- Bearer requests skip CSRF and never fall back to the session cookie; an invalid token returns 401.

## 25. Attachments

A model field type, `attachment(accept=["image/*"], max_size="5MB", max_count=10)`, with drag-and-drop upload, progress, reorder, display limit, thumbnails and preview (images, PDF, audio, video, text). Storage is local by default, S3-compatible optional. The server validates size and content, sanitises names, checks the parent record's permission on download and cleans up orphans.

## 26. Record history

Enabled per model (`ModelConfig(history=True)`): who, when, action, old and new values, written in the same transaction, bulk actions included. Sensitive fields can be excluded; retention and viewers are configurable.

## 27. Comments

Enabled per model (`ModelConfig(comments=True)`) for users who can view the record: edit and delete own, moderation, mentions with notification, and attachments.

## 28. Background jobs

`@task` declares `async` tasks (plain functions run in a thread).

- The queue lives in the `default` database. A task is visible only after commit; delivery is at-least-once, so tasks must be idempotent, and tasks of dead workers are re-queued.
- Retries with backoff, timeouts, delayed and periodic tasks, named queues, priority, concurrency limits and progress.
- Celery states: `PENDING`, `RECEIVED`, `STARTED`, `RETRY`, `SUCCESS`, `FAILURE`, `REVOKED`.
- A UI monitors tasks and workers, and can retry or revoke. Old records are purged.

## 29. Escape hatches and integration

Custom routes, middleware, views, templates, theme, CSS and JavaScript; direct SQLAlchemy and raw SQL; framework components in custom views. A mounted FastAPI app (`obox.ext.fastapi.APIRouter`) provides APIs and reuses the session, authentication, permissions and services; obox combines the lifespans.

## 30. Security

- CSRF protection on every unsafe request, including htmx requests. Requests using an API token are the only exception (see §24).
- Automatic output escaping in templates and components.
- Parameterised queries and whitelisted filter and sort fields.
- Server-side permission and row-level checks for pages, actions, fragments and files.
- Security headers, a Content Security Policy and trusted hosts.
- Validate redirect targets such as `?next=`.
- Neutralise spreadsheet formulas in CSV and Excel exports.
- No tracebacks or internal details in production error responses.

## 31. Non-functional requirements

- No N+1 queries in grids; paginate every list; never block the event loop.
- pytest client, fixtures and login helpers. Tests run on Linux and Windows, against PostgreSQL and SQLite.
- Structured logs, request IDs and a health check. Keyboard and mobile friendly.
- Configured by environment variables; works behind a reverse proxy and as a systemd or Windows service with graceful shutdown. UTF-8 files, `tzdata` on Windows, no compiler needed.
- Tutorial, component gallery, API reference and breaking-change notes.

## 32. Out of scope for the first version

- Database engines other than PostgreSQL and SQLite
- Migrating any database other than `default`
- Multi-tenancy
- Rate limiting of logins and password reset requests
- Translation of database content (multilingual fields)
