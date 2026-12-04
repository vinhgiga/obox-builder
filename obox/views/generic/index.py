from fastapi import Request, Response

from obox.views.base import TemplateView
from obox.web.i18n import translate
from obox.web.navigation import app_list


class IndexView(TemplateView):
    template_name = "obox/index.html"

    async def get(self, request: Request) -> Response:
        return await self.render(
            request,
            title=translate(request, "Applications"),
            applications=await app_list(request.app.state.obox, request, self.ctx),
        )
