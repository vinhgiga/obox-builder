import pytest
from obox.contrib.auth import User
from obox.core import codes
from obox.data import where
from obox.ui import Select, graph
from obox.views import CreateView, GridView, UpdateView, derive, resolve, route


def test_conventions():
    assert derive("poll", "question", "calendar").perm == "poll.question.view"

    @route(path="/members")
    class Users(GridView):
        model = User

    @route(perm=None)
    class UserCreate(CreateView):
        model = User

    @route()
    class UserUpdate(UpdateView):
        model = User

    [grid_spec] = list(resolve(Users, "team"))
    [create_spec] = list(resolve(UserCreate, "team"))
    [update_spec] = list(resolve(UserUpdate, "team"))
    assert grid_spec.path == "/members"
    assert create_spec.perm is None
    assert update_spec.name == "team.user.update"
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


@pytest.mark.parametrize("key", ["path", "name", "perm"])
def test_route_rejects_legacy_options(key):
    class Base(GridView):
        pass

    setattr(Base, key, "/x")
    with pytest.raises(TypeError, match=rf"@route\({key}="):
        route()(Base)

    class Child(Base):
        pass

    with pytest.raises(TypeError, match=rf"@route\({key}="):
        route()(Child)


def test_route_requires_parentheses():
    with pytest.raises(TypeError, match="positional"):
        route(GridView)


def test_subclass_has_independent_routes():
    @route(perm=None)
    class Base(CreateView):
        model = User

    @route()
    class Child(Base):
        pass

    [spec] = list(resolve(Child, "team"))
    assert spec.perm == "team.user.create"


def test_function_route_options_and_validation():
    from obox.contrib.auth import LOGIN

    @route()
    async def export_data(ctx):
        return {}

    [spec] = list(resolve(export_data, "team"))
    assert spec.path == "/team/export_data"
    assert spec.name == "team.export_data"
    assert spec.perm == LOGIN
    assert spec.methods == ("GET",)
    assert spec.csrf is True
    assert spec.action == "custom"
    assert spec.handler is export_data

    @route(
        path="/reports/{year:int}/{code}",
        name="team.report",
        perm="team.report.read",
        methods=["get", "POST", "GET"],
        csrf=False,
        label="Report",
    )
    def report(ctx):
        return {}

    [custom] = list(resolve(report, "team"))
    assert custom.path == "/reports/{year:int}/{code}"
    assert custom.name == "team.report"
    assert custom.perm == "team.report.read"
    assert custom.methods == ("GET", "POST")
    assert custom.csrf is False
    assert custom.title == "Report"

    with pytest.raises(TypeError):
        route(methods=["GET"])(GridView)
    with pytest.raises(TypeError):
        route(methods="POST")(lambda ctx: None)
    with pytest.raises(TypeError):
        route(methods=[])(lambda ctx: None)
    with pytest.raises(ValueError, match="invalid HTTP methods"):
        route(methods=["BREW"])(lambda ctx: None)
    with pytest.raises(TypeError):
        route(csrf="no")(lambda ctx: None)
    with pytest.raises(TypeError):
        route(label=123)(lambda ctx: None)
    with pytest.raises(TypeError):
        route()(int)

    @route(path="relative/path")
    def bad_path(ctx):
        return None

    with pytest.raises(ValueError, match="Invalid route path"):
        list(resolve(bad_path, "team"))

    @route(name="")
    def bad_name(ctx):
        return None

    with pytest.raises(ValueError, match="Invalid route name"):
        list(resolve(bad_name, "team"))
