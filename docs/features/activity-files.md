# Activity and files

Activity and Files are optional contrib apps. Enable the features your host uses
through `INSTALLED_APPS`, for example:

```python
INSTALLED_APPS = [
    "obox.contrib.auth.apps.AuthConfig",
    "obox.contrib.files.apps.FilesConfig",
    "obox.contrib.activity.apps.ActivityConfig",
    "app.products.apps.ProductsConfig",
]
MEDIA_ROOT = "uploads"
FILES = {"root": MEDIA_ROOT}
# Article is an ORM model declared by app.products.
ACTIVITY = {"models": {Article: ("title", "status")}}
```

Apply the bundled schemas with `uv run obox migrate`. Activity records changes
to configured ORM fields in the caller's transaction and exposes plain-text
comments, cursor pagination and versioned edits.

Files supports resumable upload, attachment ownership/claiming, MIME/size/count
rules and authorized downloads. Attachment collections use `attachments()` with
a mapped list of `File` records. Grant `files.access_files` alongside model
permissions.

Read the [record activity contract](../record-activity-spec.md) and the
[file attachment example](../examples/features/file-attachments.md) for details.
