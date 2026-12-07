# Scope 0.3 — Record history

Record history keeps an append-only log of Obox CRUD for selected columns.
Each entry identifies the actor, time, source and changed values. The record
and its history commit together. History is retained indefinitely in 0.3.

## Configuration

Install `obox.contrib.auth` and `obox.contrib.history` in `Settings.apps`.
Opt in on a resource with a list of mapped columns. Add `"history"` to
`views` for the HTML panel, to `apis` for the REST route, or to both.

```python
class QuestionResource(ModelResource[Question]):
    schema = QuestionSchema
    update_schema = QuestionUpdateSchema
    history = ["text", "pub_date"]


class QuestionView(ModelView[Question]):
    resource = QuestionResource
    views = [QuestionGrid, "read", "create", "update", "delete", "history"]
    apis = ["list", "query", "read", "create", "update", "delete", "history"]
```

Choose columns whose raw values are suitable for retention. History snapshots
use raw values even when a read-schema serializer masks or transforms them.
The list may use mapped attributes or Python column names. `obox check` rejects
duplicate, unknown, hidden and non-readable fields, relationship names and
history routes declared without history columns or declared public.

Run `uv run obox migrate` before serving an app with history enabled. The
history migration creates `obox_history` on SQLite and PostgreSQL and adopts
the table from early 0.3 installations, including its entries. Records gain
new entries as Obox changes them.

## What gets recorded

- HTML and REST create, update and delete, including public create, use the same
  persistence path. An inline row's history follows its own resource configuration.
  Changing a child only adds a parent entry when a tracked parent column also changes.
- Create records `new` values after flush, including database defaults. Delete
  records `old` values. Update records both sides for changed columns. A field
  set to null appears as JSON `null`. JSON values over 16 KiB are represented
  by `{"truncated": true, "bytes": …}`, with the original JSON byte count.
- The entry stores a UTC timestamp and a snapshot of the user ID and username.
  Anonymous public writes have null actor ID and label. The source is `ui`,
  `api` or `public`. Entries from one request share its `X-Request-ID`.
- The capture boundary is Obox CRUD persistence. Direct session writes in
  custom handlers, raw SQL, and implicit cascades are outside that path.

## Reading history

| Surface | Route | Permission |
| --- | --- | --- |
| HTML | `GET /<app>/<resource>/{id}/history` | `<app>.<resource>.history` |
| REST | `GET /v0/<app>/<resource>/{id}/history` | `<app>.<resource>.history` |

The **History** button on the detail page opens a panel beside the record, or
above it on narrow screens. Both routes read up to 50 entries newest first.
**Load more** appends the next page to the panel. For the API, pass
`meta.nextBefore` as the next request's `before` query parameter. A null cursor
marks the last page.

```json
{
  "data": [
    {
      "id": 4812,
      "recordId": "17",
      "action": "update",
      "at": "2026-12-07T03:12:44Z",
      "actor": {"type": "user", "id": "3", "label": "linh"},
      "source": "ui",
      "requestId": "1cbd17ba4168484da25b4ea164ca647b",
      "changes": {"text": {"old": "Favorite color?", "new": "Favourite colour?"}}
    }
  ],
  "meta": {"nextBefore": null}
}
```

The response uses the current history configuration and read-schema field
aliases. Removed columns disappear from responses, while the stored entries
are retained. A live record must be in the caller's resource scope. For a
deleted record, the history permission suffices with the default scope.
When the resource defines its own scope, deleted history requires superuser
status. A missing ID without a recorded deletion or an out-of-scope record
returns `404`. Recorded creates and deletes mark the boundaries between
records that share an ID.
