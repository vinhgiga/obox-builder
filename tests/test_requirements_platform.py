"""Comprehensive tests for docs/requirements.md platform sections (§1-§12)."""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from obox import (
    ModelService,
    Plugin,
    Settings,
    cached,
    context,
    gettext_lazy,
    on_commit,
    send_mail,
)
from obox.cli import cli
from obox.core import Registry
from obox.data import (
    Database,
    Mapped,
    Model,
    ModelConfig,
    Router,
    SoftDeleteMixin,
    TimestampMixin,
    VersionMixin,
    col,
    fk,
    rel,
    reorder,
    using_database,
    where,
)
from obox.infra.cache import DatabaseCache, MemoryCache, cache_fragment
from obox.infra.i18n import normalize_nfc
from obox.infra.mail import MemoryEmailBackend
from obox.infra.migrate import check_migrations, has_destructive_ops, makemigrations, migrate
from obox.infra.sessions import CookieSessionBackend, DatabaseSessionBackend, SessionData
from obox.testing import TestApp
from sqlalchemy import String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.exc import StaleDataError
from typer.testing import CliRunner


class SoftDoc(TimestampMixin, SoftDeleteMixin, VersionMixin, Model):
    model_config = ModelConfig(
        label="Soft Doc",
        unique=[("code",)],
        indexes=[("title",)],
        ordering=["code"],
    )
    code: Mapped[str] = col(String(50))
    title: Mapped[str] = col(String(200))
    parent_id: Mapped[int | None] = fk("self", ondelete="SET NULL")
    parent: Mapped[SoftDoc | None] = rel(remote_side="SoftDoc.id")


class OrderedStep(Model):
    model_config = ModelConfig(unique=[("group_key", "order")])
    group_key: Mapped[str] = col(String(50))
    label: Mapped[str] = col(String(100))
    order: Mapped[int] = col()


class UnmanagedLegacy(Model):
    model_config = ModelConfig(managed=False, database="legacy")
    title: Mapped[str] = col(String(100))


class ScopedNote(Model):
    model_config = ModelConfig(label="Scoped Note")
    owner_id: Mapped[int] = col()
    title: Mapped[str] = col(String(200))


class ScopedNoteService(ModelService, model=ScopedNote):
    hook_log: list[str] = []

    def scope(self, user: Any) -> Any:
        if getattr(user, "is_superuser", False):
            return None
        return {"owner_id": getattr(user, "id", -1)}

    async def before_create(self, obj: ScopedNote, data: dict[str, Any]) -> None:
        self.hook_log.append("before_create")
        obj.title = obj.title.strip()

    async def after_create(self, obj: ScopedNote) -> None:
        self.hook_log.append(f"after_create:{obj.id}")


async def _ensure_tables(t: TestApp, *models: type[Model]) -> None:
    engine = t.reg.database.engines["default"]
    async with engine.begin() as conn:
        for m in models:
            await conn.run_sync(m.__table__.create, checkfirst=True)


async def test_soft_delete_partial_unique_version_and_reorder(tmp_path):
    """Covers UC4.5 self FK, UC4.6 lazy=raise, UC4.9/4.17 soft-delete unique, UC4.18 reorder."""
    cfg = Settings(
        DEBUG=True,
        SECRET_KEY="test-models",
        INSTALLED_APPS=["obox.auth"],
    )
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        await _ensure_tables(t, SoftDoc, OrderedStep)
        async with t.session() as db:
            # 1. Soft-delete partial unique index works on SQLite AND PostgreSQL
            doc = SoftDoc(code="DOC-1", title="Original")
            db.add(doc)
            await db.commit()

            # Duplicate active code fails with IntegrityError
            db.add(SoftDoc(code="DOC-1", title="Dup"))
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()

            # Soft-delete original -> re-creating same code succeeds!
            existing = await db.scalar(select(SoftDoc).where(SoftDoc.code == "DOC-1"))
            assert existing is not None
            existing.soft_delete()
            await db.commit()

            replacement = SoftDoc(code="DOC-1", title="Replacement", parent_id=existing.id)
            db.add(replacement)
            await db.commit()
            assert replacement.version == 1

            # 2. lazy="raise" catches missing eager load
            fresh = await db.scalar(select(SoftDoc).where(SoftDoc.id == replacement.id))
            assert fresh is not None
            with pytest.raises(Exception, match="raise"):
                _ = fresh.parent

            loaded = await db.scalar(
                select(SoftDoc)
                .where(SoftDoc.id == replacement.id)
                .options(selectinload(SoftDoc.parent))
            )
            assert loaded is not None
            assert loaded.parent is not None
            assert loaded.parent.id == existing.id

            # 3. Optimistic locking (VersionMixin) detects concurrent edit
            loaded.title = "Updated V2"
            await db.commit()
            assert loaded.version == 2

            stale = await db.get(SoftDoc, loaded.id)
            assert stale is not None
            await db.execute(
                SoftDoc.__table__.update()
                .where(SoftDoc.id == loaded.id)
                .values(title="Elsewhere", version=3)
            )
            stale.title = "My stale edit"
            with pytest.raises(StaleDataError):
                await db.commit()
            await db.rollback()

            # 4. reorder() safely swaps unique (group_key, order) rows in two steps
            s1 = OrderedStep(group_key="G", label="First", order=1)
            s2 = OrderedStep(group_key="G", label="Second", order=2)
            db.add_all([s1, s2])
            await db.commit()

            await reorder(db, [s1, s2], [2, 1], field="order")
            await db.commit()
            rows = list(
                await db.scalars(
                    select(OrderedStep)
                    .where(OrderedStep.group_key == "G")
                    .order_by(OrderedStep.order)
                )
            )
            assert [r.label for r in rows] == ["Second", "First"]


async def test_services_scope_on_commit_and_obox_context(tmp_path):
    """Covers UC6.4 (on_commit), UC6.6/6.8 (ModelService hooks & scope), §8 (obox.context)."""
    ScopedNoteService.hook_log.clear()
    cfg = Settings(DEBUG=True, SECRET_KEY="test-svc", INSTALLED_APPS=["obox.auth"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        await _ensure_tables(t, ScopedNote)
        alice = await t.create_user("alice")
        bob = await t.create_user("bob")

        fired: list[str] = []
        skipped: list[str] = []

        async with context(user=alice, reg=t.reg) as ctx:
            svc = ScopedNoteService()
            note = await svc.create({"owner_id": alice.id, "title": "  Alice Note  "}, ctx=ctx)
            on_commit(lambda: fired.append(f"committed:{note.id}"))
            assert note.title == "Alice Note"
            assert fired == []  # Must NOT run before commit!
        assert len(fired) == 1
        assert ScopedNoteService.hook_log[:1] == ["before_create"]

        # Rollback skips on_commit callbacks
        async def _abort_ctx() -> None:
            async with context(user=alice, reg=t.reg):
                on_commit(lambda: skipped.append("should-not-fire"))
                raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            await _abort_ctx()
        assert skipped == []

        # Row-level scope(user) hides Alice's note from Bob
        async with context(user=bob, reg=t.reg) as ctx:
            svc = ScopedNoteService()
            assert list(await ctx.db.scalars(svc.get_queryset(ctx=ctx))) == []
            assert await svc.get(note.id, ctx=ctx) is None

        async with context(user=alice, reg=t.reg) as ctx:
            svc = ScopedNoteService()
            assert len(list(await ctx.db.scalars(svc.get_queryset(ctx=ctx)))) == 1
            assert (await svc.get(note.id, ctx=ctx)) is not None


async def test_database_router_using_database_and_replica_stickiness(tmp_path):
    """Covers UC6.10-6.16 (named DBs, custom Router, using_database, replica stickiness)."""

    class CustomRouter(Router):
        def db_for_read(self, model: type[Model]) -> str | None:
            if model is ScopedNote:
                return "replica"
            return None

    cfg = Settings(
        DEBUG=True,
        SECRET_KEY="test-router",
        DATABASES={
            "default": f"sqlite+aiosqlite:///{tmp_path / 'main.db'}",
            "replica": {
                "url": f"sqlite+aiosqlite:///{tmp_path / 'replica.db'}",
                "replica_of": "default",
            },
            "legacy": f"sqlite+aiosqlite:///{tmp_path / 'legacy.db'}",
        },
        DATABASE_ROUTERS=[f"{__name__}.CustomRouter"],
    )
    # Register CustomRouter on module for import_string
    sys.modules[__name__].CustomRouter = CustomRouter  # type: ignore[attr-defined]
    db = Database(cfg, [ScopedNote, UnmanagedLegacy])
    try:
        for key, engine in db.engines.items():
            async with engine.begin() as conn:
                if key == "legacy":
                    await conn.run_sync(UnmanagedLegacy.__table__.create)
                else:
                    await conn.run_sync(ScopedNote.__table__.create)
        async with db.session("default") as s:
            s.add(ScopedNote(owner_id=1, title="from-default"))
            await s.commit()
        async with db.session("replica") as s:
            s.add(ScopedNote(owner_id=1, title="from-replica"))
            await s.commit()
        async with db.session("legacy") as s:
            s.add(UnmanagedLegacy(title="from-legacy"))
            await s.commit()

        async with db.session() as s:
            assert await s.scalar(select(ScopedNote.title)) == "from-replica"
            assert await s.scalar(select(UnmanagedLegacy.title)) == "from-legacy"
            with using_database("default"):
                assert await s.scalar(select(ScopedNote.title)) == "from-default"
    finally:
        await db.dispose()


async def test_sessions_cache_email_security_headers_and_health(tmp_path):
    """Covers §2.6 (email), §7 (headers/request-id/health), §9 (sessions), §10 (cache)."""
    cfg = Settings(
        DEBUG=True,
        SECRET_KEY="test-runtime-secret-key-very-long",
        EMAIL_BACKEND="obox.mail.MemoryEmailBackend",
        INSTALLED_APPS=["obox.auth"],
    )
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        # 1. /health + X-Request-ID + security headers (§7, §30)
        health = await t.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
        assert "x-request-id" in health.headers
        assert health.headers["x-content-type-options"] == "nosniff"
        assert health.headers["x-frame-options"] == "DENY"
        assert "content-security-policy" in health.headers

        # 2. Email backend (MemoryEmailBackend)
        assert isinstance(t.reg.email_backend, MemoryEmailBackend)
        t.reg.email_backend.outbox.clear()
        await send_mail(
            "Hello",
            "Body text",
            ["user@example.com"],
            html_body="<p>Body</p>",
            backend=t.reg.email_backend,
        )
        assert len(t.reg.email_backend.outbox) == 1
        assert t.reg.email_backend.outbox[0].subject == "Hello"

        # 3. DatabaseSessionBackend + CookieSessionBackend (§9)
        db_sess = DatabaseSessionBackend(t.reg.settings, t.reg.database)
        sd = SessionData({"uid": 1, "csrf": "tok"})
        sd.modified = True
        cookie_val, _ = await db_sess.save(sd)
        assert cookie_val is not None
        loaded = await db_sess.load(cookie_val)
        assert loaded["uid"] == 1
        loaded.rotate()
        new_cookie, _ = await db_sess.save(loaded)
        assert new_cookie is not None
        assert new_cookie != cookie_val
        assert (await db_sess.load(cookie_val)).get("uid") is None

        cookie_sess = CookieSessionBackend(t.reg.settings)
        csd = SessionData({"uid": 7, "csrf": "c"})
        csd.modified = True
        cval, _ = await cookie_sess.save(csd)
        assert (await cookie_sess.load(cval))["uid"] == 7

        # 4. MemoryCache & DatabaseCache + @cached + tag invalidation + cache_fragment (§10)
        for cache_backend in (MemoryCache(), DatabaseCache(t.reg.database)):
            await cache_backend.set("k1", {"v": 42}, ttl=60, tags=["tag-a"])
            assert await cache_backend.get("k1") == {"v": 42}
            assert await cache_backend.get_or_set("k2", lambda: "computed", ttl=60) == "computed"
            await cache_backend.invalidate_tag("tag-a")
            assert await cache_backend.get("k1") is None

        t.reg.cache = MemoryCache()
        calls = 0

        @cached(ttl=60, tags=["items"])
        async def expensive(x: int) -> int:
            nonlocal calls
            calls += 1
            return x * 10

        async with context(reg=t.reg):
            assert await expensive(3) == 30
            assert await expensive(3) == 30
            assert calls == 1
            await t.reg.cache.invalidate_tag("items")
            assert await expensive(3) == 30
            assert calls == 2

            # Shared fragment cache refuses authenticated HTML (§10)
            anon_html = await cache_fragment("hero", lambda: "<h1>Hi</h1>", ttl=60)
            assert anon_html == "<h1>Hi</h1>"

        admin = await t.create_user("admin", superuser=True)
        auth_renders = 0

        def render_secret() -> str:
            nonlocal auth_renders
            auth_renders += 1
            return f"<p>Secret {auth_renders}</p>"

        async with context(user=admin, reg=t.reg):
            assert await cache_fragment("hero-auth", render_secret, ttl=60) == "<p>Secret 1</p>"
            assert await cache_fragment("hero-auth", render_secret, ttl=60) == "<p>Secret 2</p>"
            assert auth_renders == 2


async def test_i18n_lazy_parsing_switcher_and_vietnamese_search(tmp_path):
    """Covers §12: gettext_lazy, locale parsing, language switcher, JS catalog, NFC & Vi search."""
    cfg = Settings(
        DEBUG=True,
        SECRET_KEY="test-i18n",
        LANGUAGE="vi",
        LANGUAGES=["en", "vi"],
        INSTALLED_APPS=["obox.auth"],
    )
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        # LazyString evaluates cleanly at render time
        lazy_label = gettext_lazy("Save")
        assert str(lazy_label) == "Save"

        loc_vi = t.reg.localization.get("vi")
        assert loc_vi is not None
        assert loc_vi.parse_date("25/12/2026") == date(2026, 12, 25)
        assert loc_vi.parse_decimal("1.234,50") == Decimal("1234.50")

        # NFC normalization
        nfd = "Đo\u0301ng Ma\u0301y"
        assert normalize_nfc(nfd) == "Đóng Máy"

        # Vietnamese case-insensitive & accent-insensitive search on SQLite AND PostgreSQL
        await _ensure_tables(t, ScopedNote)
        async with t.session() as db:
            db.add(ScopedNote(owner_id=1, title="Đóng Máy Nén Khí"))
            await db.commit()
            for q in ("đóng máy", "DONG MAY", "nén khí", "nen khi"):
                cond = where(
                    ScopedNote,
                    {"title": {"contains": q, "mode": "accent_insensitive"}},
                )
                found = await db.scalar(select(ScopedNote).where(cond))
                assert found is not None, f"Failed accent-insensitive query: {q}"

        # Language switcher & JS catalog endpoints
        js = await t.get("/i18n/catalog.js")
        assert js.status_code == 200
        assert "window.OBOX_I18N" in js.text

        await t.get("/auth/login")
        sw = await t.post("/i18n/set-language", data={"language": "en", "next": "/auth/login"})
        assert sw.status_code == 303
        assert sw.cookies.get("obox_lang") == "en"


def test_plugin_system_and_cli_scaffolding_and_checks(tmp_path, monkeypatch):
    """Covers §1 CLI (createproject, createapp, check, routes) & §2.8 Plugin loading."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    # createproject + createapp
    res_proj = runner.invoke(cli, ["createproject", "myproj"])
    assert res_proj.exit_code == 0, res_proj.output
    monkeypatch.chdir(tmp_path / "myproj")
    res_app = runner.invoke(cli, ["createapp", "inventory"])
    assert res_app.exit_code == 0, res_app.output
    for fname in ("models.py", "services.py", "forms.py", "views.py", "apps.py"):
        assert (tmp_path / "myproj" / "inventory" / fname).is_file()

    # Reserved app name rejected
    bad_app = runner.invoke(cli, ["createapp", "auth"])
    assert bad_app.exit_code != 0

    # Production check rejects SQLite when DEBUG=False (UC6.20)
    prod_cfg = Settings(
        DEBUG=False,
        SECRET_KEY="x" * 40,
        ALLOWED_HOSTS=["example.com"],
        DATABASES={"default": f"sqlite+aiosqlite:///{tmp_path / 'prod.db'}"},
    )
    monkeypatch.setattr("obox.cli.registry", lambda: Registry(prod_cfg))
    check_res = runner.invoke(cli, ["check"])
    assert check_res.exit_code != 0
    assert "SQLite" in check_res.output

    # Plugin discovery & lifecycle hook (§2.8)
    ready_called: list[str] = []

    class DemoPlugin(Plugin):
        name = "demo_plugin"

        def ready(self, reg: Registry) -> None:
            ready_called.append(self.name)

    sys.modules[__name__].DemoPlugin = DemoPlugin  # type: ignore[attr-defined]
    reg = Registry(
        Settings(
            DEBUG=True,
            SECRET_KEY="test",
            PLUGINS=[f"{__name__}.DemoPlugin"],
        )
    )
    assert ready_called == ["demo_plugin"]
    assert any(p.name == "demo_plugin" for p in reg.plugins)


def test_migrations_engine_linear_history_sql_preview_and_safety(tmp_path, monkeypatch, capsys):
    """Covers §5: makemigrations, --sql preview, migrate, rollback, destructive op detection."""
    monkeypatch.chdir(tmp_path)
    cfg = Settings(
        DEBUG=True,
        SECRET_KEY="test-mig",
        DATABASES={"default": f"sqlite+aiosqlite:///{tmp_path / 'mig.sqlite3'}"},
        INSTALLED_APPS=["obox.auth"],
    )
    reg = Registry(cfg)
    mig_dir = tmp_path / "migrations"
    makemigrations(reg, message="init", directory=mig_dir)
    versions = list((mig_dir / "versions").glob("*.py"))
    assert len(versions) == 1

    # check_migrations reports pending revision before migrate
    status_before = asyncio.run(check_migrations(reg, directory=mig_dir))
    assert status_before.pending is True

    # SQL preview runs without error
    migrate(reg, sql=True, directory=mig_dir)
    sql_out = capsys.readouterr().out
    assert "CREATE TABLE" in sql_out
    # Unmanaged/non-default model must NOT appear in default migrations
    assert "unmanaged_legacy" not in sql_out.lower()

    # Apply migration & confirm no pending issues
    migrate(reg, directory=mig_dir)
    status_after = asyncio.run(check_migrations(reg, directory=mig_dir))
    assert status_after.pending is False
    assert status_after.multiple_heads is False

    # Destructive op detection
    from alembic.operations import ops

    assert has_destructive_ops(ops.UpgradeOps([ops.DropTableOp("foo")])) == ["DROP TABLE foo"]
    assert has_destructive_ops(ops.UpgradeOps([])) == []

    # Rollback to base
    migrate(reg, target="base", rollback=True, directory=mig_dir)
    status_rolled_back = asyncio.run(check_migrations(reg, directory=mig_dir))
    assert status_rolled_back.pending is True
