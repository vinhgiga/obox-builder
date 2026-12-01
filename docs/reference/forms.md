# Forms

Subclass `Form[S]` and set `schema` to a Pydantic model. Pydantic validates the
submitted values, while the form binds input to controls and renders field errors.

```python
from obox.forms import Field as Control, Form, Textarea
from pydantic import BaseModel, Field


class FeedbackInput(BaseModel):
    email: str
    message: str = Field(min_length=1, max_length=1000)


class FeedbackForm(Form[FeedbackInput]):
    schema = FeedbackInput
    field_options = {"message": Control(widget=Textarea, label="Your feedback")}
```

Pass `data` and `files` to bind a form, `initial` for display values, and `prefix`
to namespace its controls. The constructor also accepts an explicit `schema`.
Controls are copied per form instance. Set `field_options` to override a
schema field's widget, label, help text, initial value, or disabled state.

Await `form.is_valid()` before reading `form.cleaned_data`. Successful validation
sets `cleaned_data` to an instance of the declared schema. Use `form.errors`,
`form.errors_for(name)`, and `form.non_field_errors()` to display errors. Iterate
the form or use `form[name]` to render its bound controls. The raw submitted
values remain available for rendering when validation fails.

## Controls

| Control | Use |
| --- | --- |
| `Field` | Text input or a configured widget |
| `BooleanField` | Checkbox. A missing enabled control submits `False` |
| `ChoiceField` | Selection from a list of label/value pairs |
| `TreeChoiceField` | Multiple selections from a hierarchy of groups and options |
| `JSONField` | JSON input |
| `FileField` | Multipart file input |

`TextInput`, `NumberInput`, `HiddenInput`, `PasswordInput`, `Textarea`,
`CheckboxInput`, `Select`, `SelectMultiple`, and `FileInput` render escaped HTML.
Choose `FileInput(max_size=...)` on a `FileField` to limit the upload size in
bytes. `FormView` closes uploaded files after the response. See the
[upload example](../examples/views/index.md#file-forms).

## Hierarchical choices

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

Use a list in the input schema and give each option a unique value. Groups can
contain other groups. For choices loaded from a database, assign `choices` on
the form instance before rendering and validation, using the current user's
allowed options. The field rejects submitted values outside the enabled choices.

The dropdown initially shows only root-level items. Set `expand_all=True`
to start with every group expanded. Search opens groups with matching options.

Pass the form as `form` to a template extending `base_template` and render
`{{ form["kit_ids"] }}`. The base template loads the popover enhancement on
pages with tree choices. Native checkboxes handle selection and submission
when JavaScript is unavailable.

## Model editing

`CreateView` and `UpdateView` choose the schema and editable fields from their
`ModelResource`. Configure `write_schema` on the Resource and `form_class` on
the view to customize HTML controls. The views pass input to `resource.create`
or `resource.update`, which validate and write in the current unit of work.
Use these Resource methods when writing records from application code.
