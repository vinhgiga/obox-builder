## Registered resource routes

Calling `obox.register(ProductResource)` with a `ModelResource` subclass
exposes the default HTML and REST routes. Passing a `ModelView` subclass binds
its custom HTML views to the resource. An explicit `slug` replaces `product`
in both URL prefixes.

An installed app calls `self.register(ProductResource)` in
`AppConfig.ready()`.
Its app label is the service in both URL prefixes and in generated permissions.
For a `shop` app, the collections are `/shop/product` and `/v0/shop/product`,
with permissions such as `shop.product.list`. Both adapters default to the model
class name in `snake_case`.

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
| GET | `/v0/admin/product:groups` | Group records by configured fields |
| POST | `/v0/admin/product` | Create a record |
| GET | `/v0/admin/product/{id}` | Read a record |
| PUT | `/v0/admin/product/{id}` | Replace writable record fields |
| PATCH | `/v0/admin/product/{id}` | Partially update writable record fields |
| DELETE | `/v0/admin/product/{id}` | Delete a record |

### Permissions

Registered resources use `service.resource.action`. Direct host registration
uses the `admin` service:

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
