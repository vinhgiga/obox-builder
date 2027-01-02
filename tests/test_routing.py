import pytest
from obox import Settings
from obox.data import CrossDatabaseQuery, Database, Mapped, Model
from sqlalchemy import select


class Primary(Model):
    name: Mapped[str]


class Other(Model):
    __database__ = "other"
    name: Mapped[str]


async def test_routing(tmp_path):
    def url(name):
        return f"sqlite+aiosqlite:///{tmp_path / name}"

    config = Settings(
        SECRET_KEY="test",
        DATABASES={
            "default": url("main"),
            "replica": {"url": url("replica"), "replica_of": "default"},
            "other": url("other"),
        },
    )
    db = Database(config, [Primary, Other])
    for key, engine in db.engines.items():
        model = Other if key == "other" else Primary
        async with engine.begin() as conn:
            await conn.run_sync(model.__table__.create)
        async with db.session(key) as s:
            s.add(model(name=key))
            await s.commit()
    async with db.session() as s:
        assert await s.scalar(select(Primary.name)) == "replica"
        assert await s.scalar(select(Other.name)) == "other"
        s.add(Primary(name="new"))
        await s.flush()
        assert await s.scalar(select(Primary.name).order_by(Primary.id)) == "default"
        with pytest.raises(CrossDatabaseQuery):
            await s.execute(select(Primary).join(Other, Primary.id == Other.id))
    await db.dispose()
