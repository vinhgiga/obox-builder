from obox.views.base import TemplateView
from obox.views.generic.detail import DetailView
from obox.views.generic.edit import CreateView, DeleteView, FormView, UpdateView
from obox.views.generic.index import IndexView
from obox.views.generic.list import GridView
from obox.views.generic.model import ModelView

__all__ = [
    "CreateView",
    "DeleteView",
    "DetailView",
    "FormView",
    "GridView",
    "IndexView",
    "ModelView",
    "TemplateView",
    "UpdateView",
]
