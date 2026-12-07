# Scope 0.2 — FormView, MultiSelect, and TreeSelect

## FormView

`FormView[SchemaT]` supports standalone pages such as sending an email. The developer writes the Jinja template, declares the input schema, and handles validated submissions. Model-backed CRUD forms use `ModelView[T].views`.

| Class attribute | Type and default | Purpose |
|---|---|---|
| `template` | `str`, required | Jinja template path relative to the app's `templates/` directory. |
| `schema` | `type[SchemaT]`, required | Obox `Schema` class for input defaults and validation. |
| `success_url` | `str`, required | Application path to visit after `handle()` completes successfully. |

Register each standalone form as `(name, FormClass)` in `AppConfig.forms`. Obox serves GET and POST at `/<app>/<name>`, guarded by `<app>.<name>.submit`.

| Method | When Obox calls it |
|---|---|
| `get_context(self, ctx: Context) -> Mapping[str, object]` | Optional. Supplies extra template variables on GET and when the form renders again after a validation error. |
| `handle(self, ctx: Context, data: SchemaT) -> None` | Required. Receives the validated schema instance and performs the application action. Obox navigates to `success_url` on successful completion. |

Both methods can be synchronous or asynchronous. The template receives `csrf` and `fields_by_name`, keyed by schema field name. Each field includes its `name`, `label`, and current `value`. On GET, values come from schema defaults and fields without a default start empty. The form posts to the current URL with a hidden `_csrf` input. Obox checks CSRF and validates the input before calling `handle()`. Invalid input renders the same template with HTTP 422, `error`, and the submitted values.

## Selection widgets

Import both macros from `obox/selects.html`. Obox ships and automatically loads the JavaScript and CSS for both widgets. Each macro takes a bound `field` from `fields_by_name`, uses its name, label, and current value, and accepts an optional `placeholder` for the empty state.

| Macro | Options and behavior |
|---|---|
| `multi_select(field, options, placeholder="")` | `options` is a sequence of `(value, label)` string pairs. Users pick multiple items from a searchable flat dropdown. Selected items appear as removable pills. [Mantine MultiSelect reference](https://mantine.dev/core/multi-select/) |
| `tree_select(field, nodes, placeholder="")` | `nodes` is a sequence of mappings with string `value` and `label` keys and optional `children`. Users expand or collapse branches and check or uncheck all descendants using a parent checkbox. Partially selected branches show a mixed state. Selected leaves appear as removable pills. [Mantine TreeSelect reference](https://mantine.dev/core/tree-select/) |

Values must be unique within each widget. Each widget binds to a list-valued schema field and submits one form value per selection under that field's name. TreeSelect submits leaf values. Both widgets show a Clear all button when they have selections. Obox passes an empty list to schema validation when the user clears a widget.

## Example — Send an email

In `notifications/views.py`, define the input schema and form. This example uses the application's async `send_email()` service. MultiSelect picks recipients and TreeSelect picks CC recipients grouped by team.

```python
from typing import Literal

from obox import Context, FormView, Schema
from pydantic import Field

from .mailer import send_email


class EmailInput(Schema):
    to: list[Literal["support@example.com", "sales@example.com"]] = Field(min_length=1)
    cc: list[Literal["engineering@example.com", "qa@example.com"]] = Field(default_factory=list)
    subject: str = Field(min_length=1)
    message: str = Field(min_length=1)


class SendEmailForm(FormView[EmailInput]):
    template = "notifications/send_email.html"
    schema = EmailInput
    success_url = "/_obox/apps/notifications"

    def get_context(self, ctx: Context) -> dict[str, object]:
        return {
            "recipient_options": [
                ("support@example.com", "Support"),
                ("sales@example.com", "Sales"),
            ],
            "cc_nodes": [
                {
                    "value": "product",
                    "label": "Product teams",
                    "children": [
                        {"value": "engineering@example.com", "label": "Engineering"},
                        {"value": "qa@example.com", "label": "QA"},
                    ],
                },
            ],
        }

    async def handle(self, ctx: Context, data: EmailInput) -> None:
        await send_email(to=data.to, cc=data.cc, subject=data.subject, message=data.message)
```

Register the form in `notifications/apps.py`. With the app installed, a user with `notifications.send_email.submit` can open `/notifications/send_email`.

```python
from obox import AppConfig

from .views import SendEmailForm


class NotificationsConfig(AppConfig):
    name = "notifications"
    forms = [("send_email", SendEmailForm)]
```

In `notifications/templates/notifications/send_email.html`, write the form layout.

```jinja
{% from "obox/selects.html" import multi_select, tree_select %}

{% if error %}<p role="alert">{{ error }}</p>{% endif %}
<form method="post">
  <input type="hidden" name="_csrf" value="{{ csrf }}">
  {{ multi_select(fields_by_name.to, recipient_options, placeholder="Pick recipients") }}
  {{ tree_select(fields_by_name.cc, cc_nodes, placeholder="Pick CC recipients") }}
  <label>Subject <input name="subject" value="{{ fields_by_name.subject.value or '' }}" required></label>
  <label>Message <textarea name="message" required>{{ fields_by_name.message.value or '' }}</textarea></label>
  <button type="submit">Send email</button>
</form>
```

## Acceptance criteria

- A valid submission calls `send_email()` with the selected recipients and redirects to the app home after the send succeeds.
- Invalid input re-renders the form with its text and selections and sends no email. Clearing CC passes an empty list. Clearing all required recipients shows an error.
- Importing and rendering the macros is sufficient for both widgets to work on the initial page load and after in-app navigation.
