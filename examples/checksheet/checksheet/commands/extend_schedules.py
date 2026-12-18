import asyncio

from checksheet.models import Schedule
from checksheet.services import generate
from obox.cli import registry
from obox.core import Context


def main():
    async def run():
        reg = registry()
        async with reg.database.session() as db:
            ctx = Context(reg, db)
            for obj in await db.scalars(ctx.q(Schedule)):
                await generate(ctx, obj)
            await db.commit()
        await reg.database.dispose()

    asyncio.run(run())
