"""Model-driven forms, views and APIs for FastAPI and SQLAlchemy."""

from obox.application import Obox
from obox.resources import ModelResource
from obox.web.dependencies import login_required, permission_required

__version__ = "0.1.0"


def setup() -> None:
    from obox.apps import apps
    from obox.conf import settings

    apps.populate(settings.INSTALLED_APPS)


__all__ = ["ModelResource", "Obox", "login_required", "permission_required", "setup"]
