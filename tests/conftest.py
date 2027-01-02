import os
import uuid
from contextlib import asynccontextmanager

import httpx
import obox
import pytest
import settings
from checksheet.models import Item, Template, TemplateItem
from obox.contrib import auth
from obox.core import Context
from obox.data import Model
from sqlalchemy import select
from sqlalchemy.schema import CreateSchema, DropSchema
from test_app import PASSWORD, login


@pytest.fixture
def make_client(tmp_path):
    @asynccontextmanager
    async def factory(**overrides):
        values = {
            "DEBUG": True,
            "SECRET_KEY": "test",
            "INSTALLED_APPS": settings.INSTALLED_APPS,
            "ROLES": settings.ROLES,
            "MEDIA_ROOT": tmp_path / "media",
            "DATABASES": {
                "default": os.getenv("OBOX_TEST_DB", f"sqlite+aiosqlite:///{tmp_path}/db")
            },
        }
        values.update(overrides)
        cfg = obox.Settings(**values)
        schema = "test_" + uuid.uuid4().hex
        if os.getenv("OBOX_TEST_DB"):
            cfg.DATABASES["default"] = {
                "url": os.environ["OBOX_TEST_DB"],
                "options": {"connect_args": {"server_settings": {"search_path": schema}}},
            }
        app = obox.create_app(cfg)
        reg = app.state.registry
        database = reg.database
        engine = database.engines["default"]
        schema_created = False
        try:
            async with engine.begin() as conn:
                if os.getenv("OBOX_TEST_DB"):
                    await conn.execute(CreateSchema(schema))
                    schema_created = True
                await conn.run_sync(Model.metadata.create_all)
            await auth.sync(reg)
            async with database.session() as db:
                pwd = auth.passwords.hash(PASSWORD)
                for name in ["admin", "inspector", "nobody", "approver"]:
                    user = auth.User(
                        username=name,
                        password_hash=pwd,
                        display_name=name,
                        is_superuser=name == "admin",
                    )
                    db.add(user)
                    await db.flush()
                    if name in ("inspector", "approver"):
                        role = await db.scalar(select(auth.Role).filter_by(name=name))
                        db.add(auth.UserRole(user_id=user.id, role_id=role.id))
                db.add_all([Item(code="AX", category="A", name="Motor"), Template(name="Safety")])
                await db.flush()
                db.add_all(
                    [
                        TemplateItem(template_id=1, name="Noise", order=2),
                        TemplateItem(template_id=1, name="Oil", order=1),
                    ]
                )
                await db.commit()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as c:
                c.app = app
                c.reg = reg
                c.today = Context(reg, None).today()
                yield c
        finally:
            if schema_created:
                async with engine.begin() as conn:
                    await conn.execute(DropSchema(schema, cascade=True))
            await database.dispose()

    return factory


@pytest.fixture
async def client(make_client):
    async with make_client() as c:
        await login(c, "admin")
        yield c
