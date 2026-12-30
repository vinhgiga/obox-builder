"""Tests for ModelConfig, auto FK relationships, ref() inference, and label resolution."""

from __future__ import annotations

import json
import sys
import warnings
from types import ModuleType

import pytest
from obox import (
    CreateView,
    DeleteView,
    DetailView,
    GridView,
    ModelConfig,
    Settings,
    UpdateView,
    route,
)
from obox.auth import User
from obox.db import Mapped, Model, Stamped, col, fk, owned, ref
from obox.query import field_label, where
from obox.testing import TestApp
from obox.ui import Button
from obox.views import resolve
from sqlalchemy import UniqueConstraint, inspect, select
from sqlalchemy.orm import configure_mappers, selectinload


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


class McParent(Model):
    model_config = ModelConfig(
        table="mc_parent",
        source="mc_parent",
        database="default",
        label="Parent Label",
        public_fields=["id", "name"],
    )
    name: Mapped[str] = col(label="Parent Name")
    children: Mapped[list[McChild]] = owned()


class McNoLabel(Model):
    model_config = ModelConfig(table="mc_no_label")
    name: Mapped[str]


class McFallback(Model):
    model_config = ModelConfig(table="mc_fallback")
    name: Mapped[str] = col(label="Fallback Name")


class McChild(Stamped, Model):
    model_config = ModelConfig(
        table="mc_child",
        label="Child Item",
        unique=[("parent_id", "code")],
    )
    __table_args__ = (UniqueConstraint("code", name="uq_mc_child_code"), {"comment": "child"})
    parent_id: Mapped[int] = fk(McParent, label="Owner Parent")
    plain_parent_id: Mapped[int | None] = fk(McNoLabel, rel=False)
    reviewer_id: Mapped[int | None] = fk(User, rel="reviewer", guarded=True, label="Reviewer")
    approver_id: Mapped[int | None] = fk(User, label="Approver")
    approver: Mapped[User | None] = ref()
    fallback_id: Mapped[int | None] = fk(McFallback)
    no_label_id: Mapped[int | None] = fk(McNoLabel)
    code: Mapped[str] = col(label="Item Code")


class McDictArgs(Model):
    model_config = ModelConfig(table="mc_dict_args", unique=[("a", "b")])
    __table_args__ = {"comment": "dict-args"}
    a: Mapped[str]
    b: Mapped[str]


class McTupleArgs(Model):
    model_config = ModelConfig(table="mc_tuple_args", unique=[("a", "b")])
    __table_args__ = (UniqueConstraint("a", name="uq_mc_tuple_a"),)
    a: Mapped[str]
    b: Mapped[str]


class McPublicSet(Model):
    model_config = ModelConfig(table="mc_public_set", public_fields={"id", "title"})
    title: Mapped[str]


class _LabeledBase(Model):
    __abstract__ = True
    model_config = ModelConfig(label="Base Label")


class McChildSub(_LabeledBase):
    model_config = ModelConfig(table="mc_child_sub")
    title: Mapped[str]


def test_model_config_metadata_and_unique_merging():
    assert McParent.__tablename__ == "mc_parent"
    assert McParent.__source__ == "mc_parent"
    assert McParent.__database__ == "default"
    assert McParent.__label__ == "Parent Label"
    assert McParent.__public_fields__ == {"id", "name"}
    assert McPublicSet.__public_fields__ == {"id", "title"}
    assert McChildSub.__label__ is None

    # unique merged with (UniqueConstraint, dict)
    child_uqs = {
        tuple(c.name for c in uq.columns)
        for uq in McChild.__table__.constraints
        if isinstance(uq, UniqueConstraint)
    }
    assert ("parent_id", "code") in child_uqs
    assert ("code",) in child_uqs
    assert McChild.__table__.comment == "child"

    # unique merged with dict-only __table_args__
    dict_uqs = {
        tuple(c.name for c in uq.columns)
        for uq in McDictArgs.__table__.constraints
        if isinstance(uq, UniqueConstraint)
    }
    assert ("a", "b") in dict_uqs
    assert McDictArgs.__table__.comment == "dict-args"

    # unique merged with tuple-only __table_args__
    tuple_uqs = {
        tuple(c.name for c in uq.columns)
        for uq in McTupleArgs.__table__.constraints
        if isinstance(uq, UniqueConstraint)
    }
    assert ("a", "b") in tuple_uqs
    assert ("a",) in tuple_uqs


def test_model_config_validation_errors():
    with pytest.raises(TypeError, match="mapping"):

        class _NotMapping(Model):
            model_config = ["bad"]  # type: ignore[assignment]

    with pytest.raises(ValueError, match="unknown keys"):

        class _UnknownKey(Model):
            model_config = {"bogus": 1}  # type: ignore[typeddict-unknown-key]

    with pytest.raises(ValueError, match="either model_config"):

        class _ConflictTable(Model):
            __tablename__ = "x"
            model_config = ModelConfig(table="y")

    with pytest.raises(ValueError, match="either model_config"):

        class _ConflictSource(Model):
            __source__ = "x"
            model_config = ModelConfig(source="y")

    with pytest.raises(ValueError, match="either model_config"):

        class _ConflictDb(Model):
            __database__ = "x"
            model_config = ModelConfig(database="y")

    with pytest.raises(ValueError, match="either model_config"):

        class _ConflictPublic(Model):
            __public_fields__ = {"id"}
            model_config = ModelConfig(public_fields=["id"])

    with pytest.raises(TypeError, match="label"):

        class _BadLabel(Model):
            model_config = ModelConfig(label=123)  # type: ignore[typeddict-item]

    with pytest.raises(TypeError, match="collection of str"):

        class _BadPublicStr(Model):
            model_config = ModelConfig(public_fields="id")

    with pytest.raises(TypeError, match="collection of str"):

        class _BadPublicItem(Model):
            model_config = ModelConfig(public_fields=[123])  # type: ignore[list-item]

    with pytest.raises(TypeError, match="sequence of field sequences"):

        class _BadUniqueStr(Model):
            model_config = ModelConfig(unique="a")

    with pytest.raises(ValueError, match="non-empty field sequences"):

        class _BadUniqueInnerStr(Model):
            model_config = ModelConfig(unique=["a"])

    with pytest.raises(ValueError, match="non-empty field sequences"):

        class _BadUniqueEmpty(Model):
            model_config = ModelConfig(unique=[()])

    with pytest.raises(ValueError, match="non-empty str names"):

        class _BadUniqueNonStr(Model):
            model_config = ModelConfig(unique=[("a", "")])


def test_auto_relationships_and_fk_validation():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        configure_mappers()
    assert [w for w in caught if "SAWarning" in w.category.__name__] == []

    rels = inspect(McChild).relationships
    assert rels["parent"].viewonly is True
    assert rels["parent"].info["guarded"] is False
    assert [c.name for c in rels["parent"].local_columns] == ["parent_id"]

    assert "plain_parent" not in rels

    assert rels["reviewer"].viewonly is True
    assert rels["reviewer"].info["guarded"] is True
    assert [c.name for c in rels["reviewer"].local_columns] == ["reviewer_id"]

    # Explicit ref() auto-infers foreign_keys alongside Stamped and stays writable
    assert rels["approver"].viewonly is False
    assert [c.name for c in rels["approver"].local_columns] == ["approver_id"]

    # Validation errors on fk()
    with pytest.raises(ValueError, match="Invalid relationship name"):
        fk(McParent, rel="not-valid")
    with pytest.raises(ValueError, match="Invalid relationship name"):
        fk(McParent, rel="_private")
    with pytest.raises(TypeError, match="bool or valid identifier"):
        fk(McParent, rel=123)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="guarded=True"):
        fk(McParent, rel=False, guarded=True)
    with pytest.raises(ValueError, match="collides"):

        class _CollideRel(Model):
            __tablename__ = "mc_collide_rel"
            existing: str = "x"
            other_id: Mapped[int] = fk(McParent, rel="existing")


def test_field_label_resolution():
    assert field_label(McChild, "code") == "Item Code"
    assert field_label(McChild, "code", {"code": "Custom Code"}) == "Custom Code"
    # Dotted display column prefers FK label
    assert field_label(McChild, "parent.name") == "Owner Parent"
    assert field_label(McChild, "approver.display_name") == "Approver"
    # Explicit view override still wins
    assert field_label(McChild, "approver.display_name", {"approver.display_name": "By"}) == "By"
    # Fallback when FK has no label: leaf column label, then target model __label__, then key
    assert field_label(McChild, "fallback.name") == "Fallback Name"
    assert field_label(McChild, "no_label.name") == "no_label.name"
    # Dotted non-display column uses leaf column label
    assert field_label(McChild, "parent.id") == "parent.id"

    class _TargetWithModelLabel(Model):
        model_config = ModelConfig(table="mc_target_lbl", label="Target Model")
        name: Mapped[str]

    class _Holder(Model):
        model_config = ModelConfig(table="mc_holder_lbl")
        target_id: Mapped[int] = fk(_TargetWithModelLabel)

    assert field_label(_Holder, "target.name") == "Target Model"


async def test_auto_rel_query_and_label_inheritance(monkeypatch, tmp_path):
    async def noop(ctx, queryset):
        return None

    @route()
    class ChildGrid(GridView):
        model = McChild
        fields = ["code", "parent.name", "approver.display_name"]
        filters = ["parent.name"]
        act = Button("Run", selection=True, onclick=noop)

    @route()
    class ChildDetail(DetailView):
        model = McChild
        readonly_fields = ["parent.name"]
        fields = ["code", "parent.name"]

    @route()
    class ChildCreate(CreateView):
        model = McChild
        fields = ["code", "parent_id"]

    @route()
    class ChildUpdate(UpdateView):
        model = McChild
        fields = ["code", "parent_id"]

    @route()
    class ChildDelete(DeleteView):
        model = McChild
        fields = ["code"]

    @route(path="/mcapp/override", name="mcapp.override")
    class ChildOverride(GridView):
        model = McChild
        label = "Custom Title"
        fields = ["code"]

    for cls in (ChildGrid, ChildDetail, ChildCreate, ChildUpdate, ChildDelete):
        [spec] = list(resolve(cls, "mcapp"))
        assert spec.title == "Child Item"
    [ov_spec] = list(resolve(ChildOverride, "mcapp"))
    assert ov_spec.title == "Custom Title"

    _register_temp_app(
        monkeypatch,
        "mcapp",
        {
            "ChildGrid": ChildGrid,
            "ChildDetail": ChildDetail,
            "ChildCreate": ChildCreate,
            "ChildUpdate": ChildUpdate,
            "ChildDelete": ChildDelete,
            "ChildOverride": ChildOverride,
        },
        models=(McParent, McNoLabel, McFallback, McChild),
    )

    cfg = Settings(SECRET_KEY="test-mc", INSTALLED_APPS=["mcapp"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)

        async with t.session() as db:
            p = McParent(name="Alpha")
            db.add(p)
            await db.flush()
            child = McChild(
                parent_id=p.id,
                approver_id=admin.id,
                code="C-1",
                created_by_id=admin.id,
            )
            db.add(child)
            await db.commit()
            child_id = child.id

        # selectinload + where() work on auto-generated relationship
        async with t.session() as db:
            stmt = (
                select(McChild)
                .where(where(McChild, {"parent": {"name": "Alpha"}}))
                .options(selectinload(McChild.parent), selectinload(McChild.approver))
            )
            loaded = await db.scalar(stmt)
            assert loaded is not None
            assert loaded.parent.name == "Alpha"
            assert loaded.approver is not None
            assert loaded.approver.id == admin.id

        # GridView renders smart labels and inherits model label
        grid_res = await t.get("/mcapp/mc_child")
        assert grid_res.status_code == 200
        assert "Child Item" in grid_res.text
        assert "Owner Parent" in grid_res.text
        assert "Approver" in grid_res.text
        assert "Alpha" in grid_res.text

        # Detail/Create/Update/Delete headings inherit model label
        for url in (
            f"/mcapp/mc_child/{child_id}",
            "/mcapp/mc_child/new",
            f"/mcapp/mc_child/{child_id}/edit",
            f"/mcapp/mc_child/{child_id}/delete",
        ):
            res = await t.get(url)
            assert res.status_code == 200
            assert "<h2>Child Item</h2>" in res.text

        # Bulk picker fallback uses model.__label__
        from obox.views import ViewNode

        class SimpleBulk(ViewNode):
            pass

        ChildGrid.act.form = SimpleBulk
        bulk_res = await t.post(
            "/mcapp/mc_child/_c/act",
            data={"_ids": json.dumps([child_id])},
        )
        assert bulk_res.status_code == 200
        assert "Child Item" in bulk_res.text
