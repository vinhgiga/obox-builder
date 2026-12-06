from datetime import datetime

from obox.db import Base, fk
from sqlalchemy.orm import Mapped, mapped_column, relationship


class Question(Base):
    text: Mapped[str]
    pub_date: Mapped[datetime] = mapped_column(index=True)
    choices: Mapped[list["Choice"]] = relationship(back_populates="question")


class Choice(Base):
    text: Mapped[str]
    votes: Mapped[int] = mapped_column(default=0)
    question_id: Mapped[int] = fk(Question)
    question: Mapped[Question] = relationship(back_populates="choices")
