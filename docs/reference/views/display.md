# Display views

Import `GridView`, `DetailView`, `ViewConfig`, and `display` from `obox.views.generic`.
Set `resource` to a `ModelResource` class for standalone routes, or configure
the view through a `ModelViewSet`.

## `GridView`

`GridView` renders a sheet with numbered rows. Set `fields` to select and order
the displayed columns, `page_size` to cap each page, and `template_name` for a
custom layout. `ViewConfig` supplies default `filter`, `sort` and `group` values.
URL parameters override these values. Use `filter=` to clear the default filter.

Grid uses the shared [collection query](../api.md#collection-parameters-and-response)
for `q`, `ordering`, `filter` and `group`, and uses `page` for the page number.
Set query permissions on the Resource. Group counts describe the full scoped
and filtered collection. Invalid queries return 422 and an unavailable page
returns 404.

Templates receive `rows`, `columns`, `query`, `page`, `total`, `object_list`,
`add_url`, and the previous and next page URLs. The default template suffix is
`_grid.html`.

### Custom columns

Decorate an instance method with `@display()` and include its name in `fields`.
The renderer receives the record. Use `name` to assign a different column name
or customize an existing readable resource field. `label` sets the grid header.
With the default `fields`, renderers are used for the readable resource fields.

```python
from decimal import Decimal

from markupsafe import Markup

from obox.views.generic import GridView, display


class ItemGrid(GridView[Item]):
    fields = ["full_name", "rating", "amount", "status", "actions"]

    @display(label="Full name")
    def full_name(self, obj: Item) -> str:
        return " ".join(part for part in (obj.first_name, obj.last_name) if part)

    @display(name="rating", label="Rating", empty_value="—")
    def stars(self, obj: Item) -> str | None:
        if obj.rating is None:
            return None
        return "★" * obj.rating + "☆" * (5 - obj.rating)

    @display(label="Amount")
    def amount(self, obj: Item) -> Decimal:
        return obj.quantity * obj.unit_price

    @display(label="Status")
    def status(self, obj: Item) -> Markup:
        ok = obj.error is not None
        return Markup('<span class="badge bg-{}-lt">{}</span>').format(
            "green" if ok else "red", "OK" if ok else "NG"
        )

    @display(label="Actions", empty_value="—")
    async def actions(self, obj: Item) -> Markup:
        resource = self.bound_resource()
        links = [
            ("Add", await self.write_url("create", resource)),
            ("Edit", await self.write_url("update", resource, obj)),
            ("Delete", await self.write_url("delete", resource, obj)),
        ]
        return Markup(" ").join(
            Markup('<a class="btn btn-sm" href="{}">{}</a>').format(url, label)
            for label, url in links
            if url
        )
```

Renderers can use `def` or `async def` and work in grid, list, and gallery
layouts, including grid pages loaded during scrolling. `empty_value` replaces
`None` and empty strings. Ordinary strings are escaped. Use `Markup` with a
literal format string to render HTML and escape interpolated data. The built-in
record link uses the first column without a `@display` renderer. Keep grid cell
content within the compact row height and use list or gallery for taller content.

Search, sort, filter, group, and summaries use the resource's data. CSV exports
the original values of selected resource fields. `write_url()` returns a URL
when the action has a registered route and the user has permission. The delete
URL opens the confirmation page.

## `DetailView`

Use `fields` to choose and order readable values. The default is every readable
field. The context contains `object`, serialized `values`, `change_url`, and
`delete_url`. The built-in edit and delete links require their registered route,
the corresponding model permission, and the resource's `can()` approval.

Direct detail, update, and delete routes accept one `{pk}` path parameter. Its
value uses `ModelResource.lookup_field`, which defaults to the primary key.
Records absent from the resource scope return `404`. A denied action on an
available record returns `403`. Direct routes can supply their model permission
dependency via `as_route()` or FastAPI.

The Resource supplies the record query and `await get_object()` returns the
typed record. The default detail template suffix is `_detail.html`.
