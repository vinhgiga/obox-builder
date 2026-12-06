from fastapi.testclient import TestClient

from obox.core.application import Obox


def client(app: Obox) -> TestClient:
    return TestClient(app)


__all__ = ["client"]
