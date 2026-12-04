"""The application home page."""

from fastapi import Request, Response

from obox.views.base import TemplateView
from obox.web.i18n import translate


class HomeView(TemplateView):
    template_name = "obox/home.html"

    async def get(self, request: Request) -> Response:
        return await self.render(request, title=translate(request, "Home"))
