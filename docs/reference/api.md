# Model REST API

Register a `ModelResource` to generate HTML and REST CRUD. Use `ModelApi` to
customize REST schemas or add actions. To mount a custom API on a native
FastAPI router, pass an explicit prefix to `ProductApi.as_router("/v0/product")`.

## Generated routes

`admin.site.register(Products)` exposes `/v0/admin/product` for resources outside
an installed app. `AppConfig.routes` uses the app namespace. Set `name` on the
registered resource or adapter to choose the suffix shared by REST and HTML.

| Action | Method and path | Success | Permission |
| --- | --- | --- | --- |
| `list` | `GET /v0/admin/product` | 200 | `admin.product.list` |
| `list` (groups) | `GET /v0/admin/product:groups` | 200 | `admin.product.list` |
| `retrieve` | `GET /v0/admin/product/{id}` | 200 | `admin.product.read` |
| `create` | `POST /v0/admin/product` | 201 | `admin.product.create` |
| `put` | `PUT /v0/admin/product/{id}` | 200 | `admin.product.update` |
| `patch` | `PATCH /v0/admin/product/{id}` | 200 | `admin.product.patch` |
| `delete` | `DELETE /v0/admin/product/{id}` | 204 | `admin.product.delete` |

Response objects and request body fields use camelCase by default.
`ModelResource.schema` defines readable fields and shared validation. Declare
fields such as `id` in the schema when they should appear in responses.
PATCH combines submitted values with the current record for validation and
writes only the submitted fields. Create responses include a `Location` header.

## Collection parameters and response

| Parameter | Behavior |
| --- | --- |
| `q` | Up to ten search words in the Resource's search fields |
| `ordering` | List route. Up to five comma-separated field names, prefixed with `-` for descending |
| `filter` | JSON filter group with `conjunction` (`and` or `or`) and `children` |
| `group` | Groups route. One to three comma-separated field names, prefixed with `-` for descending |
| `limit`, `offset` | Pagination. The default limit is 50 and the maximum is 100 |
| `includeTotal` | Request a total count |

Use Python field names in these parameters. The Resource defines the allowed
fields through `search_fields`, `ordering_fields`, `filter_fields`, and
`group_fields`. Its `get_queryset()` applies the scope before the supplied
conditions. Grid uses the same filter, sorting, searching and grouping rules.

For example, URL-encode the following JSON as the `filter` value.

```json
{"conjunction":"and","children":[{"field":"country","op":"in","value":["Canada","USA"]}]}
```

Filter children are terms or nested groups. The limit is three levels, fifty
nodes, and 32,000 characters. Supported operators depend on the type and
include `is`, `is_not`, `contains`, `does_not_contain`, `gt`, `gte`, `lt`, `lte`,
`is_empty`, `is_not_empty`, and `in`. Supply a nonempty JSON array of up to
100 scalar values for `in`. Use `is_empty` or `is_not_empty` with `null` for
empty-value checks.

List responses contain `items`, `limit`, `offset`, `hasMore`, and `total`.
The groups route uses the same filters and returns `by` and an `items` array
with a `key` and `count` for each group. It includes `total` when requested.

## Customization and permissions

`ModelApi` supports `resource`, `name`, `read_schema`, `create_schema` and
`update_schema`. Specify only the schemas that customize REST. The read schema
selects from the resource's readable fields. Create and update schemas add
validation within the resource's writable fields. `update_schema` covers PUT
and PATCH. The resource applies its own validation and write policy.

Generated CRUD uses the permissions in the table. The `list` permission also
applies to `:groups`. Use native FastAPI routes for a read-only API or a different
CRUD permission policy.

Declare extra methods with `@action("POST", "/sync", permission=...)` on the
`ModelApi` subclass. The decorator takes an HTTP method, a relative path, and
FastAPI route options such as `status_code`. Use a permission string or a tuple
that requires every permission. A required `ctx: Context` parameter
receives the request context. A GET action supports HEAD and accepts
`permission=PUBLIC`. Custom actions are registered before generated CRUD
routes. Store per-request state on the context or in method locals. See the
[custom action example](../examples/apis/custom-action.md).

Use `api_context(permission=..., csrf=True)` on standalone FastAPI routes
that need the Obox context.

Generated route names follow `obox:api:<prefix>:<action>`.

Cookie-authenticated writes require the CSRF token in `X-CSRFToken`. Scoped
bearer tokens follow their granted permissions. Errors use
`application/problem+json`. Invalid input returns 422, unavailable records
return 404, denied access returns 403, and write conflicts return 409.
