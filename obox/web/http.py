import json
from typing import Any

from fastapi import Request
from starlette.responses import Response

from obox.core.errors import RequestError
from obox.query.state import invalid


async def body(request: Request, *, query: bool = False) -> Any:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > 100_000:
            if query:
                raise invalid("Query body exceeds 100 KB", "$")
            raise RequestError(413, "INVALID_INPUT", "Body exceeds 100 KB")
        content.extend(chunk)
    try:
        return json.loads(content)
    except (ValueError, RecursionError) as error:
        if query:
            raise invalid("Malformed JSON body", "$") from error
        raise RequestError(422, "INVALID_INPUT", "Malformed JSON body") from error


def navigate(request: Request, path: str) -> Response:
    if request.headers.get("HX-Request") == "true":
        return Response(
            headers={
                "HX-Location": json.dumps({"path": path, "target": "#shell", "swap": "outerHTML"})
            }
        )
    return Response(status_code=303, headers={"Location": path})
