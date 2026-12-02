# Editing views

`FormView`, `CreateView`, `UpdateView`, and `DeleteView` handle HTML input.
Standalone forms validate through [Forms](../forms.md). Registered model
views write through their Resource.

## `FormView`

| Attribute or method | Default | Description |
| --- | --- | --- |
| `form_class` | `Form` | Provide a schema-backed form class for a standalone view. |
| `initial` | `{}` | Initial field values, copied for each request. |
| `success_url` | `None` | Path, absolute URL, or named route used after a valid form. |
| `get_form()` | — | Construct and prepare the form. |
| `get_success_url()` | — | Resolve the configured success target. |
| `form_valid(form)` | — | Handle valid input; the base implementation redirects with status `303`. |
| `form_invalid(form)` | — | Render the form and errors. |

`FormView` renders a form on `GET`. On `POST`, it prepares the form,
awaits `form.is_valid()`, then calls `form_valid()` or `form_invalid()`. The base
`form_valid()` redirects; override it to run application behavior or persist
data. A `success_url` is required unless the view supplies its own success
handling.

```python
class ContactView(FormView):
    form_class = ContactForm
    template_name = "contact.html"
    success_url = "contact-thanks"

    async def form_valid(self, form):
        await send_contact_message(form.cleaned_data)
        return await super().form_valid(form)
```

Invalid forms render with status `422`.

## Model editing

`CreateView` and `UpdateView` use their Resource's `write_schema` and writable
fields. Supply a `form_class` to customize controls and `fieldsets` to arrange
the fields in the default template. Put business logic in the Resource or its
service. The view redisplays errors with status 422 and redirects with 303 on
success. `CreateView.prefill_fields` accepts writable field names whose values
may be supplied in the query string; repeated values are supported for multiple
controls and are validated against the field's schema.

Generated edit forms include Save, Save and add another when creation is
available, and Save and continue editing. These submit actions use the same
validation and write permissions as Save.

`DeleteView` renders a confirmation on GET and deletes on POST. It uses the
same Resource scope and action permission as REST. Standalone model views
require `success_url` or a `get_success_url()` override. Registered views
default to the collection URL.
