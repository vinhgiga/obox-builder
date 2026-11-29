"""The application home page."""

from obox.views.generic.base import TemplateView


class HomeView(TemplateView):
    template_name = "obox/home.html"
    title = "Home"
