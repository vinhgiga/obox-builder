# ruff: noqa: N802
"""Executable v0.1 release criteria, using a complete Chinook database."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from unicodedata import normalize
from unittest.mock import patch

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.openapi.models import OpenAPI
from obox.apps import AppConfig
from obox.conf import settings
from obox.contrib.auth.models import Role, User
from obox.contrib.auth.passwords import hash_password
from obox.core.principal import Principal
from obox.runtime.config import RuntimeConfig
from playwright.async_api import Browser, BrowserType, Error
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from tests.chinook_app import API, RESOURCES, UI, chinook
from tests.chinook_models import Artist, Base, Customer, Invoice, Track
from tests.runtime import build_runtime, collection_filter

Client = httpx.AsyncClient
Sessions = async_sessionmaker[AsyncSession]
Run = Callable[[Callable[[Client, Sessions, FastAPI], Awaitable[None]]], None]


@pytest.fixture
def run(tmp_path: Path) -> Run:
    def execute(case: Callable[[Client, Sessions, FastAPI], Awaitable[None]]) -> None:
        async def scenario() -> None:
            with patch.object(settings, "_wrapped", None):
                settings.configure()
                async with chinook(tmp_path) as app:
                    await case(*app)

        asyncio.run(scenario())

    return execute


async def response(client: Client, path: str, **kwargs: Any) -> httpx.Response:
    result = await client.get(path, **kwargs)
    assert result.status_code == 200, result.text
    return result


async def get(client: Client, path: str, **params: Any) -> dict[str, Any]:
    return cast(dict[str, Any], (await response(client, path, params=params)).json())


def token(page: httpx.Response, name: str = "csrfmiddlewaretoken") -> str:
    match = re.search(rf'name="{name}"[^>]*value="([^"]+)"', page.text)
    assert match, page.text
    return match[1]


async def post_form(client: Client, path: str, data: dict[str, Any]) -> httpx.Response:
    return await client.post(
        path, data={"csrfmiddlewaretoken": token(await response(client, path)), **data}
    )


async def api_write(client: Client, method: str, path: str, **kwargs: Any) -> httpx.Response:
    request = client.build_request(method, path, **kwargs)
    request.headers.pop("cookie", None)
    return await client.send(request)


async def sql(sessions: Sessions, statement: str, **params: Any) -> list[Any]:
    async with sessions() as session:
        engine = sessions.kw["bind"]
        if engine.dialect.name == "postgresql":
            namespace = engine.get_execution_options()["schema_translate_map"][None]
            await session.execute(sa.text(f'SET LOCAL search_path TO "{namespace}"'))
        return list((await session.execute(sa.text(statement), params)).tuples())


def row_ids(page: dict[str, Any], field: str) -> list[Any]:
    return [row[field] for row in page["items"]]


def test_C01_C02_C03_C04_C54_registration_and_openapi(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        assert "Chinook" in (await response(client, "/")).text
        index = await response(client, UI)
        openapi = await get(client, "/openapi.json")
        OpenAPI.model_validate(openapi)
        assert (await response(client, "/docs")).status_code == 200
        paths = openapi["paths"]
        for table in Base.metadata.sorted_tables:
            count = await sql(sessions, f"SELECT COUNT(*) FROM {table.name}")  # noqa: S608
            if table.name == "playlist_track":
                assert (
                    count[0][0]
                    == (
                        await sql(
                            sessions,
                            "SELECT SUM(n) FROM (SELECT COUNT(*) AS n FROM playlist_track "
                            "GROUP BY playlist_id) AS relation_counts",
                        )
                    )[0][0]
                )
                assert f"{API}/{table.name}" not in paths
                continue
            assert f'{UI}/{table.name}"' in index.text
            key = f"{API}/{table.name}"
            assert set(paths[key]) == {"get", "post"}
            assert set(paths[key + "/{id}"]) == {"get", "put", "patch", "delete"}
            assert (await get(client, key, includeTotal="true"))["total"] == count[0][0]
        grid = await response(client, f"{UI}/genre")
        assert f"{UI}/genre/new" in grid.text
        assert 'name="name"' in (await response(client, f"{UI}/genre/new")).text
        for suffix in ("edit", "delete"):
            assert (await response(client, f"{UI}/genre/1/{suffix}")).is_success
        schema = openapi["components"]["schemas"]["TrackRead"]
        assert {"trackId", "unitPrice", "albumId", "name"} <= schema["properties"].keys()
        assert schema["properties"]["unitPrice"]["type"] == "string"
        track = await get(client, f"{API}/track/1")
        assert isinstance(track["trackId"], int)
        assert isinstance(track["unitPrice"], str)
        assert "album_id" not in track
        assert "album_id" in (await response(client, f"{UI}/track/new")).text

    run(case)


def test_C05_C06_C07_C08_C15_C16_C17_C18_grid_and_display(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        track = (await response(client, f"{UI}/track")).text
        track_header = re.search(r"<thead>(.*?)</thead>", track, re.S)
        assert track_header is not None
        assert track_header[1].index("Name") < track_header[1].index("Giá")
        assert re.search(r"\d+:\d{2}</span>", track)
        assert "KiB" in track
        assert "None</span>" not in track
        customer = (await response(client, f"{UI}/customer")).text
        header = re.search(r"<thead>(.*?)</thead>", customer, re.S)
        assert header
        assert "Fax" not in header[1]
        assert "Luís Gonçalves" in customer
        total = (await sql(sessions, "SELECT COUNT(*) FROM artist"))[0][0]
        last = (total + 49) // 50
        first = (await response(client, f"{UI}/artist")).text
        end = (await response(client, f"{UI}/artist", params={"page": last})).text
        assert first.count("data-grid-row") == 50
        assert f"{total} records" in first
        assert 'aria-label="Next page"' in first
        assert end.count("data-grid-row") == total - (last - 1) * 50
        assert 'aria-label="Previous page"' in end
        assert 'aria-label="Next page"' not in end
        assert (await get(client, f"{API}/track"))["limit"] == 50
        assert (await get(client, f"{API}/track", limit=555))["limit"] == 100
        assert (await client.get(f"{API}/track", params={"limit": 0})).status_code == 422
        invoice = (await response(client, f"{UI}/invoice")).text
        assert "1.98" in invoice
        assert " UTC" in invoice
        engine = sessions.kw["bind"].sync_engine
        statements: list[str] = []

        def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        sa.event.listen(engine, "before_cursor_execute", record)
        try:
            album = (await response(client, f"{UI}/album")).text
            first_count = len(statements)
            statements.clear()
            last_album = (await response(client, f"{UI}/album", params={"page": 7})).text
            assert last_album.count("data-grid-row") != album.count("data-grid-row")
            assert len(statements) == first_count
        finally:
            sa.event.remove(engine, "before_cursor_execute", record)
        assert re.search(r'<a href="/admin/artist/1">AC/DC</a>', album)
        default_detail = await client.get(f"{UI}/genre/1")
        assert default_detail.status_code == 307
        assert default_detail.headers["location"].endswith("/genre/1/edit")
        detail = (await response(client, f"{UI}/album/1")).text
        assert re.search(r'href="[^"]*/admin/album">Back to list', detail)

    run(case)


def test_C09_C10_C11_C12_C13_C14_C19_C20_C21_C22_C23_C24_C25_C26_queries(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        order = await sql(
            sessions, "SELECT customer_id FROM customer ORDER BY country, last_name, customer_id"
        )
        found = await get(client, f"{API}/customer", ordering="country,last_name", limit=100)
        assert row_ids(found, "customerId") == [row[0] for row in order]
        for direction in ("ASC", "DESC"):
            expected = await sql(
                sessions,
                f"SELECT track_id FROM track ORDER BY composer {direction} NULLS LAST, track_id",  # noqa: S608
            )
            found_ids = []
            for offset in range(0, len(expected), 100):
                data = await get(
                    client,
                    f"{API}/track",
                    limit=100,
                    offset=offset,
                    ordering=("-" if direction == "DESC" else "") + "composer",
                    fields="trackId",
                )
                found_ids.extend(row_ids(data, "trackId"))
            assert found_ids == [row[0] for row in expected]
        for q in ("iron", "MOTÖRHEAD", normalize("NFD", "MOTÖRHEAD")):
            items = (await get(client, f"{API}/artist", q=q))["items"]
            assert ("Iron Maiden" if q == "iron" else "Motörhead") in [row["name"] for row in items]
        for q in ("KÖHLER Leonie", "leonie KÖHLER"):
            data = await get(
                client, f"{API}/customer", q=q, ordering="-country", limit=1, includeTotal="true"
            )
            assert data["total"] == 1
        special = "Literal %_ ' \" \\ 🎵"
        async with sessions.begin() as session:
            session.add(Artist(name=special))
        for ch in ("%", "_", "'", '"', "\\", "🎵"):
            rows = await get(client, f"{API}/artist", q=ch, limit=100)
            assert special in [row["name"] for row in rows["items"]]
            assert all(ch in row["name"] for row in rows["items"])
        cases: list[tuple[str, list[tuple[str, str, Any]], str]] = [
            ("customer", [("country", "is", "Brazil")], "country = 'Brazil'"),
            ("track", [("composer", "is_empty", None)], "(composer IS NULL OR composer = '')"),
            (
                "track",
                [("composer", "is_not_empty", None)],
                "composer IS NOT NULL AND composer <> ''",
            ),
            ("track", [("unit_price", "gt", "0.99")], "unit_price > 0.99"),
            (
                "track",
                [
                    ("unit_price", "gte", "0.99"),
                    ("unit_price", "lte", "1.99"),
                    ("milliseconds", "gt", 300000),
                ],
                "unit_price BETWEEN 0.99 AND 1.99 AND milliseconds > 300000",
            ),
            ("track", [("unit_price", "lt", "1.99")], "unit_price < 1.99"),
            ("album", [("artist_id", "is", 1)], "artist_id = 1"),
            ("track", [("genre_id", "in", [1, 2])], "genre_id IN (1, 2)"),
        ]
        for table, terms, where in cases:
            expected = (await sql(sessions, f"SELECT COUNT(*) FROM {table} WHERE {where}"))[0][0]  # noqa: S608
            result = await get(
                client, f"{API}/{table}", filter=collection_filter(*terms), includeTotal="true"
            )
            assert result["total"] == expected
        async with sessions.begin() as session:
            session.add(
                Track(
                    name="Unicode composer",
                    media_type_id=1,
                    composer="Köhler",
                    milliseconds=1,
                    unit_price=Decimal("0.99"),
                )
            )
            for stamp in (
                "2030-01-01T05:59:59.999999+00:00",
                "2030-01-01T06:00:00+00:00",
                "2030-01-02T05:59:59.999999+00:00",
                "2030-01-02T06:00:00+00:00",
            ):
                session.add(
                    Invoice(
                        invoice_date=datetime.fromisoformat(stamp),
                        customer_id=1,
                        total=Decimal("0.99"),
                    )
                )
        for op, term, matches in [
            ("contains", "KÖHLER", True),
            ("contains", "Kohler", False),
            ("does_not_contain", "KÖHLER", False),
            ("is", "KÖHLER", False),
            ("is_not", "Köhler", False),
        ]:
            items = (
                await get(
                    client,
                    f"{API}/track",
                    q="Unicode composer",
                    filter=collection_filter(("composer", op, term)),
                )
            )["items"]
            assert bool(items) is matches
        dates = await get(
            client,
            f"{API}/invoice",
            filter=collection_filter(
                ("invoice_date", "gte", "2030-01-01T00:00:00-06:00"),
                ("invoice_date", "lt", "2030-01-02T00:00:00-06:00"),
            ),
        )
        assert [row["invoiceDate"] for row in dates["items"]] == [
            "2030-01-01T06:00:00Z",
            "2030-01-02T05:59:59.999999Z",
        ]
        local_dates = await response(
            client,
            f"{UI}/invoice",
            params={
                "filter": collection_filter(
                    ("invoice_date", "gte", "2030-01-01T00:00:00"),
                    ("invoice_date", "lt", "2030-01-02T00:00:00"),
                )
            },
        )
        assert local_dates.text.count("data-grid-row") == 2
        tree = {
            "conjunction": "or",
            "children": [
                json.loads(
                    collection_filter(("country", "is", "USA"), ("support_rep_id", "is", 3))
                ),
                {"field": "country", "op": "is", "value": "Canada"},
            ],
        }
        params = {"filter": json.dumps(tree), "ordering": "-last_name", "q": "a", "page": 1}
        first = await response(client, f"{UI}/customer", params=params)
        reloaded = await response(client, str(first.url))
        assert re.findall(r"<tr data-grid-row.*?</tr>", first.text, re.S) == re.findall(
            r"<tr data-grid-row.*?</tr>", reloaded.text, re.S
        )
        bad = await client.get(
            f"{UI}/customer", params={"filter": collection_filter(("x", "is", 1))}
        )
        assert bad.status_code == 422
        actual = await get(client, f"{API}/customer", filter=json.dumps(tree), limit=100)
        expected = await sql(
            sessions,
            "SELECT customer_id FROM customer WHERE "
            "(country = 'USA' AND support_rep_id = 3) OR country = 'Canada' "
            "ORDER BY customer_id",
        )
        assert row_ids(actual, "customerId") == [row[0] for row in expected]
        sort = (await response(client, f"{UI}/track", params={"ordering": "-unit_price"})).text
        assert 'aria-sort="descending"' in sort
        rock = (await response(client, f"{UI}/rock-tracks")).text
        assert rock.count("data-grid-row") == 25
        expected = await sql(
            sessions,
            "SELECT name FROM track WHERE milliseconds > 300000 AND "
            "genre_id = 1 ORDER BY milliseconds DESC, track_id LIMIT 1",
        )
        assert expected[0][0] in rock

    run(case)


def test_C27_C28_C29_C30_C32_C33_related_records(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        for model, child, constraint, identity in [
            ("artist", "album", "artist_id", 1),
            ("album", "track", "album_id", 1),
            ("customer", "invoice", "customer_id", 1),
            ("invoice", "invoice_line", "invoice_id", 1),
            ("playlist", "playlist_track", "playlist_id", 1),
        ]:
            ids = "track_id" if child == "playlist_track" else f"{child}_id"
            expected = await sql(
                sessions,
                f"SELECT {ids} FROM {child} WHERE {constraint} = :identity ORDER BY {ids}",  # noqa: S608
                identity=identity,
            )
            detail = await response(client, f"{UI}/{model}/{identity}")
            assert f'data-child-total="{len(expected)}"' in detail.text
            assert [int(i) for i in re.findall(r'data-child-id="(\d+)"', detail.text)] == [
                row[0] for row in expected[:10]
            ]
            if len(expected) > 10:
                next_page = await response(
                    client, f"{UI}/{model}/{identity}", params={"child_page": 2}
                )
                assert [int(i) for i in re.findall(r'data-child-id="(\d+)"', next_page.text)] == [
                    row[0] for row in expected[10:20]
                ]
        customer = (await response(client, f"{UI}/customer/1")).text
        assert all(title in customer for title in ("Danh tính", "Địa chỉ", "Liên hệ"))
        album = (await response(client, f"{UI}/album/1")).text
        title = (await sql(sessions, "SELECT title FROM album WHERE album_id = 1"))[0][0]
        tab = re.search(r"<title>([^<]+)", album)
        assert tab is not None
        assert title in tab[1]
        breadcrumb = re.search(r'aria-label="Breadcrumb">(.*?)</nav>', album, re.S)
        assert breadcrumb is not None
        assert title in breadcrumb[1]
        employees = (await response(client, f"{UI}/employee")).text
        assert "Andrew Adams" in employees
        assert "/admin/employee/1" in employees
        for prefix, bad_status in [(UI, 404), (API, 422)]:
            assert (await client.get(prefix + "/artist/999999")).status_code == 404
            assert (await client.get(prefix + "/artist/nan")).status_code == bad_status
        created = await api_write(
            client,
            "POST",
            f"{API}/track",
            json={"name": "No album", "mediaTypeId": 1, "milliseconds": 60000, "unitPrice": "0.99"},
        )
        assert created.status_code == 201, created.text
        ident = created.json()["trackId"]
        assert created.json()["albumId"] is None
        page = await response(client, f"{UI}/track/{ident}/edit")
        assert 'name="album_id"' in page.text
        assert 'value="" selected' in page.text
        assert (
            await post_form(client, f"{UI}/track/{ident}/edit", {"album_id": 1})
        ).status_code == 303
        assert (
            await post_form(client, f"{UI}/track/{ident}/edit", {"album_id": ""})
        ).status_code == 303
        assert (await get(client, f"{API}/track/{ident}"))["albumId"] is None

    run(case)


def test_C34_C35_C36_C37_C38_C39_C40_C41_C42_C43_C44_C45_forms(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        artist_path = f"{UI}/artist/new"
        page = await response(client, artist_path)
        check = {
            "csrfmiddlewaretoken": token(page),
            "obox_submission": token(page, "obox_submission"),
            "name": "Motörhead 🎵 Form",
        }
        assert (await client.post(artist_path, data={"name": "missing csrf"})).status_code == 403
        first, replay = await asyncio.gather(
            client.post(artist_path, data=check), client.post(artist_path, data=check)
        )
        assert first.status_code == replay.status_code == 303, (first.text, replay.text)
        assert first.headers["location"] == replay.headers["location"]
        assert (await client.post(artist_path, data=check)).status_code == 303
        assert (
            await client.post(artist_path, data={**check, "name": "different"})
        ).status_code == 409
        created = await sql(
            sessions, "SELECT artist_id FROM artist WHERE name = :name", name=check["name"]
        )
        assert len(created) == 1
        assert created[0][0] > 275
        assert check["name"] in (await response(client, f"{UI}/artist", params={"q": "Form"})).text
        album = await response(client, f"{UI}/album/new")
        assert "AC/DC" in album.text
        assert re.search(r'name="title"[^>]*maxlength="160"', album.text)
        invalid = await post_form(client, f"{UI}/album/new", {"title": "x" * 161, "artist_id": 1})
        assert invalid.status_code == 422
        assert "x" * 161 in invalid.text
        track_path = f"{UI}/track/new"
        base = {
            "name": "🎵" * 200,
            "album_id": 1,
            "media_type_id": 1,
            "genre_id": 2,
            "composer": "João 'نور'",
            "milliseconds": 60_000,
            "bytes": 250_000,
            "unit_price": "0.99",
        }
        for updates in (
            {"unit_price": "-0.99"},
            {"unit_price": "0.999"},
            {"milliseconds": "1.5"},
            {"milliseconds": "abc"},
            {"name": "x" * 201},
        ):
            assert (await post_form(client, track_path, {**base, **updates})).status_code == 422
        assert (await post_form(client, track_path, base)).status_code == 303
        row = (
            await sql(
                sessions,
                "SELECT track_id, album_id, media_type_id, genre_id, composer, milliseconds, "
                "bytes FROM track WHERE name = :name",
                name=base["name"],
            )
        )[0]
        assert tuple(row[1:]) == (1, 1, 2, base["composer"], base["milliseconds"], base["bytes"])
        item = await get(client, f"{API}/track/{row[0]}")
        assert (item["name"], item["composer"], item["unitPrice"]) == (
            base["name"],
            base["composer"],
            "0.99",
        )
        customer = f"{UI}/customer/1/edit"
        assert (await post_form(client, customer, {"email": "invalid"})).status_code == 422
        before = (
            await sql(
                sessions,
                "SELECT first_name, last_name, company FROM customer WHERE customer_id = 1",
            )
        )[0]
        assert (
            await post_form(client, customer, {"email": " updated@example.test "})
        ).status_code == 303
        after = (
            await sql(
                sessions,
                "SELECT first_name, last_name, company, email FROM customer WHERE customer_id = 1",
            )
        )[0]
        assert tuple(after[:3]) == tuple(before)
        assert after[3] == "updated@example.test"
        employee = f"{UI}/employee/new"
        names = {"first_name": "A", "last_name": "B", "email": "", "birth_date": "2000-01-01"}
        assert 'type="date"' in (await response(client, employee)).text
        assert (
            await post_form(client, employee, {**names, "hire_date": "1999-01-01"})
        ).status_code == 422
        assert (await post_form(client, employee, {**names, "hire_date": "wat"})).status_code == 422
        assert (
            await post_form(client, employee, {**names, "hire_date": "2024-01-01"})
        ).status_code == 303
        genre = await api_write(client, "POST", f"{API}/genre", json={"name": "Delete me"})
        path = f"{UI}/genre/{genre.json()['genreId']}/delete"
        confirm = {"csrfmiddlewaretoken": token(await response(client, path))}
        assert (await client.post(path, data=confirm)).status_code == 303
        assert (await client.post(path, data=confirm)).status_code == 404
        assert (await client.get(path)).status_code == 404
        assert (await post_form(client, f"{UI}/artist/1/delete", {})).status_code == 409
        assert (await api_write(client, "DELETE", f"{API}/artist/1")).status_code == 409
        assert await sql(sessions, "SELECT album_id FROM album WHERE artist_id = 1")
        assert await sql(sessions, "SELECT artist_id FROM artist WHERE artist_id = 1")

    run(case)


def test_C46_C47_C48_C49_C50_C51_C53_C55_C64_C65_C66_rest_writes(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        root = f"{API}/artist"
        listing = await get(client, root)
        expected = await sql(sessions, "SELECT artist_id FROM artist ORDER BY artist_id LIMIT 50")
        assert row_ids(listing, "artistId") == [row[0] for row in expected]
        assert set(listing) == {"items", "limit", "offset", "hasMore", "total"}
        assert listing["total"] is None
        assert listing["hasMore"] is True
        assert (await get(client, root + "/1")) == listing["items"][0]
        created = await api_write(client, "POST", root, json={})
        assert created.status_code == 201, created.text
        path = created.headers["location"]
        assert path == f"{root}/{created.json()['artistId']}"
        assert (await get(client, path))["name"] is None
        customer = f"{API}/customer/1"
        before = await get(client, customer)
        patched = await api_write(client, "PATCH", customer, json={"company": None})
        assert patched.json() == {**before, "company": None}
        assert (await api_write(client, "PUT", customer, json={"company": None})).status_code == 422
        data = {key: value for key, value in before.items() if key != "customerId"}
        replaced = await api_write(client, "PUT", customer, json={**data, "company": None})
        assert replaced.json() == {**before, "company": None}
        assert (await api_write(client, "DELETE", path)).status_code == 204
        assert (await api_write(client, "DELETE", path)).status_code == 404
        conflict = await api_write(client, "DELETE", root + "/1")
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "resource_conflict"

        invoice = await get(client, f"{API}/invoice/1")
        assert invoice["total"] == "1.98"
        assert invoice["invoiceDate"].endswith("Z")
        malformed = await api_write(
            client, "POST", root, content="{", headers={"Content-Type": "application/json"}
        )
        assert malformed.status_code == 400
        assert malformed.json()["code"] == "malformed_json"
        assert (
            await api_write(
                client, "POST", root, content="{}", headers={"Content-Type": "text/plain"}
            )
        ).status_code == 415
        rejected = await api_write(client, "PATCH", root, json={})
        assert rejected.status_code == 405
        assert "GET" in rejected.headers["allow"]
        problem = (await client.get(f"{root}/999999")).json()
        assert set(problem) == {
            "type",
            "title",
            "status",
            "code",
            "detail",
            "instance",
            "traceId",
            "errors",
        }
        with patch.object(
            RESOURCES[Artist], "get_queryset", side_effect=RuntimeError("private detail")
        ):
            failed = await client.get(root)
        assert failed.status_code == 500
        assert failed.json()["code"] == "internal_error"
        assert "private detail" not in failed.text
        album = f"{API}/album"
        for payload, pointer in [
            ({"title": "Missing FK"}, "#/artistId"),
            ({"title": "Extra", "artistId": 1, "unknown": "x"}, "#/unknown"),
            ({"title": "Missing FK", "artistId": 999999}, "#/artistId"),
        ]:
            invalid = await api_write(client, "POST", album, json=payload)
            assert invalid.status_code == 422, invalid.text
            assert invalid.headers["content-type"].startswith("application/problem+json")
            assert pointer in [error["pointer"] for error in invalid.json()["errors"]]
        bad_fk = await post_form(
            client, f"{UI}/album/new", {"title": "Bad FK", "artist_id": 999999}
        )
        assert bad_fk.status_code == 422
        assert "Choose an available record." in bad_fk.text
        assert not await sql(sessions, "SELECT album_id FROM album WHERE title = 'Bad FK'")
        for foreign_key, time in [(None, 12345), (1, "abc")]:
            payload = {"name": "Invalid Track", "milliseconds": time, "unitPrice": "0.99"}
            form = {"name": "Invalid Track", "milliseconds": time, "unit_price": "0.99"}
            if foreign_key is not None:
                payload["mediaTypeId"] = form["media_type_id"] = foreign_key
            invalid = await api_write(client, "POST", f"{API}/track", json=payload)
            assert invalid.status_code == 422
            assert (
                "#/mediaTypeId"
                if foreign_key is None
                else "#/milliseconds" in {error["pointer"] for error in invalid.json()["errors"]}
            )
            assert (await post_form(client, f"{UI}/track/new", form)).status_code == 422

    run(case)


def test_C56_C57_C58_C59_C60_C61_C62_C63_rest_queries(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, app: FastAPI) -> None:
        tracks = f"{API}/track"
        expected = await sql(
            sessions, "SELECT track_id FROM track ORDER BY track_id LIMIT 50 OFFSET 100"
        )
        assert row_ids(await get(client, tracks, limit=50, offset=100), "trackId") == [
            r[0] for r in expected
        ]
        assert len((await get(client, tracks, limit=101))["items"]) == 100
        for params in (
            {"limit": "0"},
            {"limit": "-50"},
            {"offset": "-1"},
            {"ordering": "x"},
            {"ordering": "name backwards"},
            {"filter": collection_filter(("name", "no_such_operator", "a"))},
            {"filter": collection_filter(("unitPrice", "is", 1))},
            {"fields": "invalid"},
            {"fields": "name,name"},
            {"fields": "unit_price"},
            {"fields": ""},
        ):
            assert (await client.get(tracks, params=params)).status_code == 422, params
        selected = await get(client, tracks, fields="trackId,name,unitPrice", limit=2)
        assert all(set(row) == {"trackId", "name", "unitPrice"} for row in selected["items"])
        assert (await get(client, tracks, fields="name", limit=1))["items"] == [
            {"name": selected["items"][0]["name"]}
        ]
        schema = app.openapi()["components"]["schemas"]["TrackListItem"]
        assert "required" not in schema
        assert schema["additionalProperties"] is False
        assert set(schema["properties"]) == set((await get(client, tracks, limit=1))["items"][0])
        choices = await get(client, tracks, filter=collection_filter(("track_id", "in", [3, 2, 1])))
        assert row_ids(choices, "trackId") == [1, 2, 3]
        expected = await sql(
            sessions, "SELECT track_id FROM track WHERE album_id=1 ORDER BY track_id"
        )
        child = await get(
            client, tracks, filter=collection_filter(("album_id", "is", 1)), limit=100
        )
        assert row_ids(child, "trackId") == [r[0] for r in expected]
        artists = f"{API}/artist"
        detail = await get(
            client,
            artists,
            limit=1,
            q="iRoN",
            ordering="-name",
            filter=collection_filter(("name", "does_not_contain", "aerosmith")),
            includeTotal="true",
        )
        assert detail["total"] >= 1
        assert detail["items"]
        result = await get(
            client,
            f"{API}/customer",
            ordering="country,-last_name",
            filter=collection_filter(("country", "is", "Brazil")),
            limit=1,
            includeTotal="true",
        )
        expected = await sql(
            sessions,
            "SELECT customer_id FROM customer WHERE country='Brazil' "
            "ORDER BY last_name DESC, customer_id",
        )
        assert (result["items"][0]["customerId"], result["total"]) == (
            expected[0][0],
            len(expected),
        )

    run(case)


def test_C67_C68_input_remains_data(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        names = [
            table.name for table in Base.metadata.sorted_tables if table.name != "playlist_track"
        ]
        for name in names:
            path = f"{API}/{name}"
            total = (await get(client, path, includeTotal="true"))["total"]
            for ordering in ("invalid field name", "name,", "name,name"):
                assert (await client.get(path, params={"ordering": ordering})).status_code == 422
            assert (await client.get(f"{path}/99999999")).status_code == 404
            invalid = {"filter": collection_filter(("invalid field", "is", "value"))}
            assert (await client.get(path, params=invalid)).status_code == 422
            found = await client.get(path, params={"q": "🎵%_ fixture unmatched"})
            assert found.status_code in {200, 422}
            if found.status_code == 200:
                assert found.json()["items"] == []
            rejected = await api_write(client, "POST", path, json={"notAField": "🎵%_"})
            assert rejected.status_code == 422
            assert (await get(client, path, includeTotal="true"))["total"] == total
        markup = "<strong data-untrusted>Motörhead</strong>"
        created = await api_write(client, "POST", f"{API}/artist", json={"name": markup})
        assert created.status_code == 201
        assert created.json()["name"] == markup
        ident = created.json()["artistId"]
        targets = [
            (f"{UI}/artist", {"q": "Motörhead"}),
            (f"{UI}/artist/{ident}", {}),
            (f"{UI}/artist/{ident}/edit", {}),
            (f"{UI}/album/new", {}),
        ]
        for path, params in targets:
            rendered = (await response(client, path, params=params)).text
            assert "data-untrusted" in rendered
            assert "<strong data-untrusted>" not in rendered
            assert "&lt;strong data-untrusted&gt;" in rendered
        assert await sql(sessions, "SELECT track_id FROM playlist_track LIMIT 1")

    run(case)


def test_C69_C70_auth_and_integration(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, app: FastAPI) -> None:
        async with sessions.begin() as db:
            db.add(
                User(
                    username="chinook-admin",
                    is_superuser=True,
                    password_hash=await hash_password("acceptance user password"),
                )
            )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=str(client.base_url)
        ) as anonymous:
            home = await anonymous.get(f"{UI}/artist")
            assert home.status_code == 303
            assert "/auth/login" in home.headers["location"]
            api = await anonymous.get(f"{API}/artist")
            assert api.status_code == 401
            assert api.headers["content-type"].startswith("application/problem+json")
            login = await response(anonymous, "/auth/login")
            signed_in = await anonymous.post(
                "/auth/login",
                data={
                    "username": "chinook-admin",
                    "password": "acceptance user password",
                    "csrfmiddlewaretoken": token(login),
                },
            )
            assert signed_in.status_code == 303, signed_in.text
            cookies = signed_in.headers.get_list("set-cookie")
            assert any("HttpOnly" in cookie and "SameSite=lax" in cookie for cookie in cookies)
            form = await response(anonymous, f"{UI}/artist/new")
            masked = token(form)
            assert form.text.count('name="csrfmiddlewaretoken"') >= 1
            assert 'name="csrf_token"' not in form.text
            created = await anonymous.post(
                f"{API}/artist", json={"name": "HTML token"}, headers={"X-CSRFToken": masked}
            )
            assert created.status_code == 201, created.text
            anonymous.cookies.set("lang_pref", "vi")
            created = await anonymous.post(
                f"{API}/artist", json={"name": "Same token"}, headers={"X-CSRFToken": masked}
            )
            assert created.status_code == 201, created.text
            assert (await anonymous.get(f"{API}/artist")).status_code == 200
        assert (await get(client, "/existing")) == {"existing": True}
        assert "data-record-list" in (await response(client, f"{UI}/playlist-list")).text
        assert (await response(client, "/_static/list.js")).is_success
        assert "Related records" in (await response(client, f"{UI}/playlist/1")).text

        class Prefixed(AppConfig):
            label = "records"
            ui_prefix = "/operations"

            def ready(self) -> None:
                self.register(RESOURCES[Artist])

        host = FastAPI()

        @host.get("/host")
        async def existing_route() -> dict[str, bool]:
            return {"ready": True}

        config = Prefixed("tests")
        config.ready()
        build_runtime(
            host,
            RuntimeConfig(
                session_factory=sessions,
                api_prefix="/integration",
                principal_dependency=lambda: Principal(
                    id=1, is_authenticated=True, is_superuser=True
                ),
            ),
            app_configs=[config],
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=host), base_url="http://test"
        ) as integrated:
            assert (await get(integrated, "/host")) == {"ready": True}
            assert (await response(integrated, "/operations/artist")).is_success
            assert (await get(integrated, "/integration/records/artist/1"))["name"] == "AC/DC"
            assert (await get(integrated, "/integration/meta"))["resources"]

    run(case)


def test_M02_M04_gallery_and_list(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        first = await response(client, f"{UI}/gallery")
        assert first.text.count('class="card card-body"') == 100
        gallery = await response(client, f"{UI}/gallery", params={"q": "For Those About To Rock"})
        assert 'class="card card-body"' in gallery.text
        assert "AC/DC" in gallery.text
        assert "ratio-16x9" in gallery.text
        total = (await sql(sessions, "SELECT COUNT(*) FROM track WHERE album_id = 1"))[0][0]
        assert f"{total} tracks" in gallery.text
        result = await response(client, f"{UI}/playlist-list", params={"ordering": "name"})
        assert "data-record-list" in result.text
        expected = await sql(
            sessions,
            "SELECT playlist.playlist_id, playlist.name, "
            "COUNT(playlist_track.track_id) FROM playlist LEFT JOIN playlist_track "
            "ON playlist.playlist_id = playlist_track.playlist_id "
            "GROUP BY playlist.playlist_id, playlist.name "
            "ORDER BY playlist.name, playlist.playlist_id",
        )
        for identity, name, total in expected:
            assert f"/admin/playlist/{identity}" in result.text
            assert name in result.text
            assert f"{total} tracks" in result.text
        limited = {"x-fixture-role": "limited"}
        assert (await client.get(f"{UI}/gallery", headers=limited)).status_code == 403

    run(case)


def test_M07_M08_conditional_creation_and_prefill(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        path = f"{UI}/customer/new"
        page = await response(
            client, path, params={"country": "Brazil", "support_rep_id": 3, "unknown": "ignored"}
        )
        assert re.search(r'name="country"[^>]*value="Brazil"', page.text)
        assert 'data-condition-source="id_country"' in page.text
        assert 'value="3" selected' in page.text
        assert 'name="unknown"' not in page.text
        base = {
            "first_name": "Acceptance",
            "last_name": "Customer",
            "email": "acceptance@example.test",
        }
        assert (await post_form(client, path, {**base, "country": "USA"})).status_code == 422
        assert (
            await post_form(client, path, {**base, "country": "Brazil", "state": "bad"})
        ).status_code == 422
        assert (
            await post_form(client, path, {**base, "country": "USA", "state": "CA"})
        ).status_code == 303
        header = {"x-fixture-role": "support"}
        locked = await response(client, path, headers=header, params={"support_rep_id": 4})
        data = {"csrfmiddlewaretoken": token(locked), **base, "country": "Brazil"}
        assert (
            await client.post(path, headers=header, data={**data, "support_rep_id": 4})
        ).status_code == 403
        assert (await client.post(path, headers=header, data=data)).status_code == 303
        assert (
            await sql(
                sessions,
                "SELECT support_rep_id, state FROM customer WHERE "
                "email = 'acceptance@example.test' AND country = 'Brazil'",
            )
        )[0] == (3, None)
        assert (
            await post_form(client, path, {**base, "support_rep_id": 999999})
        ).status_code == 422

    run(case)


def test_M16_M17_M20_A03_metadata_roles_and_export(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        meta = {
            item["path"]: item["fields"] for item in (await get(client, "/v0/meta"))["resources"]
        }
        assert len(meta) == 10
        field = next(field for field in meta[f"{API}/album"] if field["name"] == "artistId")
        assert field["type"] == "int"
        assert field["relation"] == f"{API}/artist"
        assert field["requiredOnCreate"] is True
        assert field["readOnly"] is False
        visible = await response(client, "/v0/meta", headers={"x-fixture-role": "limited"})
        assert [item["path"] for item in visible.json()["resources"]] == [f"{API}/artist"]
        viewer = {"x-fixture-role": "viewer"}
        editor = {"x-fixture-role": "editor"}
        grid = await response(client, f"{UI}/artist", headers=viewer)
        assert "/artist/new" not in grid.text
        assert (
            await api_write(client, "POST", f"{API}/artist", headers=viewer, json={})
        ).status_code == 403
        record = await api_write(
            client, "POST", f"{API}/artist", headers=editor, json={"name": "Editor"}
        )
        assert record.status_code == 201
        item = record.headers["location"]
        assert (await api_write(client, "DELETE", item, headers=editor)).status_code == 403
        assert (await api_write(client, "DELETE", item)).status_code == 204
        support = {"x-fixture-role": "support"}
        expected = await sql(
            sessions, "SELECT customer_id FROM customer WHERE support_rep_id=3 ORDER BY customer_id"
        )
        rows = await response(
            client, f"{API}/customer", headers=support, params={"includeTotal": "true"}
        )
        assert row_ids(rows.json(), "customerId") == [row[0] for row in expected]
        hidden = await sql(
            sessions, "SELECT customer_id FROM customer WHERE support_rep_id <> 3 LIMIT 1"
        )
        for prefix in (UI, API):
            assert (
                await client.get(f"{prefix}/customer/{hidden[0][0]}", headers=support)
            ).status_code == 404
        invoice = f"{UI}/invoice/1/edit"
        page = await response(client, invoice, headers=support)
        assert "1.98" in page.text
        assert (
            await client.post(
                invoice,
                headers=support,
                data={"csrfmiddlewaretoken": token(page), "total": "123.45"},
            )
        ).status_code == 403
        assert (
            await api_write(
                client, "PATCH", f"{API}/invoice/1", headers=support, json={"total": "123.45"}
            )
        ).status_code == 403
        assert (await get(client, f"{API}/invoice/1"))["total"] == "1.98"

        async with sessions.begin() as db:
            db.add(
                Customer(
                    first_name="Caio",
                    last_name="CSV",
                    email="csv@example.test",
                    country="Brazil",
                    company='=1+1,"São Paulo"',
                )
            )
        params = {
            "format": "csv",
            "page": 2,
            "filter": collection_filter(("country", "is", "Brazil")),
            "ordering": "last_name",
        }
        exported = await response(client, f"{UI}/customer", params=params)
        assert exported.headers["content-type"].startswith("text/csv")
        csv_rows = list(csv.DictReader(io.StringIO(exported.text)))
        expected = await sql(
            sessions,
            "SELECT email FROM customer WHERE country='Brazil' ORDER BY last_name, customer_id",
        )
        assert [row["Email"] for row in csv_rows] == [row[0] for row in expected]
        assert not any("Fax" in row for row in csv_rows)
        company = next(row["Company"] for row in csv_rows if row["Email"] == "csv@example.test")
        assert company == '\t=1+1,"São Paulo"'

    run(case)


def test_M17_cookie_session_role_matrix(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, app: FastAPI) -> None:
        password = "acceptance role test password"  # noqa: S105
        encoded = await hash_password(password)
        async with sessions.begin() as db:
            db.add_all(
                [
                    User(
                        username=role,
                        password_hash=encoded,
                        is_superuser=role == "admin",
                        roles=[
                            Role(
                                name=role,
                                permissions=[f"admin.artist.{action}" for action in actions],
                            )
                        ],
                    )
                    for role, actions in (
                        ("viewer", ["list", "read"]),
                        ("editor", ["list", "read", "create", "update", "patch"]),
                        ("admin", []),
                    )
                ]
            )
        for role in ("viewer", "editor", "admin"):
            record = await api_write(client, "POST", f"{API}/artist", json={"name": role})
            assert record.status_code == 201, record.text
            record_id = record.json()["artistId"]
            path = f"{UI}/artist/{record_id}"
            api_path = f"{API}/artist/{record_id}"
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=str(client.base_url)
            ) as logged_in:
                page = await response(logged_in, "/auth/login")
                signed_in = await logged_in.post(
                    "/auth/login",
                    data={
                        "username": role,
                        "password": password,
                        "csrfmiddlewaretoken": token(page),
                    },
                )
                assert signed_in.status_code == 303, signed_in.text
                form = await response(logged_in, f"{UI}/artist")
                csrf = token(form)
                headers = {"X-CSRFToken": csrf}
                assert ("/artist/new" in form.text) == (role != "viewer")
                assert (await logged_in.get(api_path)).status_code == 200
                for suffix, permitted, data in (
                    (f"{UI}/artist/new", role != "viewer", {"name": "Form create"}),
                    (f"{path}/edit", role != "viewer", {"name": "Form edit"}),
                    (f"{path}/delete", role == "admin", {}),
                ):
                    form_page = await logged_in.get(suffix)
                    assert form_page.status_code == (200 if permitted else 403)
                    if suffix.endswith("delete") and permitted:
                        continue
                    if suffix.endswith("new") and permitted:
                        data["obox_submission"] = token(form_page, "obox_submission")
                    result = await logged_in.post(
                        suffix, data={"csrfmiddlewaretoken": csrf, **data}
                    )
                    assert result.status_code == (303 if permitted else 403), result.text
                for method, target, success in (
                    ("POST", f"{API}/artist", 201),
                    ("PUT", api_path, 200),
                    ("PATCH", api_path, 200),
                ):
                    result = await logged_in.request(
                        method, target, json={"name": "REST write"}, headers=headers
                    )
                    assert result.status_code == (403 if role == "viewer" else success), result.text
                result = await logged_in.delete(api_path, headers=headers)
                assert result.status_code == (204 if role == "admin" else 403), result.text
                assert (await logged_in.get("/auth/roles")).status_code == (
                    200 if role == "admin" else 403
                )

    run(case)


def test_A05_A08_analytics_sql_parity(run: Run) -> None:
    async def case(_client: Client, sessions: Sessions, app: FastAPI) -> None:
        from obox.contrib.analytics import Measure, Pivot
        from obox.contrib.analytics.schemas import PivotMatrix

        runtime = app.state.obox
        dataset = runtime.component("revenue", app_label="admin").dataset
        query = Pivot(
            rows=["billing_country", "billing_city"], values=[Measure(), Measure("sum", "total")]
        )
        async with runtime.uow(
            principal=Principal(id=1, is_authenticated=True, is_superuser=True)
        ) as ctx:
            matrix = PivotMatrix.model_validate(await dataset.aggregate(query._layout(), ctx=ctx))
        expected = await sql(
            sessions,
            "SELECT billing_country, billing_city, COUNT(*), SUM(total) "
            "FROM invoice GROUP BY billing_country, billing_city "
            "ORDER BY billing_country NULLS LAST, billing_city NULLS LAST",
        )
        assert matrix.records == sum(row[2] for row in expected)
        actual = {
            tuple(key for _, key in group): (values[0], Decimal(str(values[1])))
            for group, (values,) in zip(matrix.rows, matrix.cells, strict=True)
            if len(group) == 2
        }
        assert actual == {
            (country, city): (amount, Decimal(str(total)).quantize(Decimal("0.01")))
            for country, city, amount, total in expected
        }

    run(case)


def test_A10_custom_controls_and_restart_schema(run: Run) -> None:
    async def case(_client: Client, sessions: Sessions, _app: FastAPI) -> None:
        from obox.forms import Field, Form, Widget
        from obox.resources import ModelResource
        from obox.runtime.config import RuntimeConfig
        from obox.runtime.registration import mount_resource
        from obox.views.generic import CreateView, ModelViewSet

        from tests.chinook_models import Genre
        from tests.runtime import build_runtime

        changes: list[tuple[str, str | None]] = []

        class Genres(ModelResource[Genre]):
            model = Genre

            def prepare_write(
                self, values: dict[str, Any], obj: Genre | None, actor: Any
            ) -> dict[str, Any]:
                changes.append(("before", values.get("name")))
                return values

            async def perform_create(self, data: dict[str, Any]) -> Genre:
                result = await super().perform_create(data)
                self.on_commit(changes.append, ("after", result.name))
                return result

        class GenreForm(Form[Any]):
            field_options = {
                "name": Field(label="Custom label", widget=Widget({"data-custom-widget": True}))
            }

        class GenreCreate(CreateView[Genre]):
            form_class = GenreForm

        class GenreViews(ModelViewSet[Genre]):
            resource = Genres
            create_view = GenreCreate

        def make_app(resource: type[Any], views: type[Any] | None = None) -> FastAPI:
            service = build_runtime(
                FastAPI(),
                RuntimeConfig(
                    session_factory=sessions,
                    principal_dependency=lambda: Principal(
                        id=1, is_authenticated=True, is_superuser=True
                    ),
                ),
            )
            if views is None:
                mount_resource(service, resource, slug="genre")
            else:
                mount_resource(service, resource, slug="genre", views=views)
            return service.app

        app = make_app(Genres, GenreViews)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            initial = await response(client, "/admin/genre/new")
            assert "Custom label" in initial.text
            assert "data-custom-widget" in initial.text
            assert (
                await post_form(client, "/admin/genre/new", {"name": "Hooked"})
            ).status_code == 303
            assert changes == [("before", "Hooked"), ("after", "Hooked")]
            assert "genreAlias" not in (await get(client, "/v0/admin/genre/1"))

        class UpdatedBase(DeclarativeBase):
            pass

        class UpdatedGenre(UpdatedBase):
            __tablename__ = "genre"
            genre_id: Mapped[int] = mapped_column(primary_key=True)
            name: Mapped[str | None]
            genre_alias: Mapped[str | None]

        async with sessions.begin() as db:
            namespace = sessions.kw["bind"].get_execution_options().get("schema_translate_map")
            prefix = f'"{namespace[None]}".' if namespace else ""
            await db.execute(sa.text(f"ALTER TABLE {prefix}genre ADD COLUMN genre_alias VARCHAR"))

        restarted = make_app(UpdatedGenre)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=restarted), base_url="http://test"
        ) as client:
            assert 'name="genre_alias"' in (await response(client, "/admin/genre/new")).text
            assert "Genre alias" in (await response(client, "/admin/genre")).text
            assert (await get(client, "/v0/admin/genre/1"))["genreAlias"] is None
            schema = restarted.openapi()["components"]["schemas"]["UpdatedGenreRead"]
            assert "genreAlias" in schema["properties"]

    run(case)


async def launch_chromium(chromium: BrowserType) -> Browser:
    try:
        return await chromium.launch()
    except Error as error:
        if not os.getenv("CI") and "Executable doesn't exist at" in str(error):
            pytest.skip("Install Chromium with: uv run playwright install --only-shell chromium")
        raise


@pytest.mark.browser
def test_C09_C23_C25_M04_M07_browser_interactions(run: Run) -> None:
    async def case(client: Client, _sessions: Sessions, _app: FastAPI) -> None:
        from playwright.async_api import Route, async_playwright, expect

        async def serve(route: Route) -> None:
            request = route.request
            result = await client.request(
                request.method, request.url, content=request.post_data_buffer
            )
            await route.fulfill(
                status=result.status_code, headers=dict(result.headers), body=result.content
            )

        async with async_playwright() as playwright:
            browser = await launch_chromium(playwright.chromium)
            try:
                page = await browser.new_page()
                await page.route("http://test/**", serve)
                await page.goto("http://test/admin/album")
                menu = page.locator("[data-app-tab-menu]")
                await menu.locator("summary").click()
                assert await page.locator("thead .row-number").evaluate("""header => {
                    const { x, y, width, height } = header.getBoundingClientRect();
                    const target = document.elementFromPoint(x + width / 2, y + height / 2);
                    return Boolean(target?.closest('[data-app-tab-menu]'));
                }""")
                await menu.locator('a[href="/admin/track"]').click()
                await expect(page).to_have_url("http://test/admin/track")
                await page.locator("summary").get_by_text("Sort", exact=True).click()
                sort = page.locator('[data-order-query="ordering"]')
                await sort.locator("[data-order-field]").first.select_option("unit_price")
                await sort.locator("[data-order-direction]").first.select_option("-")
                await sort.get_by_role("button", name="Apply").click()
                await expect(page).to_have_url(re.compile(r"ordering=-unit_price"))
                await expect(page.locator('th[aria-sort="descending"]')).to_contain_text("Giá")
                await page.goto("http://test/admin/album")
                await page.locator("[data-filter-menu] summary").click()
                await page.locator("[data-filter-field]").first.select_option("artist_id")
                await page.locator("[data-filter-op]").first.select_option("is")
                await page.locator("[data-filter-value]").first.select_option(label="AC/DC")
                await page.locator("[data-filter-apply]").click()
                await expect(page.locator("[data-grid-row]")).to_have_count(2)
                query = httpx.QueryParams(
                    {
                        "q": "a",
                        "ordering": "last_name",
                        "filter": collection_filter(("country", "is", "Brazil")),
                    }
                )
                await page.goto(f"http://test/admin/customer?{query}")
                await page.locator("[data-filter-menu] summary").click()
                await page.locator("[data-filter-reset]").click()
                await expect(page).to_have_url(re.compile(r"q=a&ordering=last_name&filter=$"))

                await page.goto("http://test/admin/playlist-list")
                links = page.locator("[data-record-list] li a")
                await links.nth(0).focus()
                await page.keyboard.press("ArrowDown")
                await expect(links.nth(1)).to_be_focused()
                await page.keyboard.press("ArrowUp")
                await expect(links.nth(0)).to_be_focused()

                await page.goto("http://test/admin/customer/new?country=Brazil")
                country = page.locator('input[name="country"]')
                state = page.locator('input[name="state"]')
                await expect(country).to_have_value("Brazil")
                await expect(state).to_be_hidden()
                await country.fill("USA")
                await expect(state).to_be_visible()
                await expect(state).to_have_attribute("required", "")
                await country.fill("Canada")
                await expect(state).to_be_disabled()
            finally:
                await browser.close()

    run(case)


@pytest.mark.browser
def test_grid_scroll_loads_and_virtualizes_pages(run: Run) -> None:
    async def case(client: Client, sessions: Sessions, _app: FastAPI) -> None:
        from playwright.async_api import Route, async_playwright, expect

        total = (await sql(sessions, "SELECT COUNT(*) FROM artist"))[0][0]
        last_page = (total + 49) // 50
        pages: list[int] = []
        fail = asyncio.Event()

        async def serve(route: Route) -> None:
            url = httpx.URL(route.request.url)
            if url.params.get("grid_rows"):
                assert url.params.get("ordering") == "-name"
                pages.append(int(url.params["page"]))
                if len(pages) == 1:
                    await fail.wait()
                    await route.fulfill(status=503)
                    return
            result = await client.get(url)
            await route.fulfill(
                status=result.status_code, headers=dict(result.headers), body=result.content
            )

        async with async_playwright() as playwright:
            browser = await launch_chromium(playwright.chromium)
            try:
                page = await browser.new_page(viewport={"width": 1024, "height": 640})
                await page.route("http://test/**", serve)
                url = "http://test/admin/artist?ordering=-name"
                await page.goto(url)
                table = page.locator("[data-list-table]")
                rows = table.locator("[data-grid-row]")
                scroll = page.locator(".grid-record-scroll")
                first = table.locator('[aria-rowindex="2"]')
                status = page.locator("[data-grid-load] [role=status]")
                await expect(first).to_be_visible()
                await expect(table).to_have_attribute("aria-rowcount", str(total + 1))
                assert 0 < await rows.count() < 50
                assert not pages

                await scroll.evaluate("node => { node.scrollTop = node.scrollHeight; }")
                await expect(status).not_to_be_empty()
                await scroll.evaluate("node => node.dispatchEvent(new Event('scroll'))")
                assert pages == [2]
                fail.set()
                retry = page.locator("[data-grid-load] button")
                await expect(retry).to_be_visible()
                await retry.click()
                await expect(table.locator('[aria-rowindex="52"]')).to_have_count(1)
                await expect(first).to_have_count(0)

                for number in range(3, last_page + 1):
                    await scroll.evaluate("node => { node.scrollTop = node.scrollHeight; }")
                    start = (number - 1) * 50 + 2
                    await expect(table.locator(f'[aria-rowindex="{start}"]')).to_have_count(1)
                await expect(page.locator("a[data-grid-next]")).to_be_hidden()
                await scroll.evaluate("node => { node.scrollTop = node.scrollHeight; }")
                await expect(table.locator(f'[aria-rowindex="{total + 1}"]')).to_be_visible()
                assert pages == [2, *range(2, last_page + 1)]
                assert 0 < await rows.count() < 50
                await expect(page).to_have_url(url)

                await scroll.evaluate("node => { node.scrollTop = 0; }")
                await expect(first).to_be_visible()
                link = first.locator("a")
                await link.focus()
                await scroll.evaluate("node => { node.scrollTop = node.scrollHeight; }")
                await expect(table.locator(f'[aria-rowindex="{total + 1}"]')).to_be_visible()
                await expect(link).to_be_focused()
                await page.keyboard.press("Tab")
                await expect(table.locator('[aria-rowindex="3"] a')).to_be_focused()
            finally:
                fail.set()
                await browser.close()

    run(case)


@pytest.mark.browser
def test_grid_keeps_groups_at_page_boundaries(run: Run) -> None:
    async def case(client: Client, _sessions: Sessions, _app: FastAPI) -> None:
        from playwright.async_api import Route, async_playwright, expect

        async def serve(route: Route) -> None:
            result = await client.get(route.request.url)
            await route.fulfill(
                status=result.status_code, headers=dict(result.headers), body=result.content
            )

        async with async_playwright() as playwright:
            browser = await launch_chromium(playwright.chromium)
            try:
                page = await browser.new_page(viewport={"width": 1024, "height": 640})
                await page.route("http://test/**", serve)
                await page.goto("http://test/admin/track?group=unit_price,media_type_id")
                scroll = page.locator(".grid-record-scroll")
                root = page.locator('[data-group-depth="1"]').first
                child = page.locator('[data-group-depth="2"]').first
                await expect(child).to_be_visible()
                keys = [await group.get_attribute("data-group-key") for group in (root, child)]
                await scroll.evaluate("node => { node.scrollTop = node.scrollHeight; }")
                indices = page.locator(".row-index")
                await expect(indices.filter(has_text=re.compile("^51$"))).to_be_visible()
                for key in keys:
                    await expect(page.locator(f'[data-group-key="{key}"]')).to_have_count(0)

                await scroll.evaluate("node => { node.scrollTop = 0; }")
                group = page.locator(f'[data-group-key="{keys[0]}"] [data-group-toggle]')
                await group.click()
                await expect(group).to_have_attribute("aria-expanded", "false")
                await expect(page.locator(f'[data-group-key="{keys[1]}"]')).to_have_count(0)
                await group.click()
                await expect(page.locator(f'[data-group-key="{keys[1]}"]')).to_have_count(1)
                await expect(indices.filter(has_text=re.compile("^1$"))).to_be_visible()
                await expect(page.locator("[data-grid-load] [role=status]")).to_be_empty()

                fallback = await browser.new_page(java_script_enabled=False)
                await fallback.route("http://test/**", serve)
                await fallback.goto("http://test/admin/artist")
                await fallback.get_by_role("link", name="Next page").click()
                await expect(fallback).to_have_url("http://test/admin/artist?page=2")
                await expect(fallback.locator('[aria-rowindex="52"]')).to_have_count(1)
            finally:
                await browser.close()

    run(case)
