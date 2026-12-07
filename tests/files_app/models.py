from uuid import UUID

from obox.contrib.files import IMAGES, attachment_column
from obox.db import Base
from sqlalchemy.orm import Mapped


class Document(Base):
    title: Mapped[str]
    file_ids: Mapped[list[UUID]] = attachment_column(types=IMAGES, max_size=1024, max_count=2)
    other_files: Mapped[list[UUID]] = attachment_column()
