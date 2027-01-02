"""Phase 0 security invariant tests (§2.1 and §9)."""

from __future__ import annotations

import json
import sys
import uuid
from types import ModuleType
from typing import Any

import pytest
from obox import DeleteView, DetailView, GridView, ModelService, Settings, UpdateView, route
from obox.data import Mapped, Model, ModelConfig, col, fk, rel
from obox.data import where as compile_where
from obox.testing import TestApp
from sqlalchemy import Integer, String, Uuid, select


class UuidWidget(Model):
    model_config = ModelConfig(label="UUID Widget")
    id: Mapped[uuid.UUID] = col(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = col(String(100))


class ScopedFolder(Model):
    model_config = ModelConfig(label="Scoped Folder")
    name: Mapped[str] = col(String(100))
    owner_id: Mapped[int] = col(Integer)


class ScopedDoc(Model):
    model_config = ModelConfig(label="Scoped Doc")
    title: Mapped[str] = col(String(100))
    owner_id: Mapped[int] = col(Integer)
    folder_id: Mapped[int | None] = fk(ScopedFolder, ondelete="SET NULL", nullable=True)
    folder: Mapped[ScopedFolder | None] = rel()


class ScopedFolderService(ModelService[ScopedFolder], model=ScopedFolder):
    def scope(self, user: Any) -> Any:
        if user is None or not getattr(user, "id", None):
            return select(ScopedFolder).where(ScopedFolder.id == -1)
        if getattr(user, "is_superuser", False):
            return None
        return select(ScopedFolder).where(ScopedFolder.owner_id == user.id)


class ScopedDocService(ModelService[ScopedDoc], model=ScopedDoc):
    def scope(self, user: Any) -> Any:
        if user is None or not getattr(user, "id", None):
            return select(ScopedDoc).where(ScopedDoc.id == -1)
        if getattr(user, "is_superuser", False):
            return None
        return select(ScopedDoc).where(ScopedDoc.owner_id == user.id)


def _register_scope_app(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    pkg = ModuleType(name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    pkg.__file__ = __file__
    models_mod = ModuleType(f"{name}.models")
    ScopedFolder.__module__ = f"{name}.models"
    ScopedDoc.__module__ = f"{name}.models"
    models_mod.ScopedFolder = ScopedFolder  # type: ignore[attr-defined]
    models_mod.ScopedDoc = ScopedDoc  # type: ignore[attr-defined]
    views_mod = ModuleType(f"{name}.views")

    @route()
    class DocGrid(GridView, model=ScopedDoc):
        queryset = select(ScopedDoc)
        fields = ["title"]
        filterable = ["title", "folder.name"]

    @route(path=f"/{name}/doc-custom", name=f"{name}.doc.custom_grid")
    class DocCustomGrid(GridView, model=ScopedDoc):
        fields = ["title"]

        async def get_queryset(self, ctx: Any) -> Any:
            return select(ScopedDoc)

    @route()
    class DocDetail(DetailView, model=ScopedDoc):
        queryset = select(ScopedDoc)
        fields = ["title"]

    @route()
    class DocUpdate(UpdateView, model=ScopedDoc):
        queryset = select(ScopedDoc)
        fields = ["title", "owner_id"]

    @route()
    class DocDelete(DeleteView, model=ScopedDoc):
        queryset = select(ScopedDoc)
        fields = ["title"]

    for cls in (DocGrid, DocCustomGrid, DocDetail, DocUpdate, DocDelete):
        cls.__module__ = f"{name}.views"
        setattr(views_mod, cls.__name__, cls)

    monkeypatch.setitem(sys.modules, name, pkg)
    monkeypatch.setitem(sys.modules, f"{name}.models", models_mod)
    monkeypatch.setitem(sys.modules, f"{name}.views", views_mod)


@pytest.mark.asyncio
async def test_scope_enforced_with_explicit_queryset_and_get_queryset(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_name = "scopeapp1"
    _register_scope_app(monkeypatch, app_name)
    cfg = Settings(
        DEBUG=True,
        SECRET_KEY="test-scope",
        INSTALLED_APPS=[app_name],
        DATABASES={"default": f"sqlite+aiosqlite:///{tmp_path}/scope.db"},
        ROLES={
            "member": [
                f"{app_name}.scoped_doc.view",
                f"{app_name}.scoped_doc.update",
                f"{app_name}.scoped_doc.delete",
            ]
        },
    )
    async with TestApp(cfg) as tapp:
        alice = await tapp.create_user("alice", password="Pass1234!", roles=["member"])
        bob = await tapp.create_user("bob", password="Pass1234!", roles=["member"])
        async with tapp.session() as db:
            f_alice = ScopedFolder(name="AliceSecret", owner_id=alice.id)
            f_bob = ScopedFolder(name="BobSecret", owner_id=bob.id)
            db.add_all([f_alice, f_bob])
            await db.flush()
            d_alice = ScopedDoc(title="AliceDoc", owner_id=alice.id, folder_id=f_bob.id)
            d_bob = ScopedDoc(title="BobDoc", owner_id=bob.id, folder_id=f_bob.id)
            db.add_all([d_alice, d_bob])
            await db.commit()
            bob_doc_id = d_bob.id
            alice_doc_id = d_alice.id

        await tapp.login("alice", "Pass1234!")

        # 1. Explicit queryset on GridView must still enforce ModelService.scope
        res = await tapp.get(f"/{app_name}/scoped_doc")
        assert res.status_code == 200
        assert "AliceDoc" in res.text
        assert "BobDoc" not in res.text

        # 2. Custom get_queryset() returning fresh select() must still enforce scope
        res = await tapp.get(f"/{app_name}/doc-custom")
        assert res.status_code == 200
        assert "AliceDoc" in res.text
        assert "BobDoc" not in res.text

        # 3. DetailView with explicit queryset must return 404 for out-of-scope record
        res = await tapp.get(f"/{app_name}/scoped_doc/{bob_doc_id}")
        assert res.status_code == 404

        # 4. DeleteView with explicit queryset must NOT delete out-of-scope record
        res = await tapp.post(f"/{app_name}/scoped_doc/{bob_doc_id}/delete", data={})
        assert res.status_code == 404
        async with tapp.session() as db:
            assert await db.get(ScopedDoc, bob_doc_id) is not None

        # 5. UpdateView changing owner_id out of scope must fail 403 and roll back
        res = await tapp.post(
            f"/{app_name}/scoped_doc/{alice_doc_id}/update",
            data={"title": "Stolen", "owner_id": str(bob.id)},
        )
        assert res.status_code == 403
        async with tapp.session() as db:
            reloaded = await db.get(ScopedDoc, alice_doc_id)
            assert reloaded is not None
            assert reloaded.owner_id == alice.id
            assert reloaded.title == "AliceDoc"

        # 6. Filter DSL traversing relation must not probe hidden related records
        filt = json.dumps({"folder": {"is": {"name": "BobSecret"}}})
        res = await tapp.get(f"/{app_name}/scoped_doc", params={"where": filt})
        assert res.status_code == 200
        assert "AliceDoc" not in res.text

        # 7. ctx.delete() must respect ModelService.scope
        async with tapp.context(user=alice) as ctx:
            await ctx.delete(ScopedDoc, {"id": bob_doc_id})
            await ctx.db.commit()
        async with tapp.session() as db:
            assert await db.get(ScopedDoc, bob_doc_id) is not None

        # 8. Direct Filter DSL compile_where on relation respects ModelService.scope
        async with tapp.context(user=alice) as ctx:
            cond = compile_where(ScopedDoc, {"folder": {"is": {"name": "BobSecret"}}}, ctx)
            rows = list(await ctx.db.scalars(ctx.q(ScopedDoc).where(cond)))
            assert rows == []


@pytest.mark.asyncio
async def test_uuid_primary_key_views_and_service(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UC4.2: UUID primary keys work across GridView, DetailView, UpdateView, DeleteView."""
    app_name = "uuidapp1"
    pkg = ModuleType(app_name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    pkg.__file__ = __file__
    models_mod = ModuleType(f"{app_name}.models")
    UuidWidget.__module__ = f"{app_name}.models"
    models_mod.UuidWidget = UuidWidget  # type: ignore[attr-defined]
    views_mod = ModuleType(f"{app_name}.views")

    @route()
    class WidgetGrid(GridView, model=UuidWidget):
        fields = ["name"]

    @route()
    class WidgetDetail(DetailView, model=UuidWidget):
        fields = ["name"]

    @route()
    class WidgetUpdate(UpdateView, model=UuidWidget):
        fields = ["name"]

    @route()
    class WidgetDelete(DeleteView, model=UuidWidget):
        fields = ["name"]

    for cls in (WidgetGrid, WidgetDetail, WidgetUpdate, WidgetDelete):
        cls.__module__ = f"{app_name}.views"
        setattr(views_mod, cls.__name__, cls)

    monkeypatch.setitem(sys.modules, app_name, pkg)
    monkeypatch.setitem(sys.modules, f"{app_name}.models", models_mod)
    monkeypatch.setitem(sys.modules, f"{app_name}.views", views_mod)

    cfg = Settings(
        DEBUG=True,
        SECRET_KEY="test-uuid",
        INSTALLED_APPS=[app_name],
        DATABASES={"default": f"sqlite+aiosqlite:///{tmp_path}/uuid.db"},
    )
    async with TestApp(cfg) as tapp:
        await tapp.create_user("admin", password="Pass1234!", superuser=True)
        await tapp.login("admin", "Pass1234!")
        wid = uuid.uuid4()
        async with tapp.session() as db:
            db.add(UuidWidget(id=wid, name="Alpha"))
            await db.commit()

        assert (await tapp.get(f"/{app_name}/uuid_widget")).status_code == 200
        det = await tapp.get(f"/{app_name}/uuid_widget/{wid}")
        assert det.status_code == 200
        assert "Alpha" in det.text
        upd = await tapp.post(f"/{app_name}/uuid_widget/{wid}/update", data={"name": "Beta"})
        assert upd.status_code == 303
        det2 = await tapp.get(f"/{app_name}/uuid_widget/{wid}")
        assert "Beta" in det2.text
        # Invalid UUID returns 404 (not 500)
        assert (await tapp.get(f"/{app_name}/uuid_widget/not-a-uuid")).status_code == 404
        # Delete works
        dl = await tapp.post(f"/{app_name}/uuid_widget/{wid}/delete", data={})
        assert dl.status_code == 303
        assert (await tapp.get(f"/{app_name}/uuid_widget/{wid}")).status_code == 404


class PolicyItem(Model):
    model_config = ModelConfig(label="Policy Item", history=True, comments=True)
    name: Mapped[str] = col(String(100))


@pytest.mark.asyncio
async def test_phase6_requirements_background_paginator_policies_and_cache(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers §2.2: paginator_class, background_over, comment/history policy, cache_ttl."""
    from obox import AnalyticsView, FieldType, grid, register_type
    from obox import ui as c
    from obox.contrib.comments import Comment, add_comment
    from obox.contrib.tasks import TaskRecord
    from obox.data.history import HistoryEntry, record_history

    paginator_calls: list[int] = []

    class CustomPaginator:
        def __init__(self, size: int) -> None:
            self.size = size

        async def paginate(
            self, ctx: Any, stmt: Any, *, page: int = 1, cursor: str | None = None
        ) -> tuple[list[Any], bool]:
            paginator_calls.append(page)
            rows = list(await ctx.db.execute(stmt.limit(self.size + 1)))
            return rows[: self.size], len(rows) > self.size

    app_name = "p6app1"
    pkg = ModuleType(app_name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    pkg.__file__ = __file__
    models_mod = ModuleType(f"{app_name}.models")
    PolicyItem.__module__ = f"{app_name}.models"
    models_mod.PolicyItem = PolicyItem  # type: ignore[attr-defined]
    views_mod = ModuleType(f"{app_name}.views")

    @route()
    class PolicyGrid(GridView, model=PolicyItem):
        fields = ["name"]
        paginate_by = 2
        paginator_class = CustomPaginator

        @grid.action("Bulk Touch", background_over=1)
        async def touch(self, selection: Any) -> None:
            for item in await selection.records():
                item.name = item.name + "!"

    @route()
    class PolicyDelete(DeleteView, model=PolicyItem):
        fields = ["name"]
        comment_policy = "purge"
        history_policy = "purge"

    @route()
    class PolicyAnalytics(AnalyticsView):
        cache_ttl = 60
        total = c.Stat(title="Total Items", data=PolicyItem, lazy=False)

    for cls in (PolicyGrid, PolicyDelete, PolicyAnalytics):
        cls.__module__ = f"{app_name}.views"
        setattr(views_mod, cls.__name__, cls)

    monkeypatch.setitem(sys.modules, app_name, pkg)
    monkeypatch.setitem(sys.modules, f"{app_name}.models", models_mod)
    monkeypatch.setitem(sys.modules, f"{app_name}.views", views_mod)

    cfg = Settings(
        DEBUG=True,
        SECRET_KEY="test-p6",
        INSTALLED_APPS=[app_name],
        DATABASES={"default": f"sqlite+aiosqlite:///{tmp_path}/p6.db"},
    )
    async with TestApp(cfg) as tapp:
        admin = await tapp.create_user("admin", password="Pass1234!", superuser=True)
        await tapp.login("admin", "Pass1234!")
        async with tapp.session() as db:
            p1, p2 = PolicyItem(name="One"), PolicyItem(name="Two")
            db.add_all([p1, p2])
            await db.commit()
            id1, id2 = p1.id, p2.id

        # 1. Custom paginator_class invoked on GridView (UC17.1)
        res = await tapp.get(f"/{app_name}/policy_item")
        assert res.status_code == 200
        assert paginator_calls == [1]

        # 2. background_over=1 enqueues TaskRecord when 2 rows selected (UC17.17)
        bg = await tapp.post(
            f"/{app_name}/policy_item/_a/touch",
            data={"_ids": json.dumps([id1, id2])},
        )
        assert bg.status_code == 202
        assert "X-Obox-Task-Id" in bg.headers
        async with tapp.session() as db:
            trec = await db.scalar(
                select(TaskRecord).where(TaskRecord.task_id == bg.headers["X-Obox-Task-Id"])
            )
            assert trec is not None
            assert trec.name == "obox.bulk_action"

        # 3. cache_ttl caches AnalyticsView Stat widget result (§23)
        a1 = await tapp.get(f"/{app_name}/policy_analytics/analytics/_c/total")
        assert a1.status_code == 200
        assert ">2<" in a1.text
        async with tapp.session() as db:
            db.add(PolicyItem(name="Three"))
            await db.commit()
        a2 = await tapp.get(f"/{app_name}/policy_analytics/analytics/_c/total")
        assert a2.status_code == 200
        assert ">2<" in a2.text  # served from cache!

        # 4. comment_policy="purge" and history_policy="purge" on DeleteView (UC20.6)
        async with tapp.context(user=admin) as ctx:
            await add_comment(ctx, PolicyItem, id1, "Hello comment")
            item1 = await ctx.db.get(PolicyItem, id1)
            assert item1 is not None
            await record_history(ctx, item1, "create", old_values={}, new_values={"name": "One"})
            await ctx.db.commit()
        dl = await tapp.post(f"/{app_name}/policy_item/{id1}/delete", data={})
        assert dl.status_code == 303
        async with tapp.session() as db:
            assert (
                await db.scalar(
                    select(Comment).where(
                        Comment.table_name == PolicyItem.__tablename__,
                        Comment.record_id == str(id1),
                    )
                )
                is None
            )
            assert (
                await db.scalar(
                    select(HistoryEntry).where(
                        HistoryEntry.table_name == PolicyItem.__tablename__,
                        HistoryEntry.record_id == str(id1),
                    )
                )
                is None
            )

        # 5. DataSource + register_type public API (§5.2, §6)
        class CustomCode(str):
            pass

        register_type(
            CustomCode,
            FieldType(
                parse=lambda v, _: CustomCode(str(v).upper()),
                load=lambda v, _: CustomCode(str(v).upper()),
                format=lambda v, _: str(v),
            ),
        )
        async with tapp.context(user=admin) as ctx:
            ds = ctx.source(PolicyItem, allowed=["name"]).filter({"name": "Two"})
            found = await ds.get_or_404(id2)
            assert found.name == "Two"
