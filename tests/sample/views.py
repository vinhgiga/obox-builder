from obox import CreateView, DeleteView, DetailView, GridView, UpdateView, route
from obox.ui import Inline

from .models import Category, Entry


@route()
class CategoryGrid(GridView):
    model = Category
    modal = True
    search = ["name"]


@route()
class CategoryDetail(DetailView):
    model = Category


@route()
class CategoryCreate(CreateView):
    model = Category


@route()
class CategoryUpdate(UpdateView):
    model = Category


@route()
class CategoryDelete(DeleteView):
    model = Category


class EntryBase:
    model = Entry
    fields = ["category_id", "at", "attachments"]
    inlines = [Inline("lines", title="Lines", fields=["name", "attachments"], dynamic=True)]


@route()
class EntryGrid(EntryBase, GridView):
    modal = True
    filterable = ["at"]


@route()
class EntryDetail(EntryBase, DetailView):
    pass


@route()
class EntryCreate(EntryBase, CreateView):
    pass


@route()
class EntryUpdate(EntryBase, UpdateView):
    pass


@route()
class EntryDelete(EntryBase, DeleteView):
    pass
