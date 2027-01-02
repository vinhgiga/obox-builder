"""Tests for TreeSelect component, grouped tree rendering, and multi-select fan-out create."""

from __future__ import annotations

import json
import sys
from types import ModuleType

import obox
import pytest
from obox import (
    Context,
    CreateView,
    DetailView,
    Form,
    GridView,
    ModelService,
    Settings,
    UpdateView,
    ValidationError,
    View,
    grid,
    route,
)
from obox.contrib.attachments import attachments
from obox.data import Mapped, Model, col, fk, owned, ref
from obox.testing import TestApp
from obox.ui import Inline, MultiSelect, Select, Stack, TreeSelect
from sqlalchemy import select


class TsKit(Model):
    __tablename__ = "ts_kit"
    category: Mapped[str] = col(label="Category")
    location: Mapped[str] = col(label="Location")
    code: Mapped[str] = col(unique=True, label="Code")
    active: Mapped[bool] = col(default=True, label="Active")

    def __str__(self) -> str:
        return self.code


class TsSchedule(Model):
    __tablename__ = "ts_schedule"
    kit_id: Mapped[int] = fk(TsKit, label="Equipment")
    title: Mapped[str] = col(label="Title")
    kit: Mapped[TsKit] = ref()


class TsChild(Model):
    __tablename__ = "ts_child"
    parent_id: Mapped[int] = fk(TsSchedule, ondelete="CASCADE")
    name: Mapped[str] = col(label="Name")
    parent: Mapped[TsSchedule] = ref()


class TsParentWithInline(Model):
    __tablename__ = "ts_parent_inline"
    kit_id: Mapped[int] = fk(TsKit, label="Equipment")
    items: Mapped[list[TsInlineItem]] = owned(back_populates="parent")


class TsInlineItem(Model):
    __tablename__ = "ts_inline_item"
    parent_id: Mapped[int] = fk(TsParentWithInline, ondelete="CASCADE")
    name: Mapped[str] = col(label="Name")
    parent: Mapped[TsParentWithInline] = ref(back_populates="items")


class TsDocWithFiles(Model):
    __tablename__ = "ts_doc_files"
    kit_id: Mapped[int] = fk(TsKit, label="Equipment")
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


async def test_tree_select_crud_fanout_create_and_lifecycle(monkeypatch, tmp_path):
    before_seen: list[int] = []
    after_seen: list[tuple[int, int]] = []
    fail_on_kit: list[int] = []

    async def _before_create(ctx: Context, obj: TsSchedule) -> None:
        if obj.kit_id in fail_on_kit:
            raise ValidationError("Blocked kit", field="kit_id")
        before_seen.append(obj.kit_id)

    async def _after_create(ctx: Context, obj: TsSchedule) -> None:
        after_seen.append((obj.id, obj.kit_id))

    @route()
    class ScheduleGrid(GridView):
        label = "Schedules"
        model = TsSchedule
        fields = ["kit.code", "title"]

    class ScheduleFormBase:
        label = "Schedules"
        model = TsSchedule
        fields = ["kit_id", "title"]
        form_overrides = {
            "kit_id": TreeSelect(
                group_by="category",
                text="code",
                where={"active": True},
            )
        }

    @route()
    class ScheduleDetail(ScheduleFormBase, DetailView):
        pass

    class TsScheduleService(ModelService[TsSchedule], model=TsSchedule):
        async def before_create(self, obj: TsSchedule, data: dict) -> None:
            await _before_create(self._get_ctx(), obj)

        async def after_create(self, obj: TsSchedule) -> None:
            await _after_create(self._get_ctx(), obj)

    @route()
    class ScheduleCreate(ScheduleFormBase, CreateView):
        pass

    @route()
    class ScheduleUpdate(ScheduleFormBase, UpdateView):
        pass

    @route(path="/tsapp/nested/new", name="tsapp.nested.create")
    class NestedTreeCreate(CreateView):
        label = "Nested"
        model = TsSchedule
        fields = ["kit_id", "title"]
        form_overrides = {
            "kit_id": TreeSelect(group_by=["category", "location"], text="code")
        }

    _register_temp_app(
        monkeypatch,
        "tsapp",
        {
            "ScheduleGrid": ScheduleGrid,
            "ScheduleDetail": ScheduleDetail,
            "ScheduleCreate": ScheduleCreate,
            "ScheduleUpdate": ScheduleUpdate,
            "NestedTreeCreate": NestedTreeCreate,
        },
        models=(TsKit, TsSchedule),
    )

    cfg = Settings(SECRET_KEY="test", INSTALLED_APPS=["tsapp"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)

        async with t.session() as db:
            k1 = TsKit(category="Fire", location="Floor 1", code="FE-02", active=True)
            k2 = TsKit(category="Fire", location="Floor 2", code="FE-01", active=True)
            k3 = TsKit(category="Electrical", location="Floor 1", code="EL-01", active=True)
            k4 = TsKit(category="Fire", location="Floor 1", code="FE-INACTIVE", active=False)
            db.add_all([k1, k2, k3, k4])
            await db.commit()
            id1, id2, id3, id4 = k1.id, k2.id, k3.id, k4.id

        # GET /create renders tree grouped by category > code, respects where=, shows search
        page = await t.get(f"/tsapp/ts_schedule/create?initial.kit_id={id1}&initial.kit_id={id3}")
        assert page.status_code == 200
        assert '<obox-picker data-field="kit_id">' in page.text
        assert '<ul class="obox-picker-tree">' in page.text
        assert 'type="search"' in page.text
        assert "data-picker-branch" in page.text
        assert "data-picker-group" in page.text
        assert "FE-INACTIVE" not in page.text
        # Ordered by category > code: Electrical (EL-01) before Fire (FE-01 before FE-02)
        assert page.text.index("Electrical") < page.text.index("Fire")
        assert page.text.index("FE-01") < page.text.index("FE-02")
        # Initial values pre-checked
        assert f'value="{id1}" checked' in page.text
        assert f'value="{id3}" checked' in page.text
        assert f'value="{id2}" checked' not in page.text

        # Multi-level group_by=["category", "location"] renders nested branches
        nested = await t.get("/tsapp/nested/new")
        assert nested.status_code == 200
        assert "Floor 1" in nested.text
        assert "Floor 2" in nested.text
        assert "FE-INACTIVE" in nested.text

        # Missing required selection -> 422 with field error
        missing = await t.post(
            "/tsapp/ts_schedule/create",
            data={"title": "Weekly"},
            headers={"HX-Request": "true"},
        )
        assert missing.status_code == 422
        assert 'data-field-error="kit_id"' in missing.text

        # Inactive / filtered-out kit or nonexistent kit -> 422
        for bad_ids in ([str(id4)], [str(id1), "99999"], ["not-an-int"]):
            bad = await t.post(
                "/tsapp/ts_schedule/create",
                data={"kit_id": bad_ids, "title": "Weekly"},
                headers={"HX-Request": "true"},
            )
            assert bad.status_code == 422
            assert 'data-field-error="kit_id"' in bad.text

        # Atomic rollback when second item fails before_create
        fail_on_kit.append(id2)
        failed = await t.post(
            "/tsapp/ts_schedule/create",
            data={"kit_id": [str(id1), str(id2)], "title": "Rollback"},
            headers={"HX-Request": "true"},
        )
        fail_on_kit.clear()
        assert failed.status_code == 422
        assert "Blocked kit" in failed.text
        async with t.session() as db:
            assert list(await db.scalars(select(TsSchedule))) == []
        before_seen.clear()
        after_seen.clear()

        # Submitting multiple kits (with duplicate) creates N deduplicated schedules
        created = await t.post(
            "/tsapp/ts_schedule/create",
            data={"kit_id": [str(id1), str(id3), str(id1)], "title": "Monthly"},
        )
        assert created.status_code == 303
        assert created.headers["location"] == "/tsapp/ts_schedule"
        assert before_seen == [id1, id3]
        assert [kit_id for _, kit_id in after_seen] == [id1, id3]
        async with t.session() as db:
            schedules = list(await db.scalars(select(TsSchedule).order_by(TsSchedule.id)))
            assert [(s.kit_id, s.title) for s in schedules] == [(id1, "Monthly"), (id3, "Monthly")]
            first_schedule_id = schedules[0].id

        # save_add redirects to /create; save_continue with N>1 redirects to list
        add_more = await t.post(
            "/tsapp/ts_schedule/create",
            data={"kit_id": [str(id1), str(id2)], "title": "Again", "intent": "save_add"},
        )
        assert add_more.status_code == 303
        assert add_more.headers["location"] == "/tsapp/ts_schedule/create"

        multi_edit = await t.post(
            "/tsapp/ts_schedule/create",
            data={"kit_id": [str(id1), str(id2)], "title": "MultiEdit", "intent": "save_continue"},
        )
        assert multi_edit.status_code == 303
        assert multi_edit.headers["location"] == "/tsapp/ts_schedule"

        # Single selection with intent="save_continue" still opens the created record's update page
        single_edit = await t.post(
            "/tsapp/ts_schedule/create",
            data={"kit_id": [str(id2)], "title": "SingleEdit", "intent": "save_continue"},
        )
        assert single_edit.status_code == 303
        assert single_edit.headers["location"].endswith("/update")

        # Read and Update actions remain single-FK
        read_res = await t.get(f"/tsapp/ts_schedule/{first_schedule_id}")
        assert read_res.status_code == 200
        assert "FE-02" in read_res.text

        edit_res = await t.get(f"/tsapp/ts_schedule/{first_schedule_id}/update")
        assert edit_res.status_code == 200
        assert '<select id="input-kit_id"' in edit_res.text
        assert "FE-INACTIVE" not in edit_res.text


async def test_tree_select_standalone_page_custom_nodes_and_bulk(monkeypatch, tmp_path):
    captured: list[list[int]] = []

    async def dynamic_nodes(ctx: Context, queryset):
        return [
            {
                "label": "Custom Group",
                "children": [{"value": "10", "label": "Node Ten"}],
            }
        ]

    class BulkTreeForm(Form):
        targets = TreeSelect("Targets", data=TsKit, group_by="category", text="code")

        def layout(self, ctx: Context):
            return Stack(gap="sm")[self.targets]

    @grid.action("Run", name="run_bulk", form=BulkTreeForm, submit_label="Apply")
    async def apply_bulk(selection, form) -> None:
        captured.append(list(form.targets))

    @route(path="/tspage/search", name="tspage.search")
    class SearchView(View):
        label = "Search"
        kits = TreeSelect("Kits", data=TsKit, group_by="category", text="code")
        custom = TreeSelect("Custom", nodes=dynamic_nodes)

    @route()
    class KitGrid(GridView):
        label = "Kits"
        model = TsKit
        fields = ["code", "category"]
        actions = [apply_bulk]

    @route(path="/tspage/multi/new", name="tspage.multi.create")
    class FlatMultiCreate(CreateView):
        label = "Flat"
        model = TsSchedule
        fields = ["kit_id", "title"]
        form_overrides = {"kit_id": MultiSelect(text="code")}

    _register_temp_app(
        monkeypatch,
        "tspage",
        {
            "SearchView": SearchView,
            "KitGrid": KitGrid,
            "FlatMultiCreate": FlatMultiCreate,
        },
        models=(TsKit, TsSchedule),
    )

    cfg = Settings(SECRET_KEY="test", INSTALLED_APPS=["tspage"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)

        async with t.session() as db:
            k1 = TsKit(category="HVAC", location="Roof", code="AC-01", active=True)
            k2 = TsKit(category="HVAC", location="Roof", code="AC-02", active=True)
            db.add_all([k1, k2])
            await db.commit()
            id1, id2 = k1.id, k2.id

        # Standalone Page renders both model-driven TreeSelect and custom callable nodes
        page = await t.get("/tspage/search")
        assert page.status_code == 200
        assert "HVAC" in page.text
        assert "AC-01" in page.text
        assert "Custom Group" in page.text
        assert "Node Ten" in page.text

        # Bulk modal with TreeSelect validates and coerces IDs
        bulk_url = "/tspage/ts_kit/_a/run_bulk"
        modal = await t.post(bulk_url, data={"_ids": json.dumps([id1])})
        assert modal.status_code == 200
        assert '<ul class="obox-picker-tree">' in modal.text

        bad_bulk = await t.post(
            bulk_url,
            data={"_apply": "1", "_ids": json.dumps([id1]), "_all": "0", "targets": ["999"]},
        )
        assert bad_bulk.status_code == 422

        ok_bulk = await t.post(
            bulk_url,
            data={
                "_apply": "1",
                "_ids": json.dumps([id1]),
                "_all": "0",
                "targets": [str(id1), str(id2)],
            },
        )
        assert ok_bulk.status_code == 204
        assert captured == [[id1, id2]]

        # Flat MultiSelect override also creates N records
        flat_page = await t.get("/tspage/multi/new")
        assert flat_page.status_code == 200
        assert '<obox-picker data-field="kit_id">' in flat_page.text
        assert "obox-picker-tree" not in flat_page.text

        flat_post = await t.post(
            "/tspage/multi/new",
            data={"kit_id": [str(id1), str(id2)], "title": "Flat"},
        )
        assert flat_post.status_code == 200
        async with t.session() as db:
            assert len(list(await db.scalars(select(TsSchedule)))) == 2


def test_tree_select_startup_validation(monkeypatch):
    def check_invalid(view_cls, models=(TsKit, TsSchedule)):
        _register_temp_app(monkeypatch, "tsbad", {"Bad": view_cls}, models=models)
        obox.create_app(Settings(SECRET_KEY="test", INSTALLED_APPS=["tsbad"]))

    @route()
    class BadGroupBy(CreateView):
        model = TsSchedule
        fields = ["kit_id", "title"]
        form_overrides = {"kit_id": TreeSelect(group_by="nonexistent")}

    with pytest.raises(ValueError, match="Unknown field"):
        check_invalid(BadGroupBy)

    @route()
    class MultiOnScalar(CreateView):
        model = TsSchedule
        fields = ["kit_id", "title"]
        form_overrides = {"title": MultiSelect()}

    with pytest.raises(ValueError, match="foreign key or choice column"):
        check_invalid(MultiOnScalar)

    @route()
    class MultiWithInline(CreateView):
        model = TsParentWithInline
        fields = ["kit_id"]
        inlines = [Inline("items", title="Items", fields=["name"])]
        form_overrides = {"kit_id": TreeSelect(group_by="category")}

    with pytest.raises(ValueError, match="cannot be combined with inlines or attachments"):
        check_invalid(MultiWithInline, models=(TsKit, TsParentWithInline, TsInlineItem))

    @route()
    class MultiWithAttachments(CreateView):
        model = TsDocWithFiles
        fields = ["kit_id", "files"]
        form_overrides = {"kit_id": TreeSelect(group_by="category")}

    with pytest.raises(ValueError, match="cannot be combined with inlines or attachments"):
        check_invalid(MultiWithAttachments, models=(TsKit, TsDocWithFiles))

    @route()
    class BadSelectWhere(CreateView):
        model = TsSchedule
        fields = ["kit_id", "title"]
        form_overrides = {"kit_id": Select(where={"nope": 1})}

    with pytest.raises(ValueError, match="Unknown filter field"):
        check_invalid(BadSelectWhere)
