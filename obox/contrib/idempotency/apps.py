"""Optional idempotency application."""

from obox.contrib._apps import FeatureConfig


class IdempotencyConfig(FeatureConfig):
    name = "idempotency"
    feature = "Idempotency"
    setting = "IDEMPOTENCY"
