from typing import Generic

from fastapi import Request, Response

from obox.resources import ModelResource
from obox.views.base import TemplateView
from obox.views.generic._model import ModelT, model_page


class DetailView(TemplateView, Generic[ModelT]):
    template_name = "obox/generic/detail.html"
    resource: type[ModelResource[ModelT]]

    async def get(self, request: Request) -> Response:
        page = model_page(request, self.ctx, getattr(self, "resource", None))
        resource = page.resource
        obj = await page.record(request)
        return await self.render(
            request,
            title=resource.model.__name__,
            object=obj,
            resource=resource,
            list_url=page.url(request, "list"),
            change_url=await page.write_url(request, "update", obj),
            delete_url=await page.write_url(request, "delete", obj),
            values=[
                {
                    "name": name,
                    "label": name.replace("_", " ").capitalize(),
                    "value": resource.specs[name].serialize(getattr(obj, name)),
                }
                for name in resource.readable
            ],
        )
