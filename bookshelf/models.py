from typing import ClassVar

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, mapped_column

db = SQLAlchemy(session_options={"expire_on_commit": False})


class Book(db.Model):
    __tablename__ = "books"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    author: Mapped[str] = mapped_column(String(160))
    genre: Mapped[str] = mapped_column(String(80), index=True)
    year: Mapped[int]
    description: Mapped[str] = mapped_column(Text, default="")
    cover_key: Mapped[str | None] = mapped_column(String(255))

    # Prevent a deleted book in a SQLite catalog from reappearing in another
    # visitor's favorites when they next open the site.
    __table_args__: ClassVar = {"sqlite_autoincrement": True}
