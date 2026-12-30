from datetime import date, datetime

from obox.auth import User
from obox.db import Mapped, Model, ModelConfig, Stamped, col, fk, owned
from obox.uploads import attachments


class Item(Model):
    model_config = ModelConfig(label="Thiết bị")
    category: Mapped[str] = col(label="Nhóm")
    code: Mapped[str] = col(unique=True, label="Mã")
    name: Mapped[str] = col(label="Thiết bị")


class Template(Model):
    model_config = ModelConfig(label="Biểu mẫu")
    name: Mapped[str] = col(label="Tên biểu mẫu")
    items: Mapped[list["TemplateItem"]] = owned(order_by="TemplateItem.order")


class TemplateItem(Model):
    model_config = ModelConfig(unique=[("template_id", "order")])
    template_id: Mapped[int] = fk(Template)
    name: Mapped[str] = col(label="Tên hạng mục")
    order: Mapped[int] = col(label="Thứ tự")


class Schedule(Stamped, Model):
    model_config = ModelConfig(label="Lịch định kỳ")
    template_id: Mapped[int] = fk(Template, label="Biểu mẫu")
    item_id: Mapped[int] = fk(Item, label="Thiết bị")
    interval_pattern: Mapped[str]


class Execution(Stamped, Model):
    model_config = ModelConfig(label="Phiếu kiểm tra", unique=[("schedule_id", "planned_date")])
    template_id: Mapped[int] = fk(Template, label="Biểu mẫu")
    item_id: Mapped[int] = fk(Item, label="Thiết bị")
    schedule_id: Mapped[int | None] = fk(Schedule, ondelete="SET NULL")
    planned_date: Mapped[date] = col(label="Ngày kế hoạch")
    check_date: Mapped[date | None] = col(label="Ngày kiểm tra")
    approved_by_id: Mapped[int | None] = fk(User, label="Người duyệt", readonly=True)
    approved_at: Mapped[datetime | None] = col(label="Ngày duyệt", readonly=True)
    items: Mapped[list["ExecutionItem"]] = owned(order_by="ExecutionItem.id")

    @classmethod
    def scope(cls, ctx):
        if not ctx.has_perm("checksheet.execution.all"):
            return {"created_by_id": ctx.user.id}
        return None


class ExecutionItem(Model):
    execution_id: Mapped[int] = fk(Execution, ondelete="CASCADE")
    template_item_id: Mapped[int] = fk(TemplateItem)
    status: Mapped[str | None] = col(choices=["OK", "NG"])
    attachments = attachments()


class Survey(Model):
    feedback: Mapped[str]
