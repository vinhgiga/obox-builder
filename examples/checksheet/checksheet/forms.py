from fastapi import HTTPException
from obox.forms import BulkForm

from .models import Template


class ScheduleForm(BulkForm):
    template_name = "checksheet/add_schedules.html"
    selection_name = "items"

    async def context(self, ctx, rows, available):
        templates = await ctx.db.scalars(ctx.q(Template).order_by(Template.name))
        return {**await super().context(ctx, rows, available), "templates": list(templates)}

    async def clean(self, ctx, rows):
        template_id = int(ctx.text("template_id"))
        if not await ctx.db.scalar(ctx.q(Template).where(Template.id == template_id)):
            raise HTTPException(422, "Biểu mẫu không hợp lệ")
        pattern = ctx.text("interval_pattern").strip()
        if not pattern:
            raise HTTPException(422, "Cần nhập chu kỳ")
        return {"template_id": template_id, "interval_pattern": pattern}
