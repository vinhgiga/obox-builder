from fastapi import FastAPI
from fastapi.testclient import TestClient

from obox.web.application import Obox


def client(app: FastAPI | Obox) -> TestClient:
    return TestClient(app)


__all__ = ["client"]
