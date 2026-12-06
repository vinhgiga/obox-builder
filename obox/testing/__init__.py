from fastapi import FastAPI
from fastapi.testclient import TestClient

from obox.web.application import Obox


def client(app: FastAPI | Obox) -> TestClient:
    if isinstance(app, Obox):
        host = FastAPI()
        host.include_router(app.router)
        app = host
    return TestClient(app)


__all__ = ["client"]
