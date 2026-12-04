# Model REST API

Register a `ModelApi` in `AppConfig.apis` to expose selected operations on a shared
`ModelResource`. Use `CrudApi` for custom actions.

## Generated routes

A `ModelApi` named `product` on the `admin` app mounts at
`/v0/admin/product` with the default API prefix. Select operation names in
`ModelApi.operations`.

| Action | Method and path | Success | Permission |
| --- | --- | --- | --- |
| `list` | `GET /v0/admin/product` | 200 | `admin.product.list` |
| `groups` | `GET /v0/admin/product:groups` | 200 | `admin.product.list` |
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

Set `name` on `CrudApi` and `ModelApi` subclasses. Set `resource` and `operations`
on `ModelApi`. Select `["list", "retrieve"]` for read-only access. CRUD uses the
permissions in the table and the resource's schema and write policy.

Declare extra methods with `@action.post("/sync", permission="sync")`. The
permission resolves to `<app>.<name>.sync`. The decorator also accepts
FastAPI route options such as `status_code`. Custom actions register before
generated CRUD routes. Store request state in method locals or use
`Depends(api_context())` to receive the request context. See the
[custom action example](../examples/apis/custom-action.md).

Use `api_context(permission=..., csrf=True)` on standalone FastAPI routes
that need the Obox context.

Generated route names follow `obox:api:<prefix>:<action>`.

Cookie-authenticated writes require the CSRF token in `X-CSRFToken`. Scoped
bearer tokens follow their granted permissions. Errors use
`application/problem+json`. Invalid input returns 422, unavailable records
return 404, denied access returns 403, and write conflicts return 409.
