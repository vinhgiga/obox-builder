from datetime import datetime

from obox.db import Base, fk
from sqlalchemy import JSON, Column, ForeignKey, Integer, Table
from sqlalchemy.orm import Mapped, mapped_column, relationship

article_tags = Table(
    "fixture_app_article_tag",
    Base.metadata,
    Column("article_id", Integer, ForeignKey("fixture_app_article.id"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("fixture_app_tag.id"), primary_key=True),
)


class Author(Base):
    display_name: Mapped[str]
    articles: Mapped[list["Article"]] = relationship(back_populates="author")


class Article(Base):
    title: Mapped[str]
    created_at: Mapped[datetime]
    secret: Mapped[str] = mapped_column(default="hidden")
    score: Mapped[int] = mapped_column(server_default="0")
    keywords: Mapped[list[str]] = mapped_column(JSON, default=list)
    author_id: Mapped[int] = fk(Author)
    author: Mapped[Author] = relationship(back_populates="articles")
    tags: Mapped[list["Tag"]] = relationship(secondary=article_tags, back_populates="articles")


class Tag(Base):
    label: Mapped[str]
    articles: Mapped[list[Article]] = relationship(
        secondary=article_tags,
        back_populates="tags",
    )


class Notice(Base):
    title_text: Mapped[str]
    internal_text: Mapped[str] = mapped_column(default="private")


class Kit(Base):
    category: Mapped[str | None] = mapped_column(nullable=True)
    code: Mapped[str] = mapped_column(unique=True)
    location: Mapped[str]
    status: Mapped[str] = mapped_column(default="OK")
