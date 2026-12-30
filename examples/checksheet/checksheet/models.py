from datetime import date, datetime

from obox.auth import User
from obox.db import Mapped, Model, Stamped, col, fk, owned, ref
from obox.uploads import attachments
from sqlalchemy import DateTime, UniqueConstraint


class Item(Model):
    category: Mapped[str]
    code: Mapped[str] = col(unique=True)
    name: Mapped[str]


class Template(Model):
    name: Mapped[str] = col(label="Tên biểu mẫu")
    items: Mapped[list["TemplateItem"]] = owned(order_by="TemplateItem.order")


class TemplateItem(Model):
    template_id: Mapped[int] = fk(Template)
    name: Mapped[str] = col(label="Tên hạng mục")
    order: Mapped[int] = col(label="Thứ tự")
    __table_args__ = (UniqueConstraint("template_id", "order"),)


class Schedule(Stamped, Model):
    template_id: Mapped[int] = fk(Template)
    item_id: Mapped[int] = fk(Item)
    interval_pattern: Mapped[str]


class Execution(Stamped, Model):
    template_id: Mapped[int] = fk(Template)
    item_id: Mapped[int] = fk(Item)
    schedule_id: Mapped[int | None] = fk(Schedule, ondelete="SET NULL")
    planned_date: Mapped[date] = col(label="Ngày kế hoạch")
    check_date: Mapped[date | None] = col(label="Ngày kiểm tra")
    approved_by_id: Mapped[int | None] = fk(User, readonly=True)
    approved_at: Mapped[datetime | None] = col(DateTime(timezone=True), readonly=True)
    template: Mapped[Template] = ref()
    item: Mapped[Item] = ref()
    approved_by: Mapped[User | None] = ref(foreign_keys=[approved_by_id])
    items: Mapped[list["ExecutionItem"]] = owned(order_by="ExecutionItem.id")
    __table_args__ = (UniqueConstraint("schedule_id", "planned_date"),)

    @classmethod
    def scope(cls, ctx):
        if not ctx.has_perm("checksheet.execution.all"):
            return {"created_by_id": ctx.user.id}
        return None


class ExecutionItem(Model):
    execution_id: Mapped[int] = fk(Execution, ondelete="CASCADE")
    template_item_id: Mapped[int] = fk(TemplateItem)
    template_item: Mapped[TemplateItem] = ref()
    status: Mapped[str | None] = col(choices=["OK", "NG"])
    attachments = attachments()


class Survey(Model):
    feedback: Mapped[str]
