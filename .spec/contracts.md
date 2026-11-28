## Registered model routes

Calling `obox.register(Product)` with a mapped SQLAlchemy model registers a
default `ModelResource` and exposes the following admin routes. An explicit
`slug` replaces `product` in both URL prefixes.

### HTML views

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/admin/product` | List records |
| GET, POST | `/admin/product/new` | Create a record |
| GET, POST | `/admin/product/{id}/edit` | Edit a record |
| GET, POST | `/admin/product/{id}/delete` | Confirm and delete a record |
| GET | `/admin/product/{id}/history` | Show tracked record activity |
| GET | `/admin/product/{id}` | Redirect to the edit view |

The history route requires the Activity feature and a tracked model. Otherwise
it responds with 404.

### API

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/v0/admin/product` | List records |
| POST | `/v0/admin/product` | Create a record |
| GET | `/v0/admin/product/{id}` | Read a record |
| PUT | `/v0/admin/product/{id}` | Replace writable record fields |
| PATCH | `/v0/admin/product/{id}` | Partially update writable record fields |
| DELETE | `/v0/admin/product/{id}` | Delete a record |

### Permissions

Registered resources use `admin.{resource}.{action}` permissions:

| Permission | Allows |
| --- | --- |
| `admin.product.list` | HTML list and API collection GET, including groups |
| `admin.product.read` | API GET for one record; a custom HTML detail view also uses this permission |
| `admin.product.create` | HTML create and API collection POST |
| `admin.product.update` | HTML edit and API PUT |
| `admin.product.patch` | API PATCH |
| `admin.product.delete` | HTML delete and API DELETE |

The default `/admin/product/{id}` redirect requires `admin.product.update`, as
it redirects to the edit view. The history view requires `admin.product.read`
and `activity.access_history`.
