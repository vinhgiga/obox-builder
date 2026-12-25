from obox import CrudView, route
from obox.ui import Inline

from .models import Category, Entry


@route()
class Categories(CrudView):
    model = Category
    search = ["name"]


@route()
class Entries(CrudView):
    model = Entry
    fields = ["category_id", "at", "attachments"]
    filters = ["at"]
    inlines = [Inline("lines", title="Lines", fields=["name", "attachments"], dynamic=True)]
