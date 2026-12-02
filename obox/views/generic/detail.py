from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import Response

from obox.core.async_utils import invoke
from obox.views.generic._model import ModelPage, ModelT, field_options


class DetailView(ModelPage[ModelT]):
    async def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        self.object = obj = await self.get_object()
        resource = self.bound_resource()
        options = field_options(resource)
        names = resource.readable if self.fields is None else self.fields
        values = [
            {**options[name], "value": resource.specs[name].serialize(getattr(obj, name))}
            for name in dict.fromkeys(names)
            if name in options
        ]
        return await self._render_to_response(
            await invoke(
                self.get_context_data,
                **{
                    **kwargs,
                    "title": resource.model.__name__,
                    "values": values,
                    "change_url": await self.write_url("update", resource, obj),
                    "delete_url": await self.write_url("delete", resource, obj),
                },
            )
        )
