# Editing views

`FormView` renders `form_class` on GET and validates it on POST. Override
`submit(request, form)` to handle a valid submission. Invalid input renders
field errors with status 422. Use the form's Pydantic schema, or set `resource`
to use the resource's input schema.

```python
from fastapi import Request, Response

from obox.forms import Form
from obox.views.generic import FormView


class ContactView(FormView):
    form_class = ContactForm

    async def submit(self, request: Request, form: Form) -> Response:
        await send_contact_message(form.cleaned_data)
        return Response(status_code=204)
```

`CreateView` and `UpdateView` use the shared resource's writable fields and
write rules. Set `form_class` to change controls or add a form schema. A form
schema can declare child rows as a list of Pydantic objects for a writable
one-to-many relationship with delete-orphan cascade. Parent and children are
saved in the same transaction.

`DeleteView` renders a confirmation on GET and deletes on POST. Successful CRUD
writes redirect to the grid with status 303 when the user can access it. The
response is 204 when the grid is unavailable.
