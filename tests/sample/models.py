from datetime import datetime

from obox.db import Mapped, Model, col, fk, owned
from obox.uploads import attachments


class Category(Model):
    name: Mapped[str] = col(unique=True)


class Entry(Model):
    category_id: Mapped[int] = fk(Category, label="Category")
    at: Mapped[datetime]
    attachments = attachments()
    lines: Mapped[list["Line"]] = owned()


class Line(Model):
    entry_id: Mapped[int] = fk(Entry, ondelete="CASCADE")
    name: Mapped[str]
    attachments = attachments()
