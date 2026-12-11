from datetime import date

from obox.db import Base
from sqlalchemy.orm import Mapped


class Order(Base):
    reference: Mapped[str]
    distributor: Mapped[str]
    sales_region: Mapped[str | None]
    revenue: Mapped[int]
    paid: Mapped[bool]
    visible: Mapped[bool]
    scheduled_on: Mapped[date | None]


class ReturnRequest(Base):
    reference: Mapped[str]
    reason: Mapped[str]
    archived: Mapped[bool]
