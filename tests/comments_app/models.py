from uuid import UUID

from obox.db import Base
from sqlalchemy.orm import Mapped, mapped_column


class Entry(Base):
    id: Mapped[UUID] = mapped_column(primary_key=True)
    title: Mapped[str]
