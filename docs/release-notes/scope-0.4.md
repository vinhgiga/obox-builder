# Scope 0.4 — Resumable upload and attachments

Enable `obox.contrib.auth` and `obox.contrib.files` in `Settings.apps`. Set
`Settings.media_root` to a persistent directory writable by the application and
shared by its workers. Obox stores bytes under `media_root/obox-files` and stores
upload metadata in the database. Add `"obox.contrib.files"` to `depends_on` on
each `AppConfig` whose models import the attachment field.

```python
from uuid import UUID

from sqlalchemy.orm import Mapped

from obox.db import Base
from obox.contrib.files import IMAGES, attachment_column


class Article(Base):
    photos: Mapped[list[UUID]] = attachment_column(types=IMAGES, max_count=8)
```

Generate an application migration with `uv run obox makemigrations <app>` and
apply migrations with `uv run obox migrate`. Existing records start with an
empty list. Assign a new list when changing the ORM attribute in Python. Obox
CRUD manages ownership and cleanup eligibility for attached files.

`attachment_column()` accepts `types` (an extension-to-media-type mapping),
`max_size` in bytes (100 MiB by default), `min_count` (default `0`), and
`max_count`. `IMAGES` and `VIDEOS` supply the built-in preview types. With no
type mapping, uploads use `application/octet-stream`. A mapped preview type
requires a matching file signature.

Grant `files.attachment.access` and the relevant resource permissions. Create
and update permissions allow uploads for their respective operations. Reading a
saved attachment requires record read permission and visibility under the
resource scope. The grid shows the file count. Its empty and nonempty filters
send `{"where": {"photos": {"isEmpty": true}}}` or use `false`.

## Forms and REST

Select files in a generated model form. The widget shows progress, previews
supported images and videos, and lets you rename, remove and reorder files.
Renames take effect immediately. Save the form to apply the list and its order.
If a pending upload is interrupted, select the same file again in the same tab
to resume from the stored offset, including after a page reload. Inline editors
accept JSON lists of upload IDs. The upload widget runs in the model's own form.

REST uses `/_obox/files/{app}/{resource}/{field}`, where `field` is the read
schema alias. Use the signed-in session and `X-CSRF-Token` on write requests.

| Request relative to the base | Input and result |
| --- | --- |
| `POST` | Send `filename`, `size` in bytes and optional string `recordId` for an update. A `201` response returns metadata and `chunkSize` (8 MiB). |
| `GET /{id}/state` | Read metadata including `offset`, `status`, `attached` and `chunkSize`. |
| `PATCH /{id}` | Send bytes as `application/offset+octet-stream` with an `Upload-Offset` header. The response returns the committed offset. On `409`, read state before retrying. |
| `PUT /{id}` | Send the new `filename`. |
| `GET /{id}` | Download a ready file. Add `?preview=1` for inline delivery of a supported image or video. |

After upload reaches `ready`, send the IDs to model create or update in display
order, for example `{"photos": ["d961fd0b-5979-419f-b726-91207702ba88"]}`.
On update, omit the field to preserve the list or send `[]` to clear it. Saving
the record, claiming files and writing record history share a transaction.

## Cleanup

Run `uv run obox collect-files` to remove abandoned uploads and detached files
older than 24 hours. Override the age with `--older-than-hours`. Schedule the
command through the application's scheduler if periodic cleanup is desired.
