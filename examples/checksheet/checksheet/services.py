from datetime import UTC, datetime, time, timedelta

from dateutil.rrule import rrulestr
from obox import ModelService, ValidationError
from obox.db import reorder
from obox.query import Predicate, Today
from obox.uploads import purge
from sqlalchemy import inspect

from .models import Execution, ExecutionItem, Schedule, Template, TemplateItem


class TemplateService(ModelService[Template], model=Template):
    async def before_update(self, obj, data):
        await self.prepare_orders(self._get_ctx(), obj)

    @staticmethod
    async def prepare_orders(ctx, template):
        # Free occupied positions before swapping rows or reusing a deleted position.
        removed = inspect(template).attrs["items"].history.deleted
        changed = [
            item for item in template.items if inspect(item).attrs.order.history.has_changes()
        ]
        if not changed or (not removed and all(item.id is None for item in changed)):
            return
        await reorder(ctx.db, template.items, field="order")


class ExecutionService(ModelService[Execution], model=Execution):
    ALL_OK = Predicate({"items": {"some": {}, "every": {"status": "OK"}}})
    OVERDUE = Predicate({"planned_date": {"lt": Today()}, "check_date": None})
    DUE_TODAY = Predicate({"planned_date": Today(), "check_date": None})
    PENDING = Predicate({"check_date": {"not": None}, "approved_at": None})
    APPROVED = Predicate({"approved_at": {"not": None}})
    APPROVABLE = PENDING & Predicate({"items": {"some": {}, "every": {"status": {"not": None}}}})

    def scope(self, user):
        ctx = self._get_ctx()
        if not ctx.has_perm("checksheet.execution.all"):
            return {"created_by_id": user.id}
        return None

    async def after_create(self, obj):
        await self.create_items(self._get_ctx(), obj)

    @staticmethod
    async def create_items(ctx, execution):
        ids = list(
            await ctx.db.scalars(
                ctx.q(TemplateItem)
                .where(TemplateItem.template_id == execution.template_id)
                .order_by(TemplateItem.order)
                .with_only_columns(TemplateItem.id)
            )
        )
        if not ids:
            raise ValidationError("Biểu mẫu chưa có hạng mục")
        for key in ids:
            ctx.add(ExecutionItem(execution_id=execution.id, template_item_id=key))

    @staticmethod
    def approve(ctx, queryset):
        obj = ctx.obj
        obj.approved_by_id = ctx.user.id
        obj.approved_at = ctx.now().astimezone(UTC)
        ctx.emit("checksheet.execution.approved", obj=obj)

    @staticmethod
    def smart_fill(ctx, queryset):
        obj = ctx.obj
        return {
            "check_date": ctx.text("check_date") or ctx.today().isoformat(),
            **{
                f"items-{i}-status": ctx.text(f"items-{i}-status") or row.status or "OK"
                for i, row in enumerate(obj.items)
            },
        }


class ScheduleService(ModelService[Schedule], model=Schedule):
    async def after_create(self, obj):
        await self.generate(self._get_ctx(), obj)

    async def before_delete(self, obj):
        await self.purge_future(self._get_ctx(), obj)
    @staticmethod
    async def add_schedules(ctx, queryset, *, template_id, interval_pattern):
        for item in await ctx.db.scalars(queryset):
            schedule = ctx.add(
                Schedule(
                    item_id=item.id,
                    template_id=template_id,
                    interval_pattern=interval_pattern,
                    created_by_id=ctx.user.id,
                )
            )
            await ctx.db.flush()
            await ScheduleService.generate(ctx, schedule)

    @staticmethod
    async def generate(ctx, schedule):
        pattern = schedule.interval_pattern.replace("\r", "")
        if not pattern.startswith("DTSTART:") or not any(
            "FREQ=" + f in pattern for f in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY")
        ):
            raise ValidationError("Cần DTSTART và RRULE theo ngày, tuần, tháng hoặc năm")
        lines = pattern.strip().splitlines()
        if len(lines) != 2 or not lines[1].startswith("RRULE:") or len(pattern) > 512:
            raise ValidationError("Lịch không hợp lệ")
        parts = lines[1][6:].split(";")
        fields = dict(x.split("=", 1) for x in parts)
        if (
            len(parts) != len(fields)
            or fields.get("FREQ") not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
            or int(fields.get("INTERVAL", 1)) < 1
            or fields.keys() & {"BYSECOND", "BYMINUTE", "BYHOUR"}
        ):
            raise ValidationError("Lịch không hợp lệ")
        rule = rrulestr(pattern, ignoretz=True)
        start = datetime.combine(ctx.today(), time.min)
        dates = {
            d.date()
            for d in rule.between(start, start + timedelta(days=ctx.settings.HORIZON), inc=True)
        }
        with ctx.system():
            dates.difference_update(
                await ctx.db.scalars(
                    ctx.q(Execution)
                    .where(Execution.schedule_id == schedule.id)
                    .with_only_columns(Execution.planned_date)
                )
            )
            for day in sorted(dates):
                execution = ctx.add(
                    Execution(
                        schedule_id=schedule.id,
                        template_id=schedule.template_id,
                        item_id=schedule.item_id,
                        planned_date=day,
                        created_by_id=schedule.created_by_id,
                    )
                )
                await ctx.db.flush()
                await ExecutionService.create_items(ctx, execution)

    @staticmethod
    async def purge_future(ctx, schedule):
        with ctx.system():
            stmt = (
                ctx.q(Execution)
                .where(
                    Execution.schedule_id == schedule.id,
                    Execution.planned_date >= ctx.today(),
                    Execution.check_date.is_(None),
                    Execution.approved_at.is_(None),
                )
                .with_for_update()
            )
            for row in await ctx.db.scalars(stmt):
                await purge(ctx, row)
                await ctx.db.delete(row)
