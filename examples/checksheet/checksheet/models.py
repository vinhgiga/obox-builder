from datetime import date, datetime

from obox.contrib.attachments import attachments
from obox.contrib.auth import User
from obox.data import Mapped, Model, ModelConfig, Stamped, col, fk, owned, rel


class Item(Model):
    model_config = ModelConfig(label="Thiết bị")
    category: Mapped[str] = col(label="Nhóm")
    code: Mapped[str] = col(unique=True, label="Mã")
    name: Mapped[str] = col(label="Thiết bị")


class Template(Model):
    model_config = ModelConfig(label="Biểu mẫu")
    name: Mapped[str] = col(label="Tên biểu mẫu")
    items: Mapped[list["TemplateItem"]] = owned(
        back_populates="template", order_by="TemplateItem.order"
    )


class TemplateItem(Model):
    model_config = ModelConfig(unique=[("template_id", "order")])
    template_id: Mapped[int] = fk(Template)
    template: Mapped[Template] = rel(back_populates="items")
    name: Mapped[str] = col(label="Tên hạng mục")
    order: Mapped[int] = col(label="Thứ tự")


class Schedule(Stamped, Model):
    model_config = ModelConfig(label="Lịch định kỳ")
    template_id: Mapped[int] = fk(Template, label="Biểu mẫu")
    item_id: Mapped[int] = fk(Item, label="Thiết bị")
    template: Mapped[Template] = rel()
    item: Mapped[Item] = rel()
    interval_pattern: Mapped[str]


class Execution(Stamped, Model):
    model_config = ModelConfig(label="Phiếu kiểm tra", unique=[("schedule_id", "planned_date")])
    template_id: Mapped[int] = fk(Template, label="Biểu mẫu")
    item_id: Mapped[int] = fk(Item, label="Thiết bị")
    schedule_id: Mapped[int | None] = fk(Schedule, ondelete="SET NULL")
    template: Mapped[Template] = rel()
    item: Mapped[Item] = rel()
    schedule: Mapped[Schedule | None] = rel()
    planned_date: Mapped[date] = col(label="Ngày kế hoạch")
    check_date: Mapped[date | None] = col(label="Ngày kiểm tra")
    approved_by_id: Mapped[int | None] = fk(User, label="Người duyệt", readonly=True)
    approved_by: Mapped[User | None] = rel()
    approved_at: Mapped[datetime | None] = col(label="Ngày duyệt", readonly=True)
    items: Mapped[list["ExecutionItem"]] = owned(
        back_populates="execution", order_by="ExecutionItem.id"
    )


class ExecutionItem(Model):
    execution_id: Mapped[int] = fk(Execution, ondelete="CASCADE")
    template_item_id: Mapped[int] = fk(TemplateItem)
    execution: Mapped[Execution] = rel(back_populates="items")
    template_item: Mapped[TemplateItem] = rel()
    status: Mapped[str | None] = col(choices=["OK", "NG"])
    attachments = attachments()


class Survey(Model):
    feedback: Mapped[str]
