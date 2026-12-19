"""JSON catalog API and locally packaged Swagger UI."""

from importlib.util import find_spec
from pathlib import Path

from flask import abort, render_template, request, send_from_directory, url_for
from sqlalchemy import func

from .access import csrf_token, current_user, is_staff, staff_required
from .models import Book, db
from .outbox import dispatch_inline, enqueue
from .reader import Document, prepare_document
from .routes import PAGE_SIZE, SORTS, _book, _cleanup, _validate, catalog_query


def _item(book, pdf):
    return {
        "id": book.id,
        "title": book.title,
        "author": book.author,
        "genre": book.genre,
        "year": book.year,
        "description": book.description,
        "cover": url_for("cover", book_id=book.id) if book.cover_key else None,
        "reader": url_for("reader", book_id=book.id) if pdf else None,
        "url": url_for("detail", book_id=book.id),
    }


def api_books():
    query, _, _, sort = catalog_query()
    total = db.session.scalar(query.with_only_columns(func.count(Book.id)))
    page = max(1, request.args.get("page", 1, type=int))
    if page > 1 + total // PAGE_SIZE:
        return {"items": [], "total": total, "page": page, "size": PAGE_SIZE}
    result = db.session.execute(
        query.add_columns(Document.book_id)
        .outerjoin(Document, Book.id == Document.book_id)
        .order_by(*SORTS[sort])
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    )
    return {
        "items": [_item(b, pdf) for b, pdf in result],
        "total": total,
        "page": page,
        "size": PAGE_SIZE,
    }


def api_detail(book_id):
    return _item(_book(book_id), db.session.get(Document, book_id))


@staff_required
def api_write(book_id=None):
    if not request.is_json or not isinstance(data := request.get_json(), dict):
        abort(400)
    book = _book(book_id, lock=True) if book_id is not None else Book()
    fields = {"title", "author", "genre", "year", "description"}
    if data.keys() - fields or any(
        not isinstance(v, str) and not (k == "year" and type(v) is int)
        for k, v in data.items()
    ):
        return {"error": "Проверьте имена полей и типы значений."}, 422
    form = {key: str(data.get(key, getattr(book, key) or "")).strip() for key in fields}
    if errors := _validate(form):
        return {"error": "Проверьте поля книги.", "fields": errors}, 422
    for key, value in form.items():
        setattr(book, key, int(value) if key == "year" else value)
    db.session.add(book)
    db.session.flush()
    jobs = enqueue(book) if book_id is None else []
    db.session.commit()
    dispatch_inline(jobs)
    return api_detail(book.id), 201 if book_id is None else 200


@staff_required
def api_delete(book_id):
    book = _book(book_id, lock=True)
    old = book.cover_key
    change = prepare_document(book, deleting=True)
    db.session.delete(book)
    db.session.commit()
    change.committed()
    _cleanup(old)
    return "", 204


def api_session():
    user = current_user()
    return {
        "csrf_token": csrf_token(),
        "role": user.role if user else "guest",
        "can_edit": is_staff(),
    }


def schema():
    book = {
        "type": "object",
        "properties": {
            k: {"type": "string"} for k in ("title", "author", "genre", "description")
        },
    }
    book["properties"]["year"] = {"type": "integer", "minimum": 1}
    create = {**book, "required": ["title", "author", "genre", "year"]}
    path_id = {
        "name": "book_id",
        "in": "path",
        "required": True,
        "schema": {"type": "integer", "minimum": 1},
    }

    def operation(title, code=200, body=None):
        op = {"summary": title, "responses": {str(code): {"description": "Готово"}}}
        if code != 200 or body:
            op["description"] = (
                "Войдите на сайте как библиотекарь или администратор. Swagger добавляет X-CSRF-Token автоматически."
            )
            op["responses"]["403"] = {"description": "Нет прав на изменение каталога"}
        if body:
            op["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": body}},
            }
            op["responses"]["422"] = {"description": "Ошибка проверки полей"}
        return op

    listing = operation("Список книг")
    listing["parameters"] = [
        {"in": "query", "name": name, "schema": spec}
        for name, spec in {
            "q": {"type": "string"},
            "genre": {"type": "string"},
            "page": {"type": "integer", "minimum": 1},
            "sort": {"type": "string", "enum": list(SORTS)},
        }.items()
    ]
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "BookShelf API",
            "version": "1.0",
            "description": "Публичный каталог и управление метаданными. Для изменений используйте cookie сессии и X-CSRF-Token из GET /api/session.",
        },
        "paths": {
            "/api/books": {
                "get": listing,
                "post": operation("Добавить книгу", 201, create),
            },
            "/api/books/{book_id}": {
                "parameters": [path_id],
                "get": operation("Карточка книги"),
                "patch": operation("Изменить книгу", 200, book),
                "delete": operation("Удалить книгу", 204),
            },
            "/api/session": {"get": operation("Текущая роль и токен формы")},
            "/healthz": {"get": operation("Проверить подключение к базе")},
            "/livez": {"get": operation("Идентификатор экземпляра")},
        },
    }


def register_api(app):
    app.get("/api/books")(api_books)
    app.get("/api/books/<int:book_id>")(api_detail)
    app.post("/api/books")(api_write)
    app.patch("/api/books/<int:book_id>")(api_write)
    app.delete("/api/books/<int:book_id>")(api_delete)
    app.get("/api/session")(api_session)
    app.get("/openapi.json")(schema)

    @app.get("/docs")
    def api_docs():
        return render_template("swagger.html")

    @app.get("/docs/assets/<name>")
    def swagger_asset(name):
        if name not in ("swagger-ui.css", "swagger-ui-bundle.js", "LICENSE"):
            abort(404)
        return send_from_directory(
            Path(find_spec("swagger_ui").origin).parent / "static", name
        )
