"""Authenticated page reader. The original PDF is never sent to the browser."""

import hashlib
import os
import re
import subprocess
import sys
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from flask import Response, abort, current_app, render_template, request
from sqlalchemy import DateTime, ForeignKey, String, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .access import current_user, login_required
from .models import Book, db
from .storage import CoverError, _s3_client

MAX_PDF_BYTES = 25 * 1024 * 1024
SAMPLE_KEY = "samples/mayak.pdf"


class Document(db.Model):
    __tablename__ = "documents"
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(100), unique=True)
    pages: Mapped[int]
    book: Mapped[Book] = relationship()

    @property
    def version(self):
        return hashlib.sha256(self.key.encode()).hexdigest()[:16]


class ReadingProgress(db.Model):
    __tablename__ = "reading_progress"
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True
    )
    page: Mapped[int]
    total_pages: Mapped[int]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    book: Mapped[Book] = relationship()


class Bookmark(db.Model):
    __tablename__ = "bookmarks"
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True
    )
    page: Mapped[int] = mapped_column(primary_key=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    book: Mapped[Book] = relationship()


class PdfError(ValueError):
    """Validation or storage message suitable for the editor."""


def _process_pdf(data, page=0):
    # PDFium calls cannot overlap in the same process, including Gunicorn threads.
    # Isolate parsing, restrict the runtime and keep application credentials out.
    env = {
        k: os.environ[k]
        for k in ("SystemRoot", "WINDIR", "TEMP", "TMP", "LANG")
        if k in os.environ
    }
    try:
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).with_name("pdf_worker.py")),
                str(page),
            ],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            env=env,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise PdfError(
            "Не удалось прочитать PDF. Нужен файл без пароля, от 1 до 2000 страниц."
        ) from exc


@contextmanager
def _storage(key):
    if not re.fullmatch(r"books/[a-f0-9]{32}\.pdf", key):
        raise PdfError("Некорректный ключ PDF.")
    cfg = current_app.config
    try:
        if cfg["STORAGE_BACKEND"] == "s3":
            yield _s3_client(), {"Bucket": cfg["S3_BUCKET"], "Key": key}
        elif cfg["STORAGE_BACKEND"] == "local":
            yield None, Path(cfg["COVER_DIR"]) / key
        else:
            raise PdfError("Не настроено хранилище PDF.")
    except (BotoCoreError, ClientError, OSError, CoverError) as exc:
        current_app.logger.warning("PDF storage error: %s", type(exc).__name__)
        raise PdfError("Хранилище PDF временно недоступно.") from exc


def _read(key):
    if key == SAMPLE_KEY:
        return (Path(__file__).parent / SAMPLE_KEY).read_bytes()
    with _storage(key) as (client, target):
        if client is None:
            with target.open("rb") as source:
                return source.read(MAX_PDF_BYTES)
        with closing(client.get_object(**target)["Body"]) as source:
            return source.read(MAX_PDF_BYTES)


def _discard(key):
    if not key or key == SAMPLE_KEY:
        return
    try:
        with _storage(key) as (client, target):
            if client is None:
                target.unlink(missing_ok=True)
            else:
                client.delete_object(**target)
    except PdfError:
        current_app.logger.warning("Unable to remove obsolete PDF %s", key)


@dataclass
class DocumentChange:
    old: str | None = None
    new: str | None = None

    def committed(self):
        _discard(self.old)

    def rolled_back(self):
        _discard(self.new)


def prepare_document(book, deleting=False):
    """Stage document updates with the book; retain old file until commit."""
    upload = None if deleting else request.files.get("pdf")
    remove = deleting or request.form.get("remove_pdf")
    if not upload and not remove:
        return DocumentChange()
    if upload and remove:
        raise PdfError(
            "Выберите одно действие. Загрузите новый PDF или удалите текущий."
        )
    if upload:
        data = upload.read(MAX_PDF_BYTES + 1)
        if len(data) > MAX_PDF_BYTES:
            raise PdfError("Размер PDF не должен превышать 25 МБ.")
        if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
            raise PdfError("Выберите корректный файл PDF.")
        pages = int(_process_pdf(data))

    db.session.flush()
    document = db.session.get(Document, book.id, with_for_update=True)
    change = DocumentChange(old=document.key if document else None)
    if deleting:
        return change  # The book's foreign keys cascade on deletion.
    if document:
        # A page number in an older edition may refer to a different passage.
        for model in (Bookmark, ReadingProgress):
            db.session.execute(delete(model).where(model.book_id == book.id))
        if remove:
            db.session.delete(document)
    if upload:
        if not document:
            document = Document(book_id=book.id)
            db.session.add(document)
        change.new = f"books/{uuid4().hex}.pdf"
        document.key, document.pages = change.new, pages
        with _storage(change.new) as (client, target):
            if client is None:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            else:
                client.put_object(**target, Body=data, ContentType="application/pdf")
    return change


def document_for(book_id):
    return db.session.get(Document, book_id)


def seed_reader():
    book = db.session.scalar(select(Book).filter_by(title="Маяк", author="Анна Белова"))
    if book and not document_for(book.id):
        db.session.add(Document(book_id=book.id, key=SAMPLE_KEY, pages=4))


def _document(book_id, *, locked=False):
    if book_id > 2_147_483_647:
        abort(404)
    return db.get_or_404(Document, book_id, with_for_update=locked)


@login_required
def reader(book_id):
    document = _document(book_id)
    user_id = current_user().id
    saved = db.session.get(ReadingProgress, (user_id, book_id))
    number = request.args.get("page", type=int) or (saved.page if saved else 1)
    marks = db.session.scalars(
        select(Bookmark.page)
        .filter_by(user_id=user_id, book_id=book_id)
        .order_by(Bookmark.page)
    ).all()
    return render_template(
        "reader.html",
        document=document,
        book=document.book,
        number=min(document.pages, max(1, number)),
        marks=marks,
    )


@login_required
def reader_page(book_id, page):
    document = _document(book_id)
    if not 1 <= page <= document.pages:
        abort(404)
    if request.args.get("v", document.version) != document.version:
        abort(409)
    tag = f"{document.version}-{page}"
    if request.if_none_match.contains(tag):
        response = Response(status=304)
    else:
        key = document.key
        db.session.remove()  # Release the connection before fetching and rendering.
        try:
            response = Response(_process_pdf(_read(key), page), mimetype="image/png")
        except (PdfError, OSError):
            abort(503)
    response.set_etag(tag)
    response.headers["Cache-Control"] = "private, no-cache"
    return response


@login_required
def save_reading(book_id, action):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or type(payload.get("page")) is not int:
        abort(400)
    number = payload["page"]
    document = _document(book_id, locked=True)
    if not 1 <= number <= document.pages:
        abort(400)
    if payload.get("version") != document.version:
        abort(409)
    insert = pg_insert if db.engine.dialect.name == "postgresql" else sqlite_insert
    values = {"user_id": current_user().id, "book_id": book_id, "page": number}
    now = datetime.now(UTC)
    if action == "progress":
        extra = {"total_pages": document.pages, "updated_at": now}
        query = insert(ReadingProgress).values(**values, **extra)
        query = query.on_conflict_do_update(
            index_elements=["user_id", "book_id"], set_={"page": number, **extra}
        )
    elif action == "bookmark" and isinstance(payload.get("saved"), bool):
        if payload["saved"]:
            query = (
                insert(Bookmark)
                .values(**values, updated_at=now)
                .on_conflict_do_nothing()
            )
        else:
            query = delete(Bookmark).filter_by(**values)
    else:
        abort(400)
    db.session.execute(query)
    db.session.commit()
    return {"page": number}


def register_reader(app):
    app.get("/books/<int:book_id>/read")(reader)
    app.get("/books/<int:book_id>/read/<int:page>.png")(reader_page)
    app.post("/books/<int:book_id>/read/<action>")(save_reading)
    app.jinja_env.globals["document_for"] = document_for
