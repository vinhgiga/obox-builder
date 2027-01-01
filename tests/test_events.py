from checksheet.models import Execution, Schedule, Template
from sqlalchemy import select
from test_app import EDIT, create, form


async def test_after_commit_and_failed_observer(client):
    c = client
    seen = []

    async def observe(event, ctx):
        async with ctx.database.session() as db:
            seen.append((await db.get(Execution, event.obj.id)).planned_date)
        raise RuntimeError("notification failed")

    c.reg.handlers["checksheet.execution.created"] = [observe]
    await create(c)
    assert seen == [c.today]
    received = []
    c.reg.handlers["checksheet.execution.approved"] = [lambda ev, ctx: received.append(ev.obj.id)]
    response = await c.post(EDIT, data={**form(c), "intent": "approve", "items-1-status": ""})
    assert response.status_code == 422
    assert not received
    response = await c.post(EDIT, data={**form(c), "intent": "approve"})
    assert response.status_code == 303
    assert received == [1]


async def test_schedule_rollback(client):
    c = client
    async with c.reg.database.session() as db:
        db.add(Template(name="Empty"))
        await db.commit()
    data = {
        "template_id": 2,
        "item_id": 1,
        "interval_pattern": f"DTSTART:{c.today:%Y%m%d}\nRRULE:FREQ=WEEKLY",
    }
    assert (await c.post("/checksheet/schedule/create", data=data)).status_code == 422
    async with c.reg.database.session() as db:
        assert not await db.scalar(select(Schedule))
        assert not await db.scalar(select(Execution))


async def test_password_and_redirect(client):
    c = client
    cookie_name = c.reg.settings.SESSION_COOKIE_NAME
    old_session = c.cookies.get(cookie_name)
    assert (
        await c.post("/auth/password", data={"old": "test-password", "password": "new-password"})
    ).status_code == 303
    c.cookies.clear()
    c.cookies.set(cookie_name, old_session, domain="test.local")
    assert (await c.get("/checksheet/execution")).status_code == 303
