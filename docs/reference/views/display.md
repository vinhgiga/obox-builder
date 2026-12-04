# Grid and detail views

## GridView

Set `field` to choose and order the visible fields. By default, the grid displays
the resource's readable fields. Set `name` for the grid label, `page_size` for
pagination, and `template_name` to use a custom template.

```python
from obox.views.generic import GridView


class ProductGrid(GridView):
    name = "Products"
    field = ["name", "price"]
    page_size = 25
    sort = ["-price"]
    summaries = {"name": "count", "price": "sum"}
```

`filter`, `sort`, and `group` initialize the grid. URL parameters override those
values. Use `filter=` to clear the seed filter. Sort accepts up to five fields and
group up to three. Prefix a field with `-` for descending order. The resource
controls which fields may be used in collection queries.

`summaries` maps each visible field to `count`, `sum`, `avg`, `min`, or `max`. Values
cover the full filtered and scoped collection before pagination. `count` counts
non-NULL values and `sum` and `avg` require numeric fields.

The built-in template is `obox/generic/grid.html`. Custom templates receive
`resource`, `object_list`, `rows`, `columns`, `query`, `page`, and `summary_values`.

## DetailView

`DetailView` displays the resource's readable fields. Mount it inside a
[ModelView](model-view.md) or set `resource` and mount a standalone route with a
`{pk}` parameter. Lookups use `ModelResource.lookup_field`, which defaults to
the primary key.

The default template is `obox/generic/detail.html`. Custom templates receive
`object`, `values`, `list_url`, `change_url`, and `delete_url`. Action links
require the corresponding route and permission.
