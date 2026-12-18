from typing import Any

from .core import Context
from .ui import Inline, SegmentedControl, Textarea

__all__ = ["BulkForm", "Inline", "SegmentedControl", "Textarea"]


class BulkForm:
    template_name = "bulk.html"
    selection_name = "_selected"

    async def context(self, ctx: Context, rows: list[Any], available: Any) -> dict[str, Any]:
        """Build the intermediate form from selected rows and the permitted query."""
        view = ctx.spec.view
        choices = await ctx.db.scalars(available.order_by(view.model.id))
        return {
            "picker": {
                "name": self.selection_name,
                "label": view.label or view.model.__name__,
                "value": {str(row.id): row for row in rows},
            },
            "options": [(str(row.id), str(row)) for row in choices],
        }

    async def clean(self, ctx: Context, rows: list[Any]) -> dict[str, Any]:
        """Validate submitted fields and return keyword arguments for the handler."""
        return {}
