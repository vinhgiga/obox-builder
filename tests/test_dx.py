"""Tests for Phase 1 DX features: Choices, errors, CrudView layout, templates, TestApp."""

from __future__ import annotations

import json
import sys
from types import ModuleType

import obox
import pytest
import settings
from checksheet.models import Item
from obox import (
    Choices,
    ConflictError,
    Context,
    CrudView,
    Page,
    Settings,
    UpdateView,
    ValidationError,
    route,
)
from obox.db import Mapped, Model, col, fk, ref
from obox.query import Predicate
from obox.testing import TestApp
from obox.ui import Button, Save, SegmentedControl, Select
from obox.uploads import attachments
from sqlalchemy import select


class TicketStatus(Choices):
    OPEN = "open", "Open", "blue"
    IN_PROGRESS = "in_progress", "In Progress", "orange"
    CLOSED = "closed", "Closed", "green"


class TicketPriority(Choices):
    LOW = "low", "Low"
    HIGH = "high", "High", "danger"


class DxTeam(Model):
    __tablename__ = "dx_team"
    name: Mapped[str] = col(unique=True, label="Team")

    def __str__(self) -> str:
        return self.name


class DxTicket(Model):
    __tablename__ = "dx_ticket"
    code: Mapped[str] = col(unique=True, label="Code")
    title: Mapped[str] = col(label="Title")
    team_id: Mapped[int] = fk(DxTeam, label="Team")
    status: Mapped[TicketStatus] = col(default=TicketStatus.OPEN, label="Status")
    priority: Mapped[TicketPriority | None] = col(nullable=True, label="Priority")
    team: Mapped[DxTeam] = ref()
    files = attachments("files")


def _register_temp_app(
    monkeypatch, name: str, views_map: dict[str, object], models: tuple[type[Model], ...] = ()
) -> None:
    pkg = ModuleType(name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    pkg.__file__ = __file__
    models_mod = ModuleType(f"{name}.models")
    for model in models:
        monkeypatch.setattr(model, "__module__", models_mod.__name__)
        setattr(models_mod, model.__name__, model)
    views_mod = ModuleType(f"{name}.views")
    for attr, obj in views_map.items():
        obj.__module__ = views_mod.__name__
        setattr(views_mod, attr, obj)
    monkeypatch.setitem(sys.modules, name, pkg)
    monkeypatch.setitem(sys.modules, models_mod.__name__, models_mod)
    monkeypatch.setitem(sys.modules, views_mod.__name__, views_mod)


def test_choices_model_mapping_and_helpers():
    assert TicketStatus.OPEN == "open"
    assert TicketStatus.OPEN.label == "Open"
    assert TicketStatus.OPEN.color == "blue"
    assert TicketPriority.LOW.color is None
    assert TicketStatus.options() == [
        ("open", "Open"),
        ("in_progress", "In Progress"),
        ("closed", "Closed"),
    ]
    assert TicketStatus.colors() == {
        "open": "blue",
        "in_progress": "orange",
        "closed": "green",
    }
    status_col = DxTicket.__table__.c.status
    assert status_col.type.native_enum is False
    assert status_col.type.enums == ["open", "in_progress", "closed"]
    assert status_col.type.python_type is TicketStatus
    prio_col = DxTicket.__table__.c.priority
    assert prio_col.nullable is True
    assert prio_col.type.enums == ["low", "high"]


async def test_choices_and_crud_fields_split_and_layout(monkeypatch, tmp_path):
    @route()
    class TicketCrud(CrudView):
        label = "Tickets"
        model = DxTicket
        list_fields = ["code", "team.name", "status", "priority"]
        form_fields = [("code", "title"), ("team_id", "status"), "priority", "files"]
        filters = ["status", "priority"]
        form_overrides = {"status": SegmentedControl()}

    @route(path="/dxapp/dx_ticket/{id}/fieldsets", name="dxapp.dx_ticket.fieldsets")
    class TicketFieldsets(UpdateView):
        label = "Edit Ticket"
        model = DxTicket
        fieldsets = [
            ("General", {"fields": [("code", "title")], "description": "Core metadata"}),
            ("Classification", {"fields": ["team_id", "status", "priority"]}),
        ]
        readonly_fields = ["status"]

    @route(path="/dxapp/status-picker", name="dxapp.status_picker")
    class StatusPicker(Page):
        status_select = Select("Status", options=TicketStatus)
        status_seg = SegmentedControl("Kind", options=TicketStatus)

    _register_temp_app(
        monkeypatch,
        "dxapp",
        {
            "TicketCrud": TicketCrud,
            "TicketFieldsets": TicketFieldsets,
            "StatusPicker": StatusPicker,
        },
        models=(DxTeam, DxTicket),
    )

    cfg = Settings(SECRET_KEY="test", INSTALLED_APPS=["dxapp"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)

        async with t.session() as db:
            team = DxTeam(name="Platform")
            db.add(team)
            await db.flush()
            ticket = DxTicket(
                code="T-1",
                title="Fix badge",
                team_id=team.id,
                status=TicketStatus.IN_PROGRESS,
                priority=TicketPriority.HIGH,
            )
            db.add(ticket)
            await db.commit()
            team_id, ticket_id = team.id, ticket.id

        # CrudView list uses list_fields and renders Choices labels, badges, and filter choices
        grid_res = await t.get("/dxapp/dx_ticket")
        assert grid_res.status_code == 200
        assert "Platform" in grid_res.text
        assert "Fix badge" not in grid_res.text
        assert 'data-badge="orange"' in grid_res.text
        assert '<span class="badge rounded-pill bg-orange text-white">In Progress</span>' in (
            grid_res.text
        )
        assert 'data-badge="danger"' in grid_res.text
        assert '<span class="badge rounded-pill bg-danger text-white">High</span>' in grid_res.text
        assert '"in_progress": "In Progress"' in grid_res.text or (
            '"in_progress":"In Progress"' in grid_res.text
        )

        # Group by Choices displays human label in group header
        grouped = await t.get("/dxapp/dx_ticket?group=status")
        assert grouped.status_code == 200
        assert "In Progress (1)" in grouped.text

        # CrudView form uses form_fields with row tuples and SegmentedControl auto-colors
        new_res = await t.get("/dxapp/dx_ticket/new")
        assert new_res.status_code == 200
        assert '<div class="row g-3">' in new_res.text
        assert "btn-outline-blue" in new_res.text
        assert "btn-outline-orange" in new_res.text
        assert "btn-outline-green" in new_res.text
        assert ">In Progress<" in new_res.text

        # Create via form with attachment works and attachment download honors form_fields
        created = await t.post(
            "/dxapp/dx_ticket/new",
            data={
                "code": "T-2",
                "title": "New ticket",
                "team_id": str(team_id),
                "status": "closed",
                "priority": "low",
            },
            files={"files": ("note.txt", b"hello", "text/plain")},
        )
        assert created.status_code == 303, created.text
        async with t.session() as db:
            saved = await db.scalar(select(DxTicket).where(DxTicket.code == "T-2"))
            assert saved is not None
            assert saved.status is TicketStatus.CLOSED
            assert saved.priority is TicketPriority.LOW
            from obox.files import Attachment

            att = await db.scalar(select(Attachment))
            assert att is not None
            att_id = att.id

        dl = await t.get(f"/_files/{att_id}")
        assert dl.status_code == 200
        assert dl.content == b"hello"

        # Fieldsets render legend, description, row tuple, and readonly Choices badge + label
        fs_res = await t.get(f"/dxapp/dx_ticket/{ticket_id}/fieldsets")
        assert fs_res.status_code == 200
        assert "<legend" in fs_res.text
        assert "General" in fs_res.text
        assert "Core metadata" in fs_res.text
        assert "Classification" in fs_res.text
        assert '<div class="row g-3">' in fs_res.text
        assert '<span class="badge rounded-pill bg-orange text-white">In Progress</span>' in (
            fs_res.text
        )

        # Standalone UI Select & SegmentedControl accept Choices class directly
        picker = await t.get("/dxapp/status-picker")
        assert picker.status_code == 200
        assert '<option value="in_progress">In Progress</option>' in picker.text
        assert "btn-outline-orange" in picker.text


async def test_validation_error_conflict_error_and_require_user(monkeypatch, tmp_path):
    @route(path="/checksheet/dx/field-err", methods=["POST"])
    async def field_err(ctx: Context):
        user = ctx.require_user()
        assert user.username == "admin"
        raise ValidationError("Invalid code", field="code")

    @route(path="/checksheet/dx/multi-err", methods=["POST"])
    async def multi_err(ctx: Context):
        raise ValidationError({"code": "Code taken", "name": "Name required"})

    @route(path="/checksheet/dx/conflict", methods=["POST"])
    async def conflict_route(ctx: Context):
        raise ConflictError("Already approved")

    @route(path="/checksheet/dx/anon-user", perm=None)
    async def anon_user(ctx: Context):
        ctx.require_user()
        return {"ok": True}

    async def failing_bulk(ctx: Context, queryset):
        raise ValidationError("Cannot process item", field="template_id")

    @route()
    class DxBulkItems(CrudView):
        model = Item
        fields = ["code", "name"]
        fail_bulk = Button("Fail bulk", selection=True, onclick=failing_bulk)

    _register_temp_app(
        monkeypatch,
        "dxerr",
        {
            "field_err": field_err,
            "multi_err": multi_err,
            "conflict_route": conflict_route,
            "anon_user": anon_user,
            "DxBulkItems": DxBulkItems,
        },
    )

    cfg = Settings(SECRET_KEY="test", INSTALLED_APPS=["checksheet", "dxerr"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        # Anonymous calling ctx.require_user() gets 403
        anon = await t.get("/checksheet/dx/anon-user", headers={"Accept": "application/json"})
        assert anon.status_code == 403

        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)

        # Single-field ValidationError (HTMX fragment + JSON)
        hx_one = await t.post("/checksheet/dx/field-err", headers={"HX-Request": "true"})
        assert hx_one.status_code == 422
        assert '<span data-field-error="code">Invalid code</span>' in hx_one.text

        json_one = await t.post(
            "/checksheet/dx/field-err", headers={"Accept": "application/json"}
        )
        assert json_one.status_code == 422
        assert json_one.json() == {"detail": "Invalid code", "field": "code"}

        # Multi-field ValidationError (HTMX fragment + JSON)
        hx_multi = await t.post("/checksheet/dx/multi-err", headers={"HX-Request": "true"})
        assert hx_multi.status_code == 422
        assert '<span data-field-error="code">Code taken</span>' in hx_multi.text
        assert '<span data-field-error="name">Name required</span>' in hx_multi.text

        json_multi = await t.post(
            "/checksheet/dx/multi-err", headers={"Accept": "application/json"}
        )
        assert json_multi.status_code == 422
        assert json_multi.json() == {
            "detail": "Code taken",
            "field": "code",
            "errors": {"code": "Code taken", "name": "Name required"},
        }

        # ConflictError -> 409
        conf = await t.post("/checksheet/dx/conflict", headers={"Accept": "application/json"})
        assert conf.status_code == 409
        assert conf.json() == {"detail": "Already approved"}

        # ValidationError inside bulk action onclick -> 422 with field error
        async with t.session() as db:
            item = Item(code="I1", category="A", name="Pump")
            db.add(item)
            await db.commit()
            item_id = item.id

        bulk_res = await t.post(
            "/dxerr/item/_c/fail_bulk",
            data={"_ids": json.dumps([item_id])},
            headers={"HX-Request": "true"},
        )
        assert bulk_res.status_code == 422
        assert '<span data-field-error="template_id">Cannot process item</span>' in bulk_res.text


async def test_record_hidden_save_actions_and_base_blocks(monkeypatch, tmp_path):
    @route(path="/dxblocks/item/{id}/edit", name="dxblocks.item.update")
    class ConditionalItemUpdate(UpdateView):
        label = "Conditional Item"
        model = Item
        fields = ["code", "name"]
        approve = Save("Approve", when=Predicate({"code": "APPROVABLE"}))

    @route(path="/dxblocks/page", name="dxblocks.page")
    async def custom_blocks_page(ctx: Context):
        return ctx.render_page("custom_blocks.html")

    _register_temp_app(
        monkeypatch,
        "dxblocks",
        {
            "ConditionalItemUpdate": ConditionalItemUpdate,
            "custom_blocks_page": custom_blocks_page,
        },
    )

    cfg = Settings(SECRET_KEY="test", INSTALLED_APPS=["checksheet", "dxblocks"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)

        async with t.session() as db:
            i1 = Item(code="OTHER", category="A", name="Motor")
            i2 = Item(code="APPROVABLE", category="A", name="Valve")
            db.add_all([i1, i2])
            await db.commit()
            id1, id2 = i1.id, i2.id

        # When custom Save button is hidden by when=, no fallback default Save button renders
        hidden_res = await t.get(f"/dxblocks/item/{id1}/edit")
        assert hidden_res.status_code == 200
        main_html = hidden_res.text.split('<main id="main">', 1)[1].split("</main>", 1)[0]
        assert "Approve" not in main_html
        assert 'type="submit"' not in main_html

        # When when= matches, the custom Save button renders
        shown_res = await t.get(f"/dxblocks/item/{id2}/edit")
        assert shown_res.status_code == 200
        assert "Approve" in shown_res.text
        assert 'name="intent" value="approve"' in shown_res.text

        # base.html supports {% block head %} and {% block scripts %}
        loader = t.reg.env.loader
        monkeypatch.setattr(loader, "searchpath", [str(tmp_path), *loader.searchpath])
        (tmp_path / "custom_blocks.html").write_text(
            '{% extends "base.html" %}'
            '{% block head %}<meta name="x-test" content="ok">{% endblock %}'
            "{% block content %}<p>Body</p>{% endblock %}"
            '{% block scripts %}<script data-test="1"></script>{% endblock %}'
        )
        page = await t.get("/dxblocks/page")
        assert page.status_code == 200
        assert '<meta name="obox-head">' in page.text
        assert page.text.index('<meta name="obox-head">') < page.text.index(
            '<meta name="x-test" content="ok">'
        )
        assert page.text.index('<meta name="x-test" content="ok">') < page.text.index("</head>")
        assert page.text.index("<p>Body</p>") < page.text.index('<script data-test="1"></script>')
        assert page.text.index('<script data-test="1"></script>') < page.text.index("</body>")

        # Boosted and history-restore requests include full head block for obox.js head sync
        for hdr in (
            {"HX-Request": "true", "HX-Boosted": "true"},
            {"HX-Request": "true", "HX-History-Restore-Request": "true"},
        ):
            boosted = await t.get("/dxblocks/page", headers=hdr)
            assert boosted.status_code == 200
            assert '<meta name="obox-head">' in boosted.text
            assert '<meta name="x-test" content="ok">' in boosted.text


def test_field_layout_validation_errors(monkeypatch):
    def check_invalid(view_cls):
        _register_temp_app(monkeypatch, "dxbad", {"Bad": view_cls})
        obox.create_app(Settings(SECRET_KEY="test", INSTALLED_APPS=["dxbad"]))

    @route()
    class BothFieldsAndFieldsets(CrudView):
        model = Item
        form_fields = ["code"]
        fieldsets = [("G", {"fields": ["code"]})]

    with pytest.raises(ValueError, match="either fieldsets or form_fields"):
        check_invalid(BothFieldsAndFieldsets)

    @route()
    class DuplicateFields(CrudView):
        model = Item
        fields = [("code", "name"), "code"]

    with pytest.raises(ValueError, match="duplicate field"):
        check_invalid(DuplicateFields)

    @route()
    class EmptyRow(CrudView):
        model = Item
        fields = [()]

    with pytest.raises(ValueError, match="invalid field row"):
        check_invalid(EmptyRow)

    @route(perm={"list": None})
    class PublicMissingListFields(CrudView):
        model = Item
        form_fields = ["code"]

    with pytest.raises(ValueError, match="public views require explicit fields"):
        check_invalid(PublicMissingListFields)


async def test_testing_harness_helpers(tmp_path):
    installed = []

    def extra_setup(app):
        installed.append(True)

        @app.get("/ping")
        async def ping():
            return {"pong": True}

    async with TestApp(settings, tmp_path=tmp_path, setup=extra_setup) as t:
        assert installed == [True]
        assert (await t.get("/ping")).json() == {"pong": True}

        # create_user + force_login by User and by username string (even without password)
        inspector = await t.create_user("insp", roles=["inspector"])
        await t.force_login(inspector)
        assert (await t.get("/auth/profile")).status_code == 200
        assert "X-CSRF-Token" in t.client.headers

        await t.force_login("insp")
        assert (await t.get("/auth/profile")).status_code == 200

        # Real login flow syncs CSRF automatically
        await t.create_user("admin", password="secret-password", superuser=True)
        res = await t.login("admin", "secret-password")
        assert res.status_code == 303
        assert "X-CSRF-Token" in t.client.headers

        # Logout clears cookies & CSRF
        t.logout()
        assert "X-CSRF-Token" not in t.client.headers
        assert (await t.get("/auth/profile")).status_code == 303
