from pydantic import BaseModel, ConfigDict

from obox.schema.choices import TextChoices


class Schema(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


__all__ = ["Schema", "TextChoices"]
