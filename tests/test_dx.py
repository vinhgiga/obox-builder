"""Tests for Phase 1 DX features: Choices, errors, view layout, templates, TestApp."""

from __future__ import annotations

import asyncio
import json
import sys
from types import ModuleType

import obox
import pytest
from checksheet.models import Item
from obox import (
    Choices,
    ConflictError,
    Context,
    CreateView,
    DeleteView,
    DetailView,
    Form,
    GridView,
    Page,
    Settings,
    UpdateView,
    ValidationError,
    ViewNode,
    grid,
    route,
)
from obox.db import Mapped, Model, col, fk, owned, ref
from obox.query import Predicate
from obox.testing import TestApp
from obox.ui import Button, Group, Inline, Link, Save, SegmentedControl, Select
from obox.uploads import attachments
from sqlalchemy import select

import settings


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


async def test_choices_and_view_fields_and_layout(monkeypatch, tmp_path):
    @route()
    class TicketGrid(GridView):
        label = "Tickets"
        model = DxTicket
        fields = ["code", "team.name", "status", "priority"]
        filters = ["status", "priority"]

    class TicketFormBase:
        label = "Tickets"
        model = DxTicket
        fields = [("code", "title"), ("team_id", "status"), "priority", "files"]
        form_overrides = {"status": SegmentedControl()}

    @route()
    class TicketDetail(TicketFormBase, DetailView):
        pass

    @route()
    class TicketCreate(TicketFormBase, CreateView):
        pass

    @route()
    class TicketUpdate(TicketFormBase, UpdateView):
        pass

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
            "TicketGrid": TicketGrid,
            "TicketDetail": TicketDetail,
            "TicketCreate": TicketCreate,
            "TicketUpdate": TicketUpdate,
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

        # GridView renders Choices labels, badges, and filter choices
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

        # CreateView renders row tuples and SegmentedControl auto-colors
        new_res = await t.get("/dxapp/dx_ticket/create")
        assert new_res.status_code == 200
        assert '<div class="row g-3">' in new_res.text
        assert "btn-outline-blue" in new_res.text
        assert "btn-outline-orange" in new_res.text
        assert "btn-outline-green" in new_res.text
        assert ">In Progress<" in new_res.text

        # Create via form with attachment works and attachment download honors view fields
        created = await t.post(
            "/dxapp/dx_ticket/create",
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

    @grid.action("Fail bulk")
    async def fail_bulk(ctx: Context, queryset):
        raise ValidationError("Cannot process item", field="template_id")

    @route()
    class DxBulkItems(GridView):
        model = Item
        fields = ["code", "name"]
        actions = [fail_bulk]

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
            "/dxerr/item/_a/fail_bulk",
            data={"_ids": json.dumps([item_id])},
            headers={"HX-Request": "true"},
        )
        assert bulk_res.status_code == 422
        assert '<span data-field-error="template_id">Cannot process item</span>' in bulk_res.text


async def test_record_hidden_save_actions_and_base_blocks(monkeypatch, tmp_path):
    class ConditionalBottom(ViewNode):
        approve = Save("Approve", when=Predicate({"code": "APPROVABLE"}))

    @route(path="/dxblocks/item/{id}/edit", name="dxblocks.item.update")
    class ConditionalItemUpdate(UpdateView):
        label = "Conditional Item"
        model = Item
        fields = ["code", "name"]
        bottom_toolbar = ConditionalBottom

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

        # When custom Save button is guarded by when=, it renders disabled with an alert
        # right above the bottom toolbar and no fallback default Save button renders
        guarded_res = await t.get(f"/dxblocks/item/{id1}/edit")
        assert guarded_res.status_code == 200
        main_html = guarded_res.text.split('<main id="main">', 1)[1].split("</main>", 1)[0]
        assert "Approve" in main_html
        assert 'name="intent" value="approve" form="record-form" disabled' in main_html
        assert "data-when=" in main_html
        assert (
            'class="view-alerts" data-guard-alerts role="status" aria-live="polite">' in main_html
        )
        assert main_html.index('class="view-body"') < main_html.index('class="view-alerts"')
        assert main_html.index('class="view-alerts"') < main_html.index('class="view-bottom"')
        assert main_html.count('type="submit"') == 1

        # When when= matches, the custom Save button renders enabled and alert is hidden
        shown_res = await t.get(f"/dxblocks/item/{id2}/edit")
        assert shown_res.status_code == 200
        shown_main = shown_res.text.split('<main id="main">', 1)[1].split("</main>", 1)[0]
        assert "Approve" in shown_main
        assert 'name="intent" value="approve" form="record-form" disabled' not in shown_main
        assert 'data-guard-alerts role="status" aria-live="polite" hidden>' in shown_main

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
    class BothFieldsAndFieldsets(UpdateView):
        model = Item
        fields = ["code"]
        fieldsets = [("G", {"fields": ["code"]})]

    with pytest.raises(ValueError, match="either fieldsets or fields"):
        check_invalid(BothFieldsAndFieldsets)

    @route()
    class DuplicateFields(UpdateView):
        model = Item
        fields = [("code", "name"), "code"]

    with pytest.raises(ValueError, match="duplicate field"):
        check_invalid(DuplicateFields)

    @route()
    class EmptyRow(UpdateView):
        model = Item
        fields = [()]

    with pytest.raises(ValueError, match="invalid field row"):
        check_invalid(EmptyRow)

    @route(perm=None)
    class PublicMissingFields(GridView):
        model = Item

    with pytest.raises(ValueError, match="public views require explicit fields"):
        check_invalid(PublicMissingFields)


async def test_bottom_toolbar_and_default_save_options(monkeypatch, tmp_path):
    saved_intents: list[str] = []

    async def on_publish(ctx: Context, queryset):
        saved_intents.append(ctx.obj.code)

    @route(path="/dxbt/item/{id:int}/approve", name="dxbt.item.approve")
    async def approve_item(ctx: Context):
        return {"approved": True}

    class OrderedBottomToolbar(ViewNode):
        approve = Link("dxbt.item.approve", label="Approve Link")

        def layout(self, ctx: Context):
            return Group(justify="between")[
                Group(gap="sm")[
                    self.approve,
                    ctx.actions.save,
                    ctx.actions.save_add,
                    ctx.actions.save_continue,
                ],
                ctx.actions.delete,
            ]

    class CustomBottomToolbar(ViewNode):
        save = Save("Only Save")
        publish = Save("Publish", destination="update", onclick=on_publish)

        def layout(self, ctx: Context):
            return Group(gap="sm")[self.save, self.publish]

    class EmptyBottomToolbar(ViewNode):
        pass

    class TemplateBottomToolbar(ViewNode):
        template_name = "custom_bottom.html"
        save = Save("From Template")

        def context(self, ctx: Context, queryset):
            return {"bottom_note": "Custom Footer"}

    @route(path="/dxbt/item/new", name="dxbt.item.create")
    class DefaultCreate(CreateView):
        label = "Default Create"
        model = Item
        fields = ["code", "category", "name"]

    @route(path="/dxbt/item/{id}/edit", name="dxbt.item.update")
    class DefaultUpdate(UpdateView):
        label = "Default Update"
        model = Item
        fields = ["code", "category", "name"]

    @route(path="/dxbt/item/{id}/delete", name="dxbt.item.delete")
    class DefaultDelete(DeleteView):
        label = "Default Delete"
        model = Item
        fields = ["code"]

    @route(path="/dxbt/ordered/{id}/edit", name="dxbt.ordered.update")
    class OrderedUpdate(UpdateView):
        label = "Ordered Update"
        model = Item
        fields = ["code", "category", "name"]
        bottom_toolbar = OrderedBottomToolbar

    @route(path="/dxbt/only/new", name="dxbt.only.create")
    class CreateOnly(CreateView):
        label = "Create Only"
        model = Item
        fields = ["code", "category", "name"]

    @route(path="/dxbt/custom/{id}/edit", name="dxbt.custom.update")
    class CustomUpdate(UpdateView):
        label = "Custom Update"
        model = Item
        fields = ["code", "category", "name"]
        bottom_toolbar = CustomBottomToolbar

    @route(path="/dxbt/empty/{id}/edit", name="dxbt.empty.update")
    class EmptyUpdate(UpdateView):
        label = "Empty Update"
        model = Item
        fields = ["code", "category", "name"]
        bottom_toolbar = EmptyBottomToolbar

    @route(path="/dxbt/none/{id}/edit", name="dxbt.none.update")
    class NoneUpdate(UpdateView):
        label = "None Update"
        model = Item
        fields = ["code", "category", "name"]
        bottom_toolbar = None

    @route(path="/dxbt/tpl/{id}/edit", name="dxbt.tpl.update")
    class TemplateUpdate(UpdateView):
        label = "Template Update"
        model = Item
        fields = ["code", "category", "name"]
        bottom_toolbar = TemplateBottomToolbar

    _register_temp_app(
        monkeypatch,
        "dxbt",
        {
            "approve_item": approve_item,
            "DefaultCreate": DefaultCreate,
            "DefaultUpdate": DefaultUpdate,
            "DefaultDelete": DefaultDelete,
            "OrderedUpdate": OrderedUpdate,
            "CreateOnly": CreateOnly,
            "CustomUpdate": CustomUpdate,
            "EmptyUpdate": EmptyUpdate,
            "NoneUpdate": NoneUpdate,
            "TemplateUpdate": TemplateUpdate,
        },
    )

    (tmp_path / "templates").mkdir(exist_ok=True)
    (tmp_path / "templates" / "custom_bottom.html").write_text(
        "{{ c.save }}<span>{{ bottom_note }}</span>"
    )
    monkeypatch.chdir(tmp_path)

    cfg = Settings(SECRET_KEY="test", INSTALLED_APPS=["checksheet", "dxbt"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)

        async with t.session() as db:
            item = Item(code="BT-1", category="A", name="Sensor")
            db.add(item)
            await db.commit()
            item_id = item.id

        # Create/Update use RecordBottomToolbar inside workspace .view-main > .view-bottom
        create_res = await t.get("/dxbt/item/new")
        assert create_res.status_code == 200
        assert '<div class="view-main">' in create_res.text
        assert '<div class="view-bottom">' in create_res.text
        assert 'id="record-form"' in create_res.text
        assert 'name="intent" value="save" form="record-form"' in create_res.text
        assert 'name="intent" value="save_add" form="record-form"' in create_res.text
        assert 'name="intent" value="save_continue" form="record-form"' in create_res.text
        assert f"/dxbt/item/{item_id}/delete" not in create_res.text

        update_res = await t.get(f"/dxbt/item/{item_id}/edit")
        assert update_res.status_code == 200
        assert 'name="intent" value="save" form="record-form"' in update_res.text
        assert 'name="intent" value="save_add" form="record-form"' in update_res.text
        assert 'name="intent" value="save_continue" form="record-form"' in update_res.text
        assert f'href="/dxbt/item/{item_id}/delete"' in update_res.text

        # Composing ctx.actions inside layout() inserts Link in custom button order
        ordered_res = await t.get(f"/dxbt/ordered/{item_id}/edit")
        assert ordered_res.status_code == 200
        assert f'href="/dxbt/item/{item_id}/approve"' in ordered_res.text
        assert ordered_res.text.index("Approve Link") < ordered_res.text.index('value="save"')

        # CreateOnly has dxbt.only.create but no dxbt.only.update -> only Save and add another
        only_res = await t.get("/dxbt/only/new")
        assert only_res.status_code == 200
        assert 'name="intent" value="save_add"' in only_res.text
        assert 'name="intent" value="save_continue"' not in only_res.text

        # bottom_toolbar with layout() replaces default save buttons and handles Save intent
        custom_res = await t.get(f"/dxbt/custom/{item_id}/edit")
        assert custom_res.status_code == 200
        assert "Only Save" in custom_res.text
        assert "Publish" in custom_res.text
        assert 'value="save_add"' not in custom_res.text

        post_res = await t.post(
            f"/dxbt/custom/{item_id}/edit",
            data={"code": "BT-1", "category": "A", "name": "Sensor Updated", "intent": "publish"},
        )
        assert post_res.status_code == 303
        assert post_res.headers["location"] == f"/dxbt/custom/{item_id}/edit"
        assert saved_intents == ["BT-1"]

        # Empty or None bottom_toolbar suppresses .view-bottom and submit buttons completely
        for path in (f"/dxbt/empty/{item_id}/edit", f"/dxbt/none/{item_id}/edit"):
            empty_res = await t.get(path)
            assert empty_res.status_code == 200
            main_html = empty_res.text.split('<main id="main">', 1)[1].split("</main>", 1)[0]
            assert 'class="view-bottom"' not in main_html
            assert 'type="submit"' not in main_html

        # Template-based bottom_toolbar with context hook
        tpl_res = await t.get(f"/dxbt/tpl/{item_id}/edit")
        assert tpl_res.status_code == 200
        assert "From Template" in tpl_res.text
        assert "<span>Custom Footer</span>" in tpl_res.text
        assert 'value="save_add"' not in tpl_res.text


async def test_testing_harness_helpers(tmp_path):
    installed = []

    def extra_setup(app):
        from starlette.responses import JSONResponse

        installed.append(True)

        async def ping(request):
            return JSONResponse({"pong": True})

        app.add_route("/ping", ping, methods=["GET"])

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


class ApprovalDoc(Model):
    title: Mapped[str] = col()
    approved: Mapped[bool] = col(default=False)
    lines: Mapped[list[ApprovalLine]] = owned(back_populates="doc")


class ApprovalLine(Model):
    doc_id: Mapped[int] = fk(ApprovalDoc)
    name: Mapped[str] = col()
    note: Mapped[str] = col(default="")
    doc: Mapped[ApprovalDoc] = ref(back_populates="lines")


async def test_record_detail_button_action_and_inline_columns(monkeypatch, tmp_path):
    class ApprovalService:
        UNAPPROVED = Predicate({"approved": False})

        @staticmethod
        async def approve(ctx: Context, queryset) -> None:
            ctx.obj.approved = True

        @staticmethod
        async def ping(ctx: Context, queryset) -> None:
            ctx.toast("Pinged")

    class ApprovalToolbar(ViewNode):
        approve = Button(
            "Approve",
            when=ApprovalService.UNAPPROVED,
            onclick=ApprovalService.approve,
        )
        ping = Button("Ping", onclick=ApprovalService.ping)

    @route(path="/dxbtn/doc", name="dxbtn.doc.list")
    class DocGrid(GridView):
        model = ApprovalDoc
        fields = ["title", "approved"]

    @route(path="/dxbtn/doc/{id}/approve", name="dxbtn.doc.approve")
    class DocApprove(DetailView):
        label = "Approve doc"
        model = ApprovalDoc
        fields = ["title"]
        inlines = [
            Inline("lines", title="Single col", fields=[], readonly_fields=["name", "note"]),
            Inline("lines", title="Two cols", fields=["note"], readonly_fields=["name"]),
        ]
        bottom_toolbar = ApprovalToolbar

    _register_temp_app(
        monkeypatch,
        "dxbtn",
        {"DocGrid": DocGrid, "DocApprove": DocApprove},
        models=(ApprovalDoc, ApprovalLine),
    )

    cfg = Settings(SECRET_KEY="test-dxbtn", INSTALLED_APPS=["dxbtn"])

    async with TestApp(cfg, tmp_path=tmp_path) as t:
        user = await t.create_user("approver", superuser=True)
        await t.force_login(user)

        async with t.session() as db:
            doc1 = ApprovalDoc(title="Doc 1", lines=[ApprovalLine(name="L1", note="N1")])
            doc2 = ApprovalDoc(title="Doc 2", lines=[ApprovalLine(name="L2", note="N2")])
            db.add_all([doc1, doc2])
            await db.commit()
            id1, id2 = doc1.id, doc2.id

        page = await t.get(f"/dxbtn/doc/{id1}/approve")
        assert page.status_code == 200
        assert f'hx-post="/dxbtn/doc/{id1}/approve/_c/approve"' in page.text
        assert "data-confirm-unsaved" not in page.text
        assert 'style="--inline-columns:1fr"' in page.text
        assert 'style="--inline-columns:repeat(2, minmax(0, 1fr))"' in page.text

        # Non-mutating button does not emit obox:saved
        ping = await t.post(
            f"/dxbtn/doc/{id1}/approve/_c/ping", headers={"HX-Request": "true"}
        )
        assert ping.status_code == 204
        ping_triggers = json.loads(ping.headers["HX-Trigger"])
        assert "obox:toast" in ping_triggers
        assert "obox:saved" not in ping_triggers

        # Mutating button emits obox:saved with list redirect and locks record
        res = await t.post(
            f"/dxbtn/doc/{id1}/approve/_c/approve", headers={"HX-Request": "true"}
        )
        assert res.status_code == 204
        triggers = json.loads(res.headers["HX-Trigger"])
        assert triggers["obox:saved"] == {"redirect": "/dxbtn/doc"}

        # Locked record returns 409 on replay and hides button on GET
        assert (await t.post(f"/dxbtn/doc/{id1}/approve/_c/approve")).status_code == 409
        after_html = (await t.get(f"/dxbtn/doc/{id1}/approve")).text
        assert "_c/approve" not in after_html

        # Concurrent approve requests serialize and yield [204, 409]
        race = await asyncio.gather(
            *(t.post(f"/dxbtn/doc/{id2}/approve/_c/approve") for _ in range(2))
        )
        assert sorted(r.status_code for r in race) == [204, 409]


async def test_view_can_hooks_and_context_actions(monkeypatch, tmp_path):
    class CustomActionsToolbar(ViewNode):
        fill_btn = Button("Fill", fill=("[name=title]", "Filled"))

        def layout(self, ctx: Context):
            return Group(justify="between")[
                Group(gap="sm")[
                    self.fill_btn,
                    ctx.actions.save_next(variant="outline"),
                    ctx.actions.save_continue(variant="filled", icon="ti-device-floppy"),
                ],
                ctx.actions.delete,
            ]

    @route(path="/dxcan/doc", name="dxcan.doc.list")
    class DocGrid(GridView):
        model = ApprovalDoc
        fields = ["title", "approved"]

    @route(path="/dxcan/doc/new", name="dxcan.doc.create")
    class DocCreate(CreateView):
        model = ApprovalDoc
        fields = ["title"]

        def can_create(self, ctx: Context) -> bool:
            return ctx.params.get("deny") != "1"

    @route(path="/dxcan/doc/{id}", name="dxcan.doc.read")
    class DocRead(DetailView):
        model = ApprovalDoc
        fields = ["title", "approved"]

        def can_read(self, ctx: Context, obj: ApprovalDoc) -> bool:
            return obj.title != "Secret"

    @route(path="/dxcan/doc/{id}/edit", name="dxcan.doc.update")
    class DocUpdate(UpdateView):
        model = ApprovalDoc
        fields = ["title"]
        bottom_toolbar = CustomActionsToolbar

        def can_update(self, ctx: Context, obj: ApprovalDoc) -> bool:
            return not obj.approved and obj.title != "NotReady"

    @route(path="/dxcan/doc/{id}/delete", name="dxcan.doc.delete")
    class DocDelete(DeleteView):
        model = ApprovalDoc
        fields = ["title"]

        def can_delete(self, ctx: Context, obj: ApprovalDoc) -> bool:
            return not obj.approved

    _register_temp_app(
        monkeypatch,
        "dxcan",
        {
            "DocGrid": DocGrid,
            "DocCreate": DocCreate,
            "DocRead": DocRead,
            "DocUpdate": DocUpdate,
            "DocDelete": DocDelete,
        },
        models=(ApprovalDoc, ApprovalLine),
    )

    cfg = Settings(SECRET_KEY="test-dxcan", INSTALLED_APPS=["dxcan"])

    async with TestApp(cfg, tmp_path=tmp_path) as t:
        user = await t.create_user("admin", superuser=True)
        await t.force_login(user)

        async with t.session() as db:
            editable = ApprovalDoc(title="Open", approved=False)
            not_ready = ApprovalDoc(title="NotReady", approved=False)
            approved = ApprovalDoc(title="Done", approved=True)
            secret = ApprovalDoc(title="Secret", approved=False)
            db.add_all([editable, not_ready, approved, secret])
            await db.commit()
            id_open, id_not_ready, id_done, id_secret = (
                editable.id,
                not_ready.id,
                approved.id,
                secret.id,
            )

        # can_create gates GET and POST on CreateView
        assert (await t.get("/dxcan/doc/new?deny=1")).status_code == 403
        assert (await t.post("/dxcan/doc/new?deny=1", data={"title": "X"})).status_code == 403

        # can_read gates DetailView
        assert (await t.get(f"/dxcan/doc/{id_secret}")).status_code == 403
        assert (await t.get(f"/dxcan/doc/{id_open}")).status_code == 200

        # Editable record shows fill, save_next (outline), save_continue (filled), and delete
        open_res = await t.get(f"/dxcan/doc/{id_open}/edit")
        assert open_res.status_code == 200
        assert "Fill" in open_res.text
        assert 'value="save_next"' in open_res.text
        assert "btn-outline-primary" in open_res.text
        assert 'value="save_continue"' in open_res.text
        assert f'href="/dxcan/doc/{id_open}/delete"' in open_res.text

        # save_next intent from ctx.actions works on POST; unmounted save_add intent returns 403
        next_res = await t.post(
            f"/dxcan/doc/{id_open}/edit",
            headers={"HX-Request": "true"},
            data={"title": "Open Updated", "intent": "save_next"},
        )
        assert next_res.status_code == 204
        assert json.loads(next_res.headers["HX-Trigger"])["obox:saved"] == {
            "next_list": "/dxcan/doc"
        }
        assert (
            await t.post(
                f"/dxcan/doc/{id_open}/edit",
                data={"title": "Bad", "intent": "save_add"},
            )
        ).status_code == 403

        # can_update=False, can_delete=True -> readonly form, save/fill hidden, delete visible
        nr_res = await t.get(f"/dxcan/doc/{id_not_ready}/edit")
        assert nr_res.status_code == 200
        assert 'value="save_next"' not in nr_res.text
        assert 'value="save_continue"' not in nr_res.text
        assert "Fill" not in nr_res.text
        assert f'href="/dxcan/doc/{id_not_ready}/delete"' in nr_res.text
        assert (
            await t.post(f"/dxcan/doc/{id_not_ready}/edit", data={"title": "Blocked"})
        ).status_code == 409
        assert (await t.post(f"/dxcan/doc/{id_not_ready}/delete")).status_code == 303

        # can_update=False & can_delete=False -> both update and delete blocked and hidden
        done_res = await t.get(f"/dxcan/doc/{id_done}/edit")
        assert done_res.status_code == 200
        assert 'value="save_continue"' not in done_res.text
        assert f'href="/dxcan/doc/{id_done}/delete"' not in done_res.text
        assert (await t.post(f"/dxcan/doc/{id_done}/delete")).status_code == 409

        # Grid routes completed row to DetailView and editable row to UpdateView
        grid_res = await t.get("/dxcan/doc")
        assert f'href="/dxcan/doc/{id_open}/edit"' in grid_res.text
        assert f'href="/dxcan/doc/{id_done}"' in grid_res.text
        assert f'href="/dxcan/doc/{id_done}/edit"' not in grid_res.text


async def test_view_method_hooks_self_super_and_isolation(monkeypatch, tmp_path):
    events: list[tuple[str, object]] = []
    seen_instances: list[int] = []

    class BaseCreate(CreateView):
        model = Item
        fields = ["code", "category", "name"]

        def can_create(self, ctx: Context) -> bool:
            return ctx.params.get("block") != "1"

        async def clean(self, ctx: Context, obj: Item) -> None:
            self.tag = f"tag:{obj.code}"
            seen_instances.append(id(self))

    @route(path="/dxmeth/item/new", name="dxmeth.item.create")
    class MethodCreate(BaseCreate):
        def can_create(self, ctx: Context) -> bool:
            return super().can_create(ctx) and ctx.params.get("deny") != "1"

        async def after_create(self, ctx: Context, obj: Item) -> None:
            events.append((self.tag, obj.code))
            seen_instances.append(id(self))

    @route(path="/dxmeth/static/new", name="dxmeth.static.create")
    class StaticCreate(CreateView):
        model = Item
        fields = ["code", "category", "name"]

        @staticmethod
        def can_create(ctx: Context) -> bool:
            return ctx.params.get("deny") != "1"

    class MethodBulkForm(Form):
        def context(self, ctx: Context, rows, available):
            self.note = f"count={len(rows)}"
            return {"submit_label": f"Apply ({len(rows)})"}

        def clean(self, ctx: Context, rows, data):
            return {"bulk_tag": f"rows={len(rows)}"}

    @grid.action("Bulk", name="act", form=MethodBulkForm)
    async def apply_bulk(ctx: Context, queryset, form):
        events.append(("bulk", form.bulk_tag))

    @route(path="/dxmeth/item", name="dxmeth.item.list")
    class MethodGrid(GridView):
        model = Item
        fields = ["code", "name"]
        actions = [apply_bulk]

    _register_temp_app(
        monkeypatch,
        "dxmeth",
        {
            "MethodCreate": MethodCreate,
            "StaticCreate": StaticCreate,
            "MethodGrid": MethodGrid,
        },
    )

    cfg = Settings(SECRET_KEY="test-meth", INSTALLED_APPS=["checksheet", "dxmeth"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)

        # super() chaining works on method hooks
        assert (await t.get("/dxmeth/item/new?block=1")).status_code == 403
        assert (await t.get("/dxmeth/item/new?deny=1")).status_code == 403

        # Per-request self state flows from clean() -> after_create()
        r1 = await t.post(
            "/dxmeth/item/new",
            data={"code": "M1", "category": "A", "name": "One"},
        )
        assert r1.status_code == 303
        assert seen_instances[0] == seen_instances[1]

        r2 = await t.post(
            "/dxmeth/item/new",
            data={"code": "M2", "category": "A", "name": "Two"},
        )
        assert r2.status_code == 303
        assert seen_instances[2] == seen_instances[3]
        assert events == [("tag:M1", "M1"), ("tag:M2", "M2")]

        # @staticmethod hooks remain compatible
        assert (await t.get("/dxmeth/static/new")).status_code == 200
        assert (await t.get("/dxmeth/static/new?deny=1")).status_code == 403

        # Bulk form ViewNode supports context() and clean() as instance methods
        async with t.session() as db:
            item = await db.scalar(select(Item).where(Item.code == "M1"))
            assert item is not None
            item_id = item.id

        preview = await t.post(
            "/dxmeth/item/_a/act", data={"_ids": json.dumps([item_id])}
        )
        assert preview.status_code == 200
        assert "Apply (1)" in preview.text

        applied = await t.post(
            "/dxmeth/item/_a/act",
            data={"_apply": "1", "_ids": json.dumps([item_id]), "_all": "0"},
        )
        assert applied.status_code == 204
        assert events[-1] == ("bulk", "rows=1")

