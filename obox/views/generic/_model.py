from dataclasses import dataclass, field
from typing import Any

from fastapi import Request, Response
from fastapi.responses import RedirectResponse
from typing_extensions import TypeVar

from obox.core.async_utils import invoke
from obox.core.exceptions import ImproperlyConfigured, NotFound
from obox.core.principal import has_permission
from obox.resources import ModelResource, ViewAction, WriteAction
from obox.runtime.context import Context

ModelT = TypeVar("ModelT", default=Any)


@dataclass(frozen=True)
class ModelPageContext:
    resource: ModelResource[Any]
    names: dict[ViewAction, str] = field(default_factory=dict)
    prefix: str = ""

    def url(self, request: Request, action: ViewAction, obj: Any = None) -> str | None:
        name = self.names.get(action)
        if name and has_permission(request.user, f"{self.prefix}.{action}"):
            params = {} if obj is None else {"pk": getattr(obj, self.resource.lookup_name)}
            return request.url_for(name, **params).path
        return None

    async def write_url(self, request: Request, action: WriteAction, obj: Any = None) -> str | None:
        url = self.url(request, action, obj)
        return url if url and await invoke(self.resource.can, action, obj, request.user) else None

    async def record(self, request: Request, action: str = "retrieve") -> Any:
        if "pk" not in request.path_params:
            raise NotFound("Record is unavailable.")
        return await self.resource.get_object(request.path_params["pk"], action=action)

    def success(self, request: Request) -> Response:
        url = self.url(request, "list")
        return RedirectResponse(url, status_code=303) if url else Response(status_code=204)


def model_page(
    request: Request,
    ctx: Context,
    definition: type[ModelResource[Any]] | None = None,
) -> ModelPageContext:
    page = getattr(request.state, "obox_model_page", None)
    if page is None and definition is not None:
        page = ModelPageContext(definition())
    if page is None:
        raise ImproperlyConfigured("Register a ModelResource for this view.")
    return ModelPageContext(page.resource.bind(ctx.session, ctx.principal), page.names, page.prefix)
