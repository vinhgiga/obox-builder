import pytest
from obox.apps.registry import ModelRoute, Registry, Route
from obox.conf import Settings
from obox.core.principal import SUPERUSER_PERMISSION, Principal


def test_principal_uses_three_part_permissions() -> None:
    model_permission = "polls.question.read"
    malformed = {
        "obox.superuser",
        "polls..read",
        "polls.question.read.extra",
        "polls.question.read-all",
    }
    member = Principal(
        1, "reader", permissions=frozenset({model_permission, SUPERUSER_PERMISSION, *malformed})
    )
    admin = Principal(2, "admin", is_superuser=True)

    assert member.has_perm(model_permission)
    assert not member.has_perm(SUPERUSER_PERMISSION)
    assert admin.has_perm(SUPERUSER_PERMISSION)
    assert not any(member.has_perm(name) or admin.has_perm(name) for name in malformed)


def test_registry_rejects_malformed_route_permissions() -> None:
    registry = Registry(Settings(apps=[], _env_file=None))
    with pytest.raises(ValueError, match=r"expected service\.resource\.action"):
        registry.add_route(Route("GET", "/bad-permission", "api", "read", "bad.read"))


def test_model_route_cannot_claim_framework_permission(framework) -> None:
    registry = framework.registry
    with pytest.raises(ValueError, match="reserved for the framework"):
        registry.add_route(
            ModelRoute("GET", "/model", "api", "read", SUPERUSER_PERMISSION, page=registry.pages[0])
        )
