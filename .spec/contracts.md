## AppConfig

Declare `name` and `routes` on an installed application config.

```python
from obox.apps import AppConfig

from .api import QuestionApi
from .models import Question
from .resources import PublishedQuestions
from .views import QuestionViews


class PollsConfig(AppConfig):
    name = "polls"
    routes = [Question, PublishedQuestions, QuestionViews, QuestionApi]
```

`name` identifies the application package. The last segment of a dotted name
provides the app namespace. In a nested package, its `apps.py` may declare the
short name. OBox discovers `models.py`, `templates`, `static`,
and `migrations` from the package. Declare standalone migration tables in
`models.py`.

`routes` accepts mapped SQLAlchemy model classes, `ModelResource`, `ModelView`,
and `ModelApi` subclasses. It also accepts `Route` instances for template views,
FastAPI `APIRouter` instances for native API routes, and component classes or instances
for the component API and template placement.

## Registered resource routes

To register a model directly, call `admin.site.register()` before constructing
`Obox(app)`. OBox imports the `admin.py` modules of installed apps during setup.

```python
from obox.contrib import admin

from .models import Question

admin.site.register(Question)
```

Both registration APIs accept the same model targets. Each target adds the
HTML and REST routes. `ModelView` customizes the HTML adapter and `ModelApi`
customizes the REST adapter. `ModelResource` configures both adapters' data
access. Give each declaration a distinct resource name within its app.

For standard CRUD, register the `ModelResource` directly. Its optional Pydantic
`schema` declares the fields exposed for reads and supplies validation for
creates and updates. Include generated fields such as `id` in the schema if
clients need to read them. The mapped model and the resource's `readonly_fields`
and write policy still determine which fields may be written.

`ModelApi` declares `resource`, optional `name`, and optional `read_schema`,
`create_schema`, and `update_schema`. The generated CRUD routes use their default
permissions. A read schema can narrow the resource's output. Request schemas
can narrow and further validate writable fields, with `update_schema` applying
to both PUT and PATCH. PATCH validates against the current record and persists
only submitted fields. Declare extra routes with
`@action("POST", "/sync", permission="polls.question.sync")`. Use native
FastAPI routes when the set of routes or CRUD permissions needs to differ.

The name comes from the declared adapter's `name`, then its resource's `name`,
then the model's logical name. A model defaults to the class name in `snake_case`.
Set `__obox_name__ = "question"` directly on the model class to set its logical
name independently of `__tablename__`. Names start with a lowercase
ASCII letter and may contain lowercase letters, digits, and underscores.

The service comes from the declaring `AppConfig`. `admin.site.register()`
uses the installed app that owns the model, with `admin` as the fallback.

| Target in `polls` | HTML collection | REST collection | Read permission |
| --- | --- | --- | --- |
| `Question` | `/polls/question` | `/v0/polls/question` | `polls.question.read` |
| Named resource, view, or API | `/polls/{name}` | `/v0/polls/{name}` | `polls.{name}.read` |

The following routes use the `polls.question` resource with the default `/v0`
API prefix.

### Saved views

Declare a list of named HTML views that share one resource.

```python
class QuestionPages(ModelView[Question]):
    resource = Questions
    saved_views = [AllQuestions, OpenQuestions, ListView, QuestionForm]
```

`GridView` and `ListView` subclasses each declare their own fields, layout, and
`ViewConfig` defaults. Use a `CreateView` subclass for a form that creates a
record through the shared resource, or a configured `FormView` for a custom
form. Set `name` for the URL segment and `title` for the menu label. The default
name is the class name in `snake_case`. Names are unique within a `ModelView`.

The first collection view handles `/polls/question`. OBox provides a default
grid when the list has no collection view. Additional views use
`/polls/question/-/views/{name}` and appear in declaration order. Collection
views use the resource's `list` permission and forms use its `create`
permission. The built-in selector filters links by those permissions.

### HTML views

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/polls/question` | List records |
| GET, POST | `/polls/question/new` | Create a record |
| GET, POST | `/polls/question/{id}/edit` | Edit a record |
| GET, POST | `/polls/question/{id}/delete` | Confirm and delete a record |
| GET | `/polls/question/{id}/history` | Show tracked record activity |
| GET | `/polls/question/{id}` | Redirect to the edit view |

The history route requires the Activity feature and a tracked model. Otherwise
it responds with 404.

### API

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/v0/polls/question` | List records |
| GET | `/v0/polls/question:groups` | Group records by configured fields |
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
