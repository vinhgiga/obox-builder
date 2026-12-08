# Scope 0.7: comments

A signed-in user can post and reply in a discussion beside a record, mention colleagues, attach files, react, resolve a discussion and follow the record. Obox stores discussions separately from record data and 0.3 history. The comment, attachment claims, follows, notifications and writes from `on_comment` commit in one transaction.

## Application API

Install `obox.contrib.comments` alongside `obox.contrib.auth` in `Settings.apps`, and `obox.contrib.files` to allow attachments. Apply the schema with `uv run obox migrate`. Opt in on a resource, then add `"comments"` to `views` for the HTML panel, to `apis` for the REST routes, or to both.

```python
from obox import Context, ModelResource, ModelView
from obox.contrib.comments import Comment

from .models import Order
from .tasks import notify_channel


class OrderResource(ModelResource[Order]):
    comments = True

    async def on_comment(self, ctx: Context, comment: Comment) -> None:
        await notify_channel.delay(ctx.session, comment.id)


class OrderView(ModelView[Order]):
    resource = OrderResource
    views = ["list", "read", "update", "comments"]
    apis = ["list", "read", "comments"]
```

- `on_comment` may be `def` or `async def`. It runs for every new comment and reply after Obox flushes the comment, follows and notifications. To deliver through Slack or email, install `obox.contrib.jobs` and enqueue a task with `.delay(ctx.session, ...)`. The job becomes visible when the comment commits. An exception rolls back the transaction.
- `Settings.comment_reactions` lists the allowed emoji, 12 by default. Other limits are fixed in 0.7.
- `obox check` rejects public Comments routes, routes without `comments = True`, and resources that enable comments without installing the app. When Files is installed, Comments reserves the attachment alias `comments` on resources that expose the feature.

## Thread panel

The **Comments** button opens a panel beside the record, or below it on narrow screens. Comments and History share the panel area. Open it directly with `/<app>/<resource>/{id}?comments`. Readers with the `comments` grant can open `/<app>/<resource>/{id}/comments` as a standalone page when the resource exposes Comments in `views`.

- The panel loads the 50 newest top-level comments with the oldest at the bottom. **Load earlier** adds 50 more. Replies go one level deep. A body over 12 lines collapses behind **Show more**. Times use the History format, with the full time on hover.
- Comments support up to 10,000 plain-text characters, line breaks, HTTP and HTTPS links, and Unicode emoji. Ctrl/Cmd+Enter posts.
- Typing `@` lists up to 10 active users who hold the resource's `comments` permission and can access the record within their own scope. The body stores `@[<user id>]` and the panel displays the current username. Obox checks newly added mentions when saving and accepts up to 20 distinct mentions per comment.
- Authors edit their comments, which show an *edited* mark. An edit notifies only newly added mentions. The author or a superuser deletes a comment, including one by a deactivated user. A comment with replies stays as a placeholder without text or files. One without replies is removed with its reactions.
- Upload up to 5 files of 10 MiB each with the resumable Files API at `/_obox/files/<app>/<resource>/comments`. Supply `recordId` when starting the upload. Posting claims ready uploads from the author for that record. A comment may contain only files. Supported images and videos show previews. Other files show their name and type. Deleting the comment retires its files for `obox collect-files`. Uploading and viewing comment attachments require `files.attachment.access`.
- A reaction toggles one of the allowed emoji. The panel shows each count and, on hover, up to 10 names.
- A commenter can resolve or reopen a top-level comment together with its replies. Reopen a resolved discussion before posting a reply. The filter offers **Open** (default), **Resolved** and **All**. Search matches text and author in both top-level comments and replies.
- Set the follow level to `all`, `mentions` or `none` in the panel. The header shows follower avatars and their count. Posting or being mentioned follows at `mentions` unless the user already chose a level.

## Notifications

A new comment notifies mentioned users, the parent comment’s author for a reply, and followers at `all`. Obox sends one item per eligible recipient, excluding the author and followers at `none`. The shell bell shows the unread count and the 50 newest items, with **Load more** and **Mark all read**. Opening an item marks it read and opens the record panel or standalone Comments page. An item for an API-only resource can be marked read in the bell.

Notifications store IDs and timestamps. Obox renders the current text when the viewer holds `comments` and the record is in their scope. An unavailable record gives the actor’s name and an unavailable message. Use `on_comment` with a background job for external delivery.

`uv run obox collect-notifications` removes items read more than 180 days ago. Override the threshold with `--older-than-days`.

## Requests and permissions

| Request relative to `/v0/<app>/<resource>` | Input and result |
| --- | --- |
| `GET /{id}/comments` | Query `before` (from `meta.nextBefore`), `status` (`open`, `resolved`, `all`) and `q`. Returns top-level comments newest first, each with `replies` oldest first, plus `meta.followers` and `meta.following`. |
| `GET /{id}/comments/mentions` | Query `q` for matching usernames. Returns up to 10 eligible users as objects with `id` and `username`. |
| `POST /{id}/comments` | Send `text`, optional `parentId` and `attachments` (ready upload IDs). A `201` response returns the comment. |
| `PATCH /{id}/comments/{commentId}` | Send `text`. Author only. |
| `DELETE /{id}/comments/{commentId}` | Author or superuser. Returns `204`. |
| `PUT`, `DELETE /{id}/comments/{commentId}/reactions/{emoji}` | Add or remove the caller's reaction. Both are idempotent. |
| `PUT`, `DELETE /{id}/comments/{commentId}/resolved` | Resolve or reopen a top-level comment. A reply to a resolved discussion returns `409`. |
| `PUT /{id}/following` | Send `{"level": "all"}`, `"mentions"` or `"none"`. |

`GET /v0/_obox/comments` returns a flat feed of comments and replies from scoped records on resources with Comments in `apis`. Each item includes its `resource` key. Use `q`, `author` (user ID), `mentions=me`, `status` (default `all`), `since` (ISO timestamp) and `before` (from `meta.nextBefore`). Both list endpoints return `data` and `meta`. A `null` cursor marks the last page. The thread endpoint uses `null` for a follow level the user has yet to choose and returns follower `count` and up to ten `users`.

```json
{
  "id": 41,
  "recordId": "17",
  "parentId": null,
  "author": {"id": "3", "label": "linh"},
  "text": "@[5] vui lòng kiểm tra SP 02",
  "mentioned": {"5": {"id": "5", "username": "vinh"}},
  "attachments": [{"id": "d961fd0b-5979-419f-b726-91207702ba88", "filename": "pipeline.jpg", "size": 48213, "contentType": "image/jpeg"}],
  "reactions": [{"emoji": "👍", "count": 1, "reacted": false}],
  "createdAt": "2026-12-08T03:12:44Z",
  "editedAt": null,
  "resolvedAt": null,
  "deleted": false,
  "replies": []
}
```

Grant `<app>.<resource>.comments` to read a thread, follow it and open the feed. Add `<app>.<resource>.comment` to post, edit and delete your own comments, react and resolve. Both roles are scoped to records the user can access through the resource. The `read` grant governs access to the record’s detail page separately. A missing or out-of-scope record returns `404`. Comments routes require authentication.

Deleting a record through Obox CRUD removes its discussions, reactions, follows and notifications in the same transaction and retires the discussion files. The panel reloads when it opens and after the user’s own actions. Messages ship in English and Vietnamese.

Rich text and an emoji picker, annotations on attachments, field-level comments and comments on tables or views, a merged activity feed with history, grid comment counts and filters, email and push delivery with per-event preferences, mentions of user groups, links to a single comment, live updates, AI summaries and questions, edit history and export are deferred.
