"""Optional webhooks application."""

from obox.contrib._apps import FeatureConfig


class WebhooksConfig(FeatureConfig):
    name = "webhooks"
    feature = "Webhooks"
    setting = "WEBHOOKS"
