from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import Response

from obox.core.async_utils import invoke
from obox.core.exceptions import NotFound
from obox.views.generic._model import (
    ModelContextMixin,
    ModelT,
    ModelTemplateMixin,
    field_options,
)


class SingleObjectMixin(ModelContextMixin[ModelT]):
    object: ModelT | None = None

    async def get_object(self) -> ModelT:
        if "pk" not in self.kwargs:
            raise NotFound("Record is unavailable.")
        return await self.bound_resource().get_object(
            self.kwargs["pk"],
            action=getattr(self, "action", "retrieve"),
        )

    def get_context_data(self, **kwargs: Any) -> Any:
        return super().get_context_data(object=self.object, **kwargs)


class SingleObjectTemplateResponseMixin(ModelTemplateMixin, SingleObjectMixin[ModelT]):
    template_name_suffix = "detail"

    def get_template_names(self) -> list[str]:
        return self.model_template_names(self.bound_resource().model, self.template_name_suffix)


class DetailView(SingleObjectTemplateResponseMixin[ModelT]):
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
