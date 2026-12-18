import pytest
from obox.auth import User
from obox.core import codes
from obox.query import where
from obox.ui import Select, graph
from obox.views import CrudView, derive, resolve, route


def test_conventions():
    assert derive("poll", "question", "calendar").perm == "poll.question.list"

    @route
    class Users(CrudView):
        model = User
        perm = {"create": None}
        path = {"list": "/members"}

    specs = {s.action: s for s in resolve(Users, "team")}
    assert specs["list"].path == "/members"
    assert specs["create"].perm is None
    assert specs["update"].name == "team.user.update"
    with pytest.raises(ValueError, match="permission"):
        list(codes(""))
    with pytest.raises(ValueError, match="field"):
        where(User, {"password_hash": "x"})


def test_graph():
    class Cycle:
        a = Select(keys=["b"])
        b = Select(keys=[a])

    with pytest.raises(ValueError, match="a -> b -> a"):
        graph(Cycle)

    class Missing:
        a = Select(keys=["wrong"])

    with pytest.raises(ValueError, match="wrong"):
        graph(Missing)
