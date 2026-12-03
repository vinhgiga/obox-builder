## Architecture

`Obox(app)` attaches the installed applications to a FastAPI app. At startup,
OBox loads the configs from `INSTALLED_APPS`, discovers their models, runs their
`ready()` hooks, and mounts the declared routes.

```mermaid
flowchart LR
    App["AppConfig · polls"] --> Views["ModelView · question<br/>/polls/question"]
    App --> API["ModelApi · question<br/>/v0/polls/question"]
    Views --> HTML["View classes"]
    API --> REST["BaseApi classes"]
    HTML --> Resource["ModelResource"]
    REST --> Resource
    Resource --> Model["SQLAlchemy model"]
```

The app name supplies the first namespace and the group name supplies the
resource namespace. The REST URL also starts with `API_PREFIX`, which defaults
to `/v0`. HTML views handle forms and rendering. REST endpoints handle HTTP
methods and JSON schemas. Both can use the same `ModelResource` for query
scope, readable and writable fields, validation, and write policy. The resource
uses the mapped SQLAlchemy model for persistence.

For a model request, the runtime opens a unit of work and provides a
`Context` with the request principal and an async SQLAlchemy session.
The route checks the operation permission. The resource uses the principal to
scope records and enforce write policy within that transaction.

## AppConfig

Declare `name` and `routes` on an installed application config.

```python
from obox.apps import AppConfig

from .api import QuestionApi
from .views import QuestionViews


class PollsConfig(AppConfig):
    name = "polls"
    routes = [QuestionViews, QuestionApi]
```

`name` identifies the application package. The last segment of a dotted name
provides the app namespace. In a nested package, its `apps.py` may declare the
short name. OBox discovers `models.py`, `templates`, `static`,
and `migrations` from the package. Declare standalone migration tables in
`models.py`.

`routes` accepts mapped SQLAlchemy model classes, `ModelResource`, `ModelView`,
and `ModelApi` subclasses. It also accepts `Route` instances for template views,
FastAPI `APIRouter` instances for native API routes, and component classes or
instances for the component API and template placement. Native API routers
declared here receive `API_PREFIX` and the app namespace.

## Registered resource routes

To register a model directly, call `admin.site.register()` before constructing
`Obox(app)`. OBox imports the `admin.py` modules of installed apps during setup.

```python
from obox.contrib import admin

from .models import Question

admin.site.register(Question)
```

Both registration APIs accept the same model targets. A mapped model or
`ModelResource` registers both HTML and REST routes. A `ModelView` registers
HTML and a `ModelApi` registers REST. The two groups can share the same name.
Each name is unique within its app and route type.

For standard CRUD, register the `ModelResource` directly. Its optional Pydantic
`schema` declares the fields exposed for reads and supplies validation for
creates and updates. Include generated fields such as `id` in the schema if
clients need to read them. The mapped model and the resource's `readonly_fields`
and write policy still determine which fields may be written.

Both groups require `name`. A directly registered resource uses its own
`name` when set and otherwise uses the model's logical name. A model defaults
to the class name in `snake_case`. Set `__obox_name__ = "question"` directly on
the model class to choose its logical name independently of `__tablename__`.
Resource and group names start with a lowercase ASCII letter and may contain
lowercase letters, digits, and underscores.

The service comes from the declaring `AppConfig`. `admin.site.register()`
uses the installed app that owns the model, with `admin` as the fallback.

| Target in `polls` | HTML prefix | REST prefix |
| --- | --- | --- |
| Mapped model or `ModelResource` | `/polls/{name}` | `/v0/polls/{name}` |
| `ModelView` | `/polls/{name}` | |
| `ModelApi` | | `/v0/polls/{name}` |

The following routes use the `polls.question` resource with the default `/v0`
API prefix.

### ModelView

`ModelView` declares the required `name` and a `views` sequence. The sequence
accepts `View` subclasses and an optional `ModelResource.as_view()` declaration.
The resource declaration supplies the shared resource and fills in the default
HTML routes. Explicit views take their corresponding routes.

```python
class QuestionViews(ModelView):
    name = "question"
    views = [
        AllQuestions,
        OpenQuestions,
        QuestionDetail,
        QuestionCreatePage,
        Questions.as_view(),
    ]
```

#### Saved views

`GridView` and `ListView` subclasses each declare their own fields, layout, and
`ViewConfig` defaults. Use a `CreateView` subclass for a form that creates a
record through the shared resource, or a configured `FormView` for a custom
form. Set `name` for the URL segment and `title` for the menu label. The default
name is the class name in `snake_case`. Names are unique within a `ModelView`.

The first collection view handles `/polls/question`. With `Questions.as_view()`,
OBox supplies a default grid when the list has no collection view. Additional
grids and saved forms use `/polls/question/-/views/{name}` and appear in
declaration order. Collection views use the resource's `list` permission and
forms use its `create` permission. The built-in selector filters links by
those permissions.

#### Default HTML routes

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/polls/question` | List records |
| GET, POST | `/polls/question/new` | Create a record |
| GET, POST | `/polls/question/{id}/edit` | Edit a record |
| GET, POST | `/polls/question/{id}/delete` | Confirm and delete a record |
| GET | `/polls/question/{id}/history` | Show tracked record activity |
| GET | `/polls/question/{id}` | Redirect to the edit view or render the declared detail view |

The history route requires the Activity feature and a tracked model. Otherwise
it responds with 404.

### ModelApi

`ModelApi` declares the required `name` and an `apis` sequence. The sequence
accepts `BaseApi` subclasses and an optional `ModelResource.as_api()` declaration.
The resource declaration adds the default REST endpoints. Explicit endpoints
take precedence when their HTTP method and path match a default.

```python
class QuestionApi(ModelApi):
    name = "question"
    apis = [QuestionRead, QuestionCreate, QuestionDelete, Questions.as_api()]
```

Use `BaseApi.operations` to select generated actions such as `retrieve`,
`create`, or `delete`. A class can declare its own `resource` or use the resource
provided by `as_api()`. Set `read_schema`, `create_schema`, or `update_schema`
on the `BaseApi` subclass to customize the generated schemas. A read schema
can narrow the resource's output. Request schemas can narrow and further
validate writable fields. `update_schema` applies to PUT and PATCH. PATCH validates
against the current record and persists only submitted fields.
Declare extra routes on `BaseApi` with
`@action("POST", "/sync", permission="polls.question.sync")`.

#### Default REST routes

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/v0/polls/question` | List records |
| GET | `/v0/polls/question:groups` | Group records when the resource has groupable fields |
| POST | `/v0/polls/question` | Create a record |
| GET | `/v0/polls/question/{id}` | Read a record |
| PUT | `/v0/polls/question/{id}` | Replace writable record fields |
| PATCH | `/v0/polls/question/{id}` | Partially update writable record fields |
| DELETE | `/v0/polls/question/{id}` | Delete a record |

### Permissions

Registered resources use `service.resource.action`.

| Permission | Allows |
| --- | --- |
| `polls.question.list` | HTML list and API collection GET, including groups |
| `polls.question.read` | API GET for one record and custom HTML detail views |
| `polls.question.create` | HTML create and API collection POST |
| `polls.question.update` | HTML edit and API PUT |
| `polls.question.patch` | API PATCH |
| `polls.question.delete` | HTML delete and API DELETE |

The default `/polls/question/{id}` redirect requires `polls.question.update`, as
it redirects to the edit view. The history view requires `polls.question.read`
and `activity.access_history`.
