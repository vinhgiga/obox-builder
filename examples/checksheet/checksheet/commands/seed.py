"""Create a small demo for an existing superuser. Safe to re-run."""

import asyncio
from datetime import timedelta

from checksheet.models import Execution, Item, Template, TemplateItem
from checksheet.services import ExecutionService
from obox.cli import registry
from obox.contrib.auth import User
from obox.core import Context
from sqlalchemy import select


async def seed():
    reg = registry()
    try:
        async with reg.database.session() as db, db.begin():
            ctx = Context(reg, db)
            user = await db.scalar(
                select(User).where(User.is_superuser.is_(True)).order_by(User.id)
            )
            if not user:
                raise ValueError("Run obox createsuperuser first")
            if await db.scalar(select(Item).filter_by(code="DEMO-01")):
                return
            template = ctx.add(Template(name="Kiểm tra đầu ca"))
            await db.flush()
            for i, name in enumerate(["Nguồn điện", "Áp suất", "Tiếng ồn", "Vệ sinh"]):
                ctx.add(TemplateItem(template_id=template.id, name=name, order=i))
            for n, (category, name, offset) in enumerate(
                [
                    ("Khí nén", "Máy nén số 1", -1),
                    ("Khí nén", "Máy nén số 2", 0),
                    ("Đóng gói", "Máy đóng thùng", 1),
                ],
                1,
            ):
                item = ctx.add(Item(category=category, name=name, code=f"DEMO-{n:02}"))
                await db.flush()
                obj = ctx.add(
                    Execution(
                        template_id=template.id,
                        item_id=item.id,
                        created_by_id=user.id,
                        planned_date=ctx.today() + timedelta(days=offset),
                    )
                )
                await db.flush()
                await ExecutionService.create_items(ctx, obj)
    finally:
        await reg.database.dispose()


def main():
    asyncio.run(seed())
