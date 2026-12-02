# Forms

Subclass `Form[S]` and set `schema` to a Pydantic model. The form binds submitted
values and Pydantic validates them.

```python
from obox.forms import Field as Control, Form
from pydantic import BaseModel, Field


class FeedbackInput(BaseModel):
    email: str
    message: str = Field(min_length=1, max_length=1000)


class FeedbackForm(Form[FeedbackInput]):
    schema = FeedbackInput
    field_options = {"message": Control(kind="textarea", label="Your feedback")}
```

Pass `data` to bind the form and `initial` to provide display values. The
constructor also accepts an explicit `schema`. Use `field_options` to override
the control kind, label, help text, initial value, disabled state, or HTML
attributes. Each form instance gets its own controls.

Await `form.is_valid()` before reading `form.cleaned_data`. Successful validation
sets `cleaned_data` to an instance of the declared schema. Read
`form.errors[name]` and `form.non_field_errors()` for validation messages.

The built-in form template renders controls and errors together. For a custom
template, import the same Jinja macro to render each bound field.

```jinja
{% from "obox/generic/fields.html" import render_field %}
{{ render_field(form["message"]) }}
```

## Controls

| Control | Use |
| --- | --- |
| `Field` | Text input by default. Set `kind` to an HTML input type or `textarea`. |
| `BooleanField` | Checkbox. A missing enabled control submits `False`. |
| `ChoiceField` | Selection from `(value, label)` pairs. Use `multiple=True` with a list in the schema. |
| `TreeChoiceField` | Multiple selections from nested `TreeGroup` and `TreeOption` choices. |
| `JSONField` | JSON textarea. |
| `FileField` | Multipart upload. Set `max_size` to limit bytes and `attrs` for input attributes. |

```python
from obox.forms import Form, TreeChoiceField, TreeGroup, TreeOption
from pydantic import BaseModel


class KitInput(BaseModel):
    kit_ids: list[int]


class KitForm(Form[KitInput]):
    schema = KitInput
    field_options = {
        "kit_ids": TreeChoiceField(
            label="Kits",
            choices=[TreeGroup("Pumps", [TreeOption(1, "Pump A"), TreeOption(2, "Pump B")])],
        ),
    }
```

Groups can contain other groups. For choices loaded from a database, set them
on the form instance using the current user's allowed options. The field
rejects submitted values outside the enabled choices. The default template
renders the tree; templates extending `obox/base.html` load its search and
popover enhancement automatically. Native checkboxes still work without
JavaScript.

Use the Pydantic schema or Resource to validate other allowed choices.
`FormView` closes uploaded files when the request ends. See the
[upload example](../examples/views/index.md#file-forms).

## Model editing

`CreateView` and `UpdateView` choose the schema and editable fields from their
`ModelResource`. Configure `write_schema` on the resource and `form_class` on
the view to customize controls. The views call `resource.create()` or
`resource.update()`, which validate and write in the current unit of work.
