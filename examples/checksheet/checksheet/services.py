from datetime import UTC, datetime, time, timedelta

from dateutil.rrule import rrulestr
from fastapi import HTTPException
from obox.uploads import purge

from .models import Execution, ExecutionItem, TemplateItem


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
        raise HTTPException(422, "Biểu mẫu chưa có hạng mục")
    for key in ids:
        ctx.add(ExecutionItem(execution_id=execution.id, template_item_id=key))


async def generate(ctx, schedule):
    pattern = schedule.interval_pattern.replace("\r", "")
    if not pattern.startswith("DTSTART:") or not any(
        "FREQ=" + f in pattern for f in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY")
    ):
        raise HTTPException(422, "Cần DTSTART và RRULE theo ngày, tuần, tháng hoặc năm")
    lines = pattern.strip().splitlines()
    if len(lines) != 2 or not lines[1].startswith("RRULE:") or len(pattern) > 512:
        raise HTTPException(422, "Lịch không hợp lệ")
    parts = lines[1][6:].split(";")
    fields = dict(x.split("=", 1) for x in parts)
    if (
        len(parts) != len(fields)
        or fields.get("FREQ") not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
        or int(fields.get("INTERVAL", 1)) < 1
        or fields.keys() & {"BYSECOND", "BYMINUTE", "BYHOUR"}
    ):
        raise HTTPException(422, "Lịch không hợp lệ")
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
            await create_items(ctx, execution)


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


def approve(ctx, obj):
    obj.approved_by_id = ctx.user.id
    obj.approved_at = ctx.now().astimezone(UTC)
    ctx.emit("checksheet.execution.approved", obj=obj)


def smart_fill(ctx, obj):
    return {
        "check_date": ctx.today().isoformat(),
        **{f"items-{i}-status": row.status or "OK" for i, row in enumerate(obj.items)},
    }
