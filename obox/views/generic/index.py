"""The default applications landing page."""

from typing import Any

from obox.views.generic.base import TemplateView


class IndexView(TemplateView):
    template_name = "obox/index.html"
    title = "Applications"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        return {
            **super().get_context_data(**kwargs),
            "applications": self.request.state.obox_catalog["apps"],
        }
