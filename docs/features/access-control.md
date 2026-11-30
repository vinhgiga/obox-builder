# Access control

The account management routes let administrators assign permissions to roles.
An active superuser has all permissions. An API token is limited to its scopes.

Each generated HTML or REST operation uses a model permission such as
`products.view_product`, `products.add_product`, `products.change_product` or
`products.delete_product`. A custom `ModelResource` can further restrict the records
returned or the fields a user can write.

Declare a named permission on native FastAPI routes.

```python
from fastapi import Depends
from obox import permission_required


@app.get("/reports", dependencies=[Depends(permission_required("reports.view_index"))])
async def reports():
    return {"reports": []}
```

Use `html=True` for browser views. Obox checks route permissions at startup.
Login, logout, the login CSRF endpoint and framework static assets have their
own access rules. Serve an OpenAPI document with a permission if needed.

## CSRF protection

HTML forms submit the masked token in `csrfmiddlewaretoken` with the
`csrftoken` cookie. Cookie-authenticated API writes send the same token in
`X-CSRFToken`. Fetch it from `GET /v0/auth/csrf` or read it from a rendered
form. Sign-in rotates the cookie. Unsafe HTTPS requests need a trusted
`Origin` or HTTPS `Referer`. See the [REST API contract](../api-spec.md#csrf-protection).

The scaffold enables secure cookies when `OBOX_DEBUG=false`. Set
`AUTH = {"api_tokens": True}` to enable scoped Bearer tokens for API clients.
The built-in Auth backend verifies credentials on each login attempt.
