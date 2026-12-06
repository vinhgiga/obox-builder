from datetime import datetime
from typing import Annotated

from obox import Schema
from pydantic import Field, StringConstraints


class ChoiceSchema(Schema):
    id: int | None = None
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class QuestionSchema(Schema):
    id: int
    text: str
    pub_date: datetime = Field(alias="pubDate")
    choices: list[ChoiceSchema] = Field(default_factory=list)
