"""Comprehensive tests for docs/requirements.md feature sections (§13-§31)."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import ModuleType
from typing import Any

import obox
import openpyxl
import pytest
from fastapi import Depends, FastAPI
from obox import (
    AnalyticsView,
    CalendarView,
    CharField,
    Context,
    CrudView,
    DeleteView,
    DetailView,
    Form,
    FormError,
    GridView,
    ImportView,
    InlineFormSet,
    IntegerField,
    ModelForm,
    Settings,
    UpdateView,
    crud,
    grid,
    route,
    task,
)
from obox import ui as c
from obox.contrib.attachments import attachment
from obox.contrib.auth import AuthAuditLog
from obox.contrib.comments import (
    Notification,
    extract_mentions,
)
from obox.contrib.tasks import (
    CronExpression,
    PeriodicTaskRecord,
    TaskRecord,
    TaskScheduler,
    TaskState,
    TaskWorker,
    reclaim_stale_tasks,
)
from obox.data import Count, Mapped, Model, ModelConfig, SoftDeleteMixin, Sum, col, fk, rel
from obox.data.history import HistoryEntry
from obox.ext.fastapi import CurrentContext, require
from obox.infra.excel import export_xlsx, neutralize_formula
from obox.infra.mail import MemoryEmailBackend
from obox.testing import TestApp
from obox.ui import render_partials
from sqlalchemy import Numeric, String, select


class ReqCategory(Model):
    model_config = ModelConfig(label="Req Category")
    name: Mapped[str] = col(String(100), unique=True)


class ReqProduct(SoftDeleteMixin, Model):
    model_config = ModelConfig(
        label="Req Product",
        history=True,
        history_exclude=["secret_note"],
        comments=True,
    )
    code: Mapped[str] = col(String(50), unique=True)
    name: Mapped[str] = col(String(150))
    category_id: Mapped[int] = fk(ReqCategory, ondelete="RESTRICT")
    category: Mapped[ReqCategory] = rel()
    price: Mapped[Decimal] = col(Numeric(12, 2), default=Decimal("0.00"))
    secret_note: Mapped[str | None] = col(String(200))
    start_date: Mapped[date | None] = col()
    end_date: Mapped[date | None] = col()
    docs = attachment(accept=["txt", "pdf"], max_size="2MB", max_count=3)


class ReqProductForm(ModelForm, model=ReqProduct):
    fields = ["code", "name", "category_id", "price"]
    readonly_fields = ["code"]

    async def clean_name(self, value: str) -> str:
        cleaned = value.strip()
        if cleaned.lower() == "forbidden":
            raise FormError("Name is forbidden", field="name")
        return cleaned

    async def clean(self) -> dict[str, Any]:
        if self.cleaned_data.get("price", Decimal(0)) < 0:
            raise FormError("Price must be non-negative", field="price")
        return self.cleaned_data


class StandaloneContactForm(Form):
    name = CharField(label="Name", required=True, max_length=50)
    age = IntegerField(label="Age", min_value=1, max_value=150)

    async def clean_name(self, value: str) -> str:
        return value.strip()


def _register_app(monkeypatch: pytest.MonkeyPatch, name: str, views_map: dict[str, Any]) -> None:
    pkg = ModuleType(name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    pkg.__file__ = __file__
    models_mod = ModuleType(f"{name}.models")
    for model_cls in (ReqCategory, ReqProduct):
        monkeypatch.setattr(model_cls, "__module__", models_mod.__name__)
        setattr(models_mod, model_cls.__name__, model_cls)
    views_mod = ModuleType(f"{name}.views")
    for attr, obj in views_map.items():
        if hasattr(obj, "__module__"):
            obj.__module__ = views_mod.__name__
        setattr(views_mod, attr, obj)
    monkeypatch.setitem(sys.modules, name, pkg)
    monkeypatch.setitem(sys.modules, models_mod.__name__, models_mod)
    monkeypatch.setitem(sys.modules, views_mod.__name__, views_mod)


async def test_forms_modelform_readonly_and_inline_formset(tmp_path):
    """Covers §13: standalone Form, ModelForm, async clean, readonly enforcement, InlineFormSet."""
    f = StandaloneContactForm({"name": "  Vinh  ", "age": "28"})
    assert await f.is_valid()
    assert f.cleaned_data == {"name": "Vinh", "age": 28}

    bad = StandaloneContactForm({"name": "Vinh", "age": "999"})
    assert not await bad.is_valid()
    assert "age" in bad.errors
    assert bad.value_for("name") == "Vinh"

    # ModelForm with server-enforced readonly field + async clean
    cfg = Settings(DEBUG=True, SECRET_KEY="test-forms", INSTALLED_APPS=["obox.auth"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        async with t.reg.database.engines["default"].begin() as conn:
            await conn.run_sync(ReqCategory.__table__.create, checkfirst=True)
            await conn.run_sync(ReqProduct.__table__.create, checkfirst=True)
        async with t.session() as db:
            cat = ReqCategory(name="Tools")
            db.add(cat)
            await db.commit()
            cat_id = cat.id

        async with obox.context(reg=t.reg) as ctx:
            mf = ReqProductForm(
                {
                    "code": "TAMPERED",
                    "name": "  Drill  ",
                    "category_id": str(cat_id),
                    "price": "50",
                },
                initial={"code": "ORIG-1"},
                ctx=ctx,
            )
            assert await mf.is_valid()
            # Server enforces readonly field -> tampered value ignored!
            assert mf.cleaned_data["code"] == "ORIG-1"
            assert mf.cleaned_data["name"] == "Drill"

            bad_mf = ReqProductForm(
                {"code": "X", "name": "forbidden", "category_id": str(cat_id), "price": "10"},
                initial={"code": "ORIG-1"},
                ctx=ctx,
            )
            assert not await bad_mf.is_valid()
            assert "name" in bad_mf.errors

            # InlineFormSet bound to parent model relation (UC13.8)
            cat_obj = await ctx.db.get(ReqCategory, cat_id)
            assert cat_obj is not None
            fs = InlineFormSet(
                ReqProductForm,
                relation="products",
                parent=cat_obj,
                data={
                    "products-new-0-id": "",
                    "products-new-0-code": "P10",
                    "products-new-0-name": "Wrench",
                    "products-new-0-category_id": str(cat_id),
                    "products-new-0-price": "12.50",
                },
                ctx=ctx,
            )
            assert await fs.is_valid()
            assert len(fs.forms) == 1


async def test_grid_annotate_display_actions_keyset_prefs_export_import_crud(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    """Covers §16-§23: GridPage, ImportPage, @crud, DetailPage, DeletePage, Calendar, Analytics."""
    row_action_hits: list[int] = []
    bulk_selection_ids: list[int] = []

    @route(path="/reqapp/product", name="reqapp.product.grid")
    class ProductGrid(GridView):
        model = ReqProduct
        fields = ["code", "name", "price", "double_price", "tag"]
        filterable = ["category_id", "code", "name"]
        search = ["code", "name"]
        ordering = ["code"]
        grouping = ["category_id"]
        group_summary = {"price": ["sum", "count"]}
        paginate_by = 2

        @grid.annotate(label="Double Price")
        def double_price(self):
            return ReqProduct.price * 2

        @grid.display(label="Tag")
        def tag(self, obj: ReqProduct) -> str:
            return f"[{obj.code}]"

        @grid.action("Mark Reviewed")
        async def mark_reviewed(self, selection):
            bulk_selection_ids.extend(obj.id for obj in await selection.records())

        @grid.row_action("Bump Price", confirm="Bump?")
        async def bump_price(self, ctx: Context, obj: ReqProduct):
            obj.price = obj.price + Decimal("1.00")
            row_action_hits.append(obj.id)

    @route(path="/reqapp/product/import", name="reqapp.product.import")
    class ProductImport(ImportView):
        model = ReqProduct
        fields = ["code", "name", "category_id", "price"]
        key = ["code"]

    @crud(path="/reqapp/cat")
    class CategoryCrud(CrudView):
        model = ReqCategory
        fields = ["name"]
        exclude_views = ["delete"]

    @route(path="/reqapp/product/{id}", name="reqapp.product.detail")
    class ProductDetail(DetailView):
        model = ReqProduct
        fields = ["code", "name", "price", "category_id"]

    @route(path="/reqapp/product/{id}/update", name="reqapp.product.update")
    class ProductUpdate(UpdateView):
        model = ReqProduct
        fields = ["code", "name", "price", "category_id"]

    @route(path="/reqapp/product/{id}/delete", name="reqapp.product.delete")
    class ProductDelete(DeleteView):
        model = ReqProduct
        fields = ["code", "name"]

    @route(path="/reqapp/cat/{id}/delete", name="reqapp.cat.delete_explicit")
    class CategoryDelete(DeleteView):
        model = ReqCategory
        fields = ["name"]

    @route(path="/reqapp/calendar", name="reqapp.product.calendar")
    class ProductCalendar(CalendarView):
        model = ReqProduct
        date_field = "start_date"
        end_field = "end_date"
        fields = ["code", "name"]

    @route(path="/reqapp/analytics", name="reqapp.product.analytics")
    class ProductAnalytics(AnalyticsView):
        chart = c.DonutChart(title="By Category", data=ReqProduct, x="category_id", y=Count())
        pivot = c.PivotTable(
            title="Price Matrix",
            data=ReqProduct,
            rows=["category_id"],
            cols=["code"],
            measures={"total": Sum("price")},
        )
        stat = c.Stat(title="Total", data=ReqProduct, prefix="$")
        notice = c.Alert("Info", title="Notice")

        def layout(self, ctx: Context):
            return c.Stack(gap="md")[
                c.Flex(gap="sm")[self.stat, self.notice],
                c.Divider(label="Charts"),
                self.chart,
                self.pivot,
            ]

    _register_app(
        monkeypatch,
        "reqapp",
        {
            "ProductGrid": ProductGrid,
            "ProductImport": ProductImport,
            "CategoryCrud": CategoryCrud,
            "ProductDetail": ProductDetail,
            "ProductUpdate": ProductUpdate,
            "ProductDelete": ProductDelete,
            "CategoryDelete": CategoryDelete,
            "ProductCalendar": ProductCalendar,
            "ProductAnalytics": ProductAnalytics,
        },
    )

    cfg = Settings(
        DEBUG=True,
        SECRET_KEY="test-req-features",
        INSTALLED_APPS=["obox.auth", "obox.files", "reqapp"],
    )
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        async with t.reg.database.engines["default"].begin() as conn:
            await conn.run_sync(ReqCategory.__table__.create, checkfirst=True)
            await conn.run_sync(ReqProduct.__table__.create, checkfirst=True)
        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)

        async with t.session() as db:
            cat = ReqCategory(name="Hardware")
            db.add(cat)
            await db.flush()
            p1 = ReqProduct(
                code="P1",
                name="=SUM(A1:A2)",
                category_id=cat.id,
                price=Decimal("10.00"),
                start_date=date(2026, 5, 10),
                end_date=date(2026, 5, 12),
            )
            p2 = ReqProduct(
                code="P2",
                name="Bolt",
                category_id=cat.id,
                price=Decimal("20.00"),
                start_date=date(2026, 5, 10),
            )
            p3 = ReqProduct(
                code="P3",
                name="Nut",
                category_id=cat.id,
                price=Decimal("30.00"),
                start_date=None,  # Undated -> appears in calendar side panel!
            )
            db.add_all([p1, p2, p3])
            await db.commit()
            cat_id, p1_id, p3_id = cat.id, p1.id, p3.id

        # 1. @crud() generated grid/create/detail/update and excluded delete
        assert (await t.get("/reqapp/cat")).status_code == 200
        assert (await t.get("/reqapp/cat/create")).status_code == 200
        assert (await t.get(f"/reqapp/cat/{cat_id}")).status_code == 200
        assert (await t.get(f"/reqapp/cat/{cat_id}/update")).status_code == 200

        # 2. GridPage: annotate + display + group_summary + keyset cursor + last_group dedup
        g1 = await t.get("/reqapp/product")
        assert g1.status_code == 200
        assert "[P1]" in g1.text
        assert "20" in g1.text  # double_price of 10.00
        assert "data-next-cursor=" in g1.text
        import re

        next_match = re.search(r'data-next-cursor="([^"]+)"', g1.text)
        assert next_match is not None
        next_url = next_match[1].replace("&amp;", "&")
        g2 = await t.get(next_url, headers={"HX-Request": "true"})
        assert g2.status_code == 200
        assert "[P3]" in g2.text
        # Group header for same category MUST NOT repeat on page 2!
        assert 'data-level="0"' not in g2.text

        # 3. @grid.action with Selection + @grid.row_action
        act_res = await t.post(
            "/reqapp/product/_a/mark_reviewed",
            data={"_ids": json.dumps([p1_id])},
        )
        assert act_res.status_code == 204
        assert bulk_selection_ids == [p1_id]

        ra_res = await t.post(f"/reqapp/product/{p1_id}/_ra/bump_price")
        assert ra_res.status_code == 204
        assert row_action_hits == [p1_id]

        # 4. GridPreference save & reset
        pref_res = await t.post(
            "/_grid/reqapp.product.grid/prefs",
            json={"hidden": ["tag"], "row_height": "lg"},
        )
        assert pref_res.status_code == 200
        reloaded = await t.get("/reqapp/product")
        assert "grid-row-lg" in reloaded.text
        reset_res = await t.post("/_grid/reqapp.product.grid/prefs/reset")
        assert reset_res.status_code == 200

        # 5. Typed Excel & CSV export with OWASP formula neutralization (§17, §30)
        assert neutralize_formula("=1+1").startswith("\t")
        xlsx_res = await t.get("/reqapp/product?_export=xlsx")
        assert xlsx_res.status_code == 200
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_res.content))
        ws = wb.active
        assert ws is not None
        exported_rows = list(ws.iter_rows(values_only=True))
        assert any(
            isinstance(cell, str) and cell.startswith("\t=SUM")
            for row in exported_rows
            for cell in row
        )
        csv_res = await t.get("/reqapp/product?_export=csv")
        assert csv_res.status_code == 200
        assert "\t=SUM(A1:A2)" in csv_res.text

        # 6. ImportPage: template download + upload preview + confirm upsert (§17)
        tpl_res = await t.get("/reqapp/product/import?template=1")
        assert tpl_res.status_code == 200
        buf = await export_xlsx(
            ["code", "name", "category_id", "price"],
            [["P1", "Updated P1", cat_id, 99.5], ["P4", "Washer", cat_id, 5.25]],
        )
        preview = await t.post(
            "/reqapp/product/import",
            files={
                "file": (
                    "import.xlsx",
                    buf,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert preview.status_code == 200
        assert "P4" in preview.text
        confirm = await t.post(
            "/reqapp/product/import",
            data={"_confirm": "1"},
        )
        assert confirm.status_code == 303, confirm.text
        async with t.session() as db:
            p4 = await db.scalar(select(ReqProduct).where(ReqProduct.code == "P4"))
            assert p4 is not None
            assert p4.name == "Washer"
            p1_after = await db.scalar(select(ReqProduct).where(ReqProduct.code == "P1"))
            assert p1_after is not None
            assert p1_after.name == "Updated P1"

        # 7. DetailPage history + comments + @mentions -> Notification (§18, §26, §27)
        other = await t.create_user("reviewer")
        upd = await t.post(
            f"/reqapp/product/{p1_id}/update",
            data={
                "code": "P1",
                "name": "Renamed P1",
                "price": "15.00",
                "category_id": str(cat_id),
            },
        )
        assert upd.status_code == 303

        assert extract_mentions("Hey @reviewer check @admin!") == ["reviewer", "admin"]
        cmt_res = await t.post(
            f"/_comments/{ReqProduct.__tablename__}/{p1_id}",
            data={"body": "Looks good @reviewer"},
            headers={"Accept": "application/json"},
        )
        assert cmt_res.status_code == 201
        cid = cmt_res.json()["id"]
        assert (
            await t.post(
                f"/_comments/{cid}/edit",
                data={"body": "Edited @reviewer"},
                headers={"Accept": "application/json"},
            )
        ).status_code == 200
        detail_res = await t.get(f"/reqapp/product/{p1_id}")
        assert detail_res.status_code == 200
        assert "Edited @reviewer" in detail_res.text
        assert "panel-history" in detail_res.text

        async with t.session() as db:
            hist = list(
                await db.scalars(
                    select(HistoryEntry).where(
                        HistoryEntry.table_name == ReqProduct.__tablename__,
                        HistoryEntry.record_id == str(p1_id),
                    )
                )
            )
            assert len(hist) >= 1
            notifs = list(
                await db.scalars(select(Notification).where(Notification.user_id == other.id))
            )
            assert len(notifs) == 1

        # 8. DeletePage: protected FK impact + soft-delete & restore (§20)
        cat_del_get = await t.get(f"/reqapp/cat/{cat_id}/delete")
        assert cat_del_get.status_code == 200
        assert (await t.post(f"/reqapp/cat/{cat_id}/delete")).status_code == 409

        p_del = await t.post(f"/reqapp/product/{p3_id}/delete")
        assert p_del.status_code == 303
        async with t.session() as db:
            soft_row = await db.get(ReqProduct, p3_id)
            assert soft_row is not None
            assert soft_row.deleted_at is not None

        p_restore = await t.post(f"/reqapp/product/{p3_id}/delete?restore=1")
        assert p_restore.status_code == 303
        async with t.session() as db:
            restored = await db.get(ReqProduct, p3_id)
            assert restored is not None
            assert restored.deleted_at is None

        # 9. CalendarPage: month, week, 3day, undated panel, drag-to-move (§21)
        for view_mode in ("month", "week", "3day"):
            cal = await t.get(f"/reqapp/calendar?view={view_mode}&date=2026-05-10")
            assert cal.status_code == 200
        cal_month = await t.get("/reqapp/calendar?view=month&date=2026-05-10")
        assert "P3" in cal_month.text  # undated side panel!
        mv = await t.post(
            "/reqapp/calendar/_move",
            data={"id": str(p3_id), "date": "2026-05-15"},
        )
        assert mv.status_code == 204
        async with t.session() as db:
            moved = await db.get(ReqProduct, p3_id)
            assert moved is not None
            assert moved.start_date == date(2026, 5, 15)

        # 10. AnalyticsPage + htmx 4 partial rendering (§14, §23)
        ana = await t.get("/reqapp/analytics")
        assert ana.status_code == 200
        assert "Price Matrix" in ana.text
        chart_res = await t.get("/reqapp/analytics/_c/chart")
        assert chart_res.status_code == 200
        assert 'data-chart-type="doughnut"' in chart_res.text
        pivot_res = await t.get("/reqapp/analytics/_c/pivot")
        assert pivot_res.status_code == 200
        assert "P1" in pivot_res.text
        async with obox.context(reg=t.reg) as ctx:
            partials_resp = await render_partials(
                ctx,
                [c.PartialUpdate("stat", "<div>42</div>", swap="innerHTML")],
                {},
            )
            assert (
                '<hx-partial hx-target="#c-stat" hx-swap="innerHTML"><div>42</div></hx-partial>'
                in bytes(partials_resp.body).decode()
            )


async def test_api_tokens_password_reset_audit_and_fastapi_mount(tmp_path):
    """Covers §24 (API tokens, forgot/reset password, AuthAuditLog) & §29 (mount_fastapi)."""
    lifespan_events: list[str] = []

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def api_lifespan(api: FastAPI):
        lifespan_events.append("api_start")
        yield
        lifespan_events.append("api_stop")

    api = FastAPI(lifespan=api_lifespan)

    @api.get("/me")
    async def me(ctx: CurrentContext):
        return {
            "user": ctx.user.username,
            "is_bearer": ctx.api_token is not None,
        }

    @api.post("/secret", dependencies=[Depends(require("auth.user.update"))])
    async def secret(ctx: CurrentContext):
        return {"ok": True}

    cfg = Settings(
        DEBUG=True,
        SECRET_KEY="test-auth-api-secret",
        EMAIL_BACKEND="obox.mail.MemoryEmailBackend",
        INSTALLED_APPS=["obox.auth"],
    )

    def mount(app: obox.OboxApp) -> None:
        app.mount_fastapi("/api/v1", api)

    async with TestApp(cfg, tmp_path=tmp_path, setup=mount) as t:
        user = await t.create_user(
            "alice",
            password="InitialPassword123!",
            email="alice@example.com",
            superuser=True,
        )
        await t.force_login(user)

        # 1. Create scoped API token via UI/API endpoint (skips CSRF for Bearer, restricted perms)
        res = await t.post(
            "/auth/tokens",
            data={"name": "CI Bot", "permissions": ["auth.user.view"]},
            headers={"Accept": "application/json"},
        )
        assert res.status_code == 201
        raw_token = res.json()["token"]
        assert raw_token.startswith("obox_")

        # Logout session so we test pure Bearer auth
        t.logout()
        bearer = {"Authorization": f"Bearer {raw_token}"}

        # Mounted FastAPI route shares auth & context
        me_res = await t.get("/api/v1/me", headers=bearer)
        assert me_res.status_code == 200
        assert me_res.json() == {"user": "alice", "is_bearer": True}

        # Restricted token denied on auth.user.update even though alice is superuser!
        denied = await t.post("/api/v1/secret", headers=bearer)
        assert denied.status_code == 403

        # Invalid Bearer token ALWAYS returns 401 and NEVER falls back to session cookie (§24)
        await t.force_login(user)
        bad_bearer = await t.get("/api/v1/me", headers={"Authorization": "Bearer obx_invalid"})
        assert bad_bearer.status_code == 401

        # 2. Password reset flow: identical message for existing & missing account, single-use,
        #    revokes sessions & API tokens (§24)
        assert isinstance(t.reg.email_backend, MemoryEmailBackend)
        t.reg.email_backend.outbox.clear()
        t.logout()
        await t.get("/auth/forgot-password")
        r_exist = await t.post(
            "/auth/forgot-password",
            data={"identifier": "alice@example.com"},
            headers={"Accept": "application/json"},
        )
        r_missing = await t.post(
            "/auth/forgot-password",
            data={"identifier": "nobody@example.com"},
            headers={"Accept": "application/json"},
        )
        assert r_exist.status_code == 200
        assert r_exist.json() == r_missing.json()
        assert len(t.reg.email_backend.outbox) == 1

        import re

        m = re.search(r"token=([^\s]+)", t.reg.email_backend.outbox[0].body)
        assert m is not None
        reset_token = m[1]

        done = await t.post(
            "/auth/reset-password",
            data={
                "token": reset_token,
                "password": "BrandNewPassword456!",
                "confirm_password": "BrandNewPassword456!",
            },
        )
        assert done.status_code == 303

        # Old API token is now revoked!
        assert (await t.get("/api/v1/me", headers=bearer)).status_code == 401

        # Reusing reset token fails (single-use)
        replay = await t.post(
            "/auth/reset-password",
            data={
                "token": reset_token,
                "password": "AnotherPassword789!",
                "confirm_password": "AnotherPassword789!",
            },
        )
        assert replay.status_code == 422

        # Audit log recorded events
        async with t.session() as db:
            events = set(await db.scalars(select(AuthAuditLog.event)))
            assert "password_reset_complete" in events
            assert "token_created" in events


async def test_tasks_transactional_outbox_worker_retries_scheduler_and_ui(tmp_path):
    """Covers §28: @task outbox, TaskWorker retries/stale reclaim, TaskScheduler, /tasks UI."""
    attempts_seen: list[int] = []

    @task(queue="emails", max_retries=2, retry_backoff=0.01)
    async def flaky_job(value: int) -> dict[str, int]:
        attempts_seen.append(value)
        if len(attempts_seen) == 1:
            raise RuntimeError("transient error")
        return {"doubled": value * 2}

    @task(queue="default")
    def sync_job(label: str) -> str:
        return f"done:{label}"

    cfg = Settings(DEBUG=True, SECRET_KEY="test-tasks", INSTALLED_APPS=["obox.auth"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        # 1. Transactional outbox: enqueued task is rolled back if enclosing tx aborts!
        async def _abort_enqueue() -> None:
            async with obox.context(reg=t.reg):
                await flaky_job.enqueue(5)
                raise RuntimeError("abort-tx")

        with pytest.raises(RuntimeError, match="abort-tx"):
            await _abort_enqueue()
        async with t.session() as db:
            assert list(await db.scalars(select(TaskRecord))) == []

        # 2. Committed enqueue becomes visible and executes with retry -> SUCCESS
        async with obox.context(reg=t.reg):
            t1 = await flaky_job.enqueue(21)
            t2 = await sync_job.enqueue("hello")

        worker = TaskWorker(t.reg, queues=["emails", "default"], concurrency=2)
        assert await worker.run_once() is not None
        assert await worker.run_once() is not None
        # First attempt of flaky_job fails -> RETRY; sync_job -> SUCCESS
        async with t.session() as db:
            r1 = await db.scalar(select(TaskRecord).where(TaskRecord.task_id == t1.task_id))
            r2 = await db.scalar(select(TaskRecord).where(TaskRecord.task_id == t2.task_id))
            assert r1 is not None
            assert r1.state == TaskState.RETRY
            assert r2 is not None
            assert r2.state == TaskState.SUCCESS
            assert json.loads(r2.result_json or "null") == "done:hello"

        await asyncio.sleep(0.05)
        await worker.run_once()
        async with t.session() as db:
            r1_final = await db.scalar(select(TaskRecord).where(TaskRecord.task_id == t1.task_id))
            assert r1_final is not None
            assert r1_final.state == TaskState.SUCCESS
            assert json.loads(r1_final.result_json or "null") == {"doubled": 42}

        # 3. Stale task reclamation + retry/revoke + /tasks UI
        async with t.session() as db:
            stale = TaskRecord(
                task_id="stale-1",
                name=sync_job.name,
                queue="default",
                state=TaskState.STARTED,
                args_json=json.dumps(["reclaimed"]),
                kwargs_json="{}",
                started_at=datetime.now(UTC) - timedelta(hours=2),
                locked_at=datetime.now(UTC) - timedelta(hours=2),
                attempts=1,
                max_retries=3,
            )
            db.add(stale)
            await db.commit()
            reclaimed = await reclaim_stale_tasks(db, stale_timeout=60)
            await db.commit()
        assert reclaimed == 1

        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)
        ui_res = await t.get("/tasks")
        assert ui_res.status_code == 200
        assert "stale-1" in ui_res.text

        rev = await t.post("/tasks/stale-1/revoke", headers={"Accept": "application/json"})
        assert rev.status_code == 200
        assert rev.json()["state"] == TaskState.REVOKED

        ret = await t.post("/tasks/stale-1/retry", headers={"Accept": "application/json"})
        assert ret.status_code == 200
        assert ret.json()["state"] == TaskState.PENDING

        # 4. CronExpression & TaskScheduler
        expr = CronExpression("*/5 * * * *")
        assert expr.matches(datetime(2026, 5, 10, 12, 15, tzinfo=UTC))
        assert not expr.matches(datetime(2026, 5, 10, 12, 13, tzinfo=UTC))
        async with t.session() as db:
            db.add(
                PeriodicTaskRecord(
                    name="every-min",
                    task_name=sync_job.name,
                    cron="* * * * *",
                    queue="default",
                    kwargs_json=json.dumps({"label": "cron"}),
                    enabled=True,
                    next_run_at=datetime(2026, 5, 10, 12, 0, tzinfo=UTC),
                )
            )
            await db.commit()
        sched = TaskScheduler(t.reg)
        enqueued_tasks = await sched.tick(now=datetime(2026, 5, 10, 12, 0, tzinfo=UTC))
        assert len(enqueued_tasks) == 1
        # Same minute does not double-enqueue
        assert await sched.tick(now=datetime(2026, 5, 10, 12, 0, tzinfo=UTC)) == []
