from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import Response

from obox.core.async_utils import invoke
from obox.core.exceptions import NotFound
from obox.views.generic._model import ModelPage, ModelT
from obox.web.query import parameters

HISTORY_PERMISSION = "activity.access_history"


class HistoryView(ModelPage[ModelT]):
    template_name_suffix = "history"

    async def get(self, request: Request, **kwargs: Any) -> Response:
        from obox.contrib.activity.services import read

        resource = self.bound_resource()
        activity = request.app.state.obox.feature("activity")
        if activity is None or resource.model not in activity.fields:
            raise NotFound("History is unavailable.")
        record_id = str(self.kwargs["pk"])
        await resource.get_object(record_id)
        params = parameters(request.query_params.multi_items(), {"kind", "limit", "cursor"})
        result = await read(
            activity,
            resource.model,
            record_id,
            params,
            request.state.obox_context,
            fields=resource.readable,
        )
        return await self._render_to_response(
            await invoke(
                self.get_context_data,
                title=f"{resource.model.__name__} history",
                items=result["items"],
                page=result["page"],
            )
        )
