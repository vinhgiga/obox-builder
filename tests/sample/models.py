from datetime import datetime

from obox.contrib.attachments import attachments
from obox.data import Mapped, Model, col, fk, owned, rel


class Category(Model):
    name: Mapped[str] = col(unique=True)


class Entry(Model):
    category_id: Mapped[int] = fk(Category, label="Category")
    category: Mapped[Category] = rel()
    at: Mapped[datetime]
    attachments = attachments()
    lines: Mapped[list["Line"]] = owned(back_populates="entry")


class Line(Model):
    entry_id: Mapped[int] = fk(Entry, ondelete="CASCADE")
    entry: Mapped[Entry] = rel(back_populates="lines")
    name: Mapped[str]
    attachments = attachments()
