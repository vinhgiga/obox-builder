# Analytics

Enable `obox.contrib.analytics.apps.AnalyticsConfig` in `INSTALLED_APPS`. Analytics components use a
mapped source model and apply its source policy, field access and query budgets.
Declare HTML routes in `AppConfig.views` and charts in `AppConfig.components`.
Templates place charts through the `components` mapping.
See [the chart example](../examples/components/analytics-chart.md).

Analytics provides Bar, Line, Pie, Donut and Scatter charts plus Pivot, with
measure and axis declarations exported from `obox.contrib.analytics`. Supported
aggregates and limits are checked against source model metadata. HTML and query
routes share policy-scoped services.

An analytics component used in a template gets app-scoped `/_components/` data
routes. Those endpoints require `<app>.components.access` plus the component's
permission and source policy. Declared components also use the JSON API. The
[route example](../examples/pages/compose-page.md) shows template composition.

Analytics is optional contrib functionality. It does not add chart or pivot
concepts to `ModelResource`, the generated HTML views or `CrudApi`. The
[analytics integration contract](../extension-spec.md) describes the current boundary.

## Pivot

`Pivot` accepts a mapped model through `source=` or an iterable of record mappings, a
pandas DataFrame, or a Polars DataFrame through `data=`. Use `compute()` for a standalone
result. Declare a chart in `AppConfig.components` and reference its name in
`ComponentView.component_names` for HTML.

```python
from obox.contrib.analytics import Avg, Count, Pivot, Sum

pivot = Pivot(
    name="sales",
    data=sales_frame,
    rows=["category", "code"],
    columns=["status", "channel"],
    values=[Count("code"), Sum("amount"), Avg("amount")],
    drill=True,
)

matrix = pivot.compute()
```

The field order sets the grouping hierarchy. Set `values_axis="rows"` to display
measures on rows. Set the zero-based `values_position` to place them before a
dimension. The default position is after the last dimension. Subtotals can be
hidden independently on each axis with `show_row_subtotals` and
`show_column_subtotals`. `Count()` counts all records, `Count("code")` counts
non-null codes, and `CountNumbers("amount")` counts numeric values.

In-memory data is snapshotted at construction. `fields` limits the columns the
component can publish and drill into. To calculate from a different input, call
`compute(data)` on a pivot configured for those columns. Model-backed pivots
using the original scalar axes and `measure` keep the original response format.
