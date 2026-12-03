from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from obox.components.ui import render_components
from obox.views.generic.base import TemplateView

if TYPE_CHECKING:
    from fastapi import Request, Response

    from obox.components.service import ComponentService


class ComponentView(TemplateView):
    """Render a template with the page's declared components."""

    component_names: Sequence[str] = ()
    components: Sequence[ComponentService] = ()

    async def get(self, request: Request, **kwargs: Any) -> Response:
        if self.components:
            kwargs.update(
                await render_components(
                    request.app.state.obox, self.components, request, request.state.obox_context
                )
            )
        return await super().get(request, **kwargs)
