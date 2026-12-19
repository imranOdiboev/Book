from datetime import date
from io import BytesIO

from flask import (
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    url_for,
)
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException

from .access import (
    csrf_token,
    current_user,
    is_admin,
    login,
    logout,
    next_path,
    staff_required,
    verify_csrf,
)
from .community import Favorite, favorite_ids, update_favorites
from .events import notify_book_created
from .models import Book, db
from .outbox import dispatch_inline, enqueue
from .reader import Document, PdfError, document_for, prepare_document
from .storage import CoverError, delete_cover, open_cover, save_cover

PAGE_SIZE = 10
FAVORITES_LIMIT = 100
SORTS = {
    "popular": (
        select(func.count())
        .select_from(Favorite)
        .where(Favorite.book_id == Book.id)
        .correlate(Book)
        .scalar_subquery()
        .desc(),
        Book.id.desc(),
    ),
    "new": (Book.id.desc(),),
    "title": (func.lower(Book.title), Book.id),
    "author": (func.lower(Book.author), func.lower(Book.title), Book.id),
    "year": (Book.year.desc(), Book.id.desc()),
}


def register_routes(app):
    app.before_request(verify_csrf)
    app.after_request(set_headers)
    app.context_processor(template_data)
    app.register_error_handler(HTTPException, http_error)
    app.register_error_handler(SQLAlchemyError, database_error)
    app.get("/")(catalog)
    app.get("/favorites")(favorites)
    app.get("/books/<int:book_id>")(detail)
    app.get("/books/<int:book_id>/cover")(cover)
    app.post("/books/<int:book_id>/favorite")(toggle_favorite)
    app.route("/books/new", methods=["GET", "POST"])(create_book)
    app.route("/books/<int:book_id>/edit", methods=["GET", "POST"])(edit_book)
    app.post("/books/<int:book_id>/delete")(delete_book)
    app.route("/login", methods=["GET", "POST"])(login)
    app.post("/logout")(logout)
    app.get("/healthz")(healthz)


def template_data():
    ids = favorite_ids()
    return {
        "is_admin": is_admin(),
        "favorite_ids": ids,
        "favorites_count": len(ids),
        "csrf_token": csrf_token,
        "current_year": date.today().year,
    }


def _genres():
    return db.session.scalars(select(Book.genre).distinct().order_by(Book.genre)).all()


def favorites():
    return catalog(favorites_only=True)


def catalog_query():
    q = request.args.get("q", "").strip().replace("\x00", "")[:200]
    genre = request.args.get("genre", "").strip().replace("\x00", "")[:80]
    sort = request.args.get("sort", "new")
    if sort not in SORTS:
        sort = "new"
    query = select(Book)
    if genre:
        query = query.where(Book.genre == genre)
    if q:
        query = query.where(
            or_(
                func.lower(Book.title).contains(q.lower(), autoescape=True),
                func.lower(Book.author).contains(q.lower(), autoescape=True),
            )
        )

    return query, q, genre, sort


def catalog(favorites_only=False):
    query, q, genre, sort = catalog_query()
    if favorites_only:
        query = query.where(Book.id.in_(favorite_ids()))
    total = db.session.scalar(select(func.count(Book.id)))
    count = total
    if q or genre or favorites_only:
        count = db.session.scalar(query.with_only_columns(func.count(Book.id)))
    pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(pages, request.args.get("page", 1, type=int)))
    books = db.session.scalars(
        query.order_by(*SORTS[sort]).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    ).all()
    return render_template(
        "catalog.html",
        books=books,
        readable=set(
            db.session.scalars(
                select(Document.book_id).where(
                    Document.book_id.in_([b.id for b in books])
                )
            )
        ),
        page=page,
        pages=pages,
        total=total,
        count=count,
        genres=_genres(),
        q=q,
        genre=genre,
        sort=sort,
        favorites_only=favorites_only,
    )


def _book(book_id, lock=False):
    if book_id > 2_147_483_647:
        abort(404)
    row = db.session.get(Book, book_id, with_for_update=lock)
    if row is None:
        abort(404)
    return row


def detail(book_id):
    return render_template(
        "detail.html", book=_book(book_id), document=document_for(book_id)
    )


def cover(book_id):
    key = _book(book_id).cover_key
    if not key:
        abort(404)
    if key.startswith("demo/"):
        return send_from_directory(current_app.static_folder, key)
    try:
        image = open_cover(key)
    except CoverError:
        abort(404)
    return send_file(BytesIO(image), mimetype="image/webp", etag=key)


def _wants_json():
    preferred = request.accept_mimetypes.best_match(["text/html", "application/json"])
    return preferred == "application/json"


def toggle_favorite(book_id):
    _book(book_id)
    ids = favorite_ids()
    if book_id in ids:
        ids.remove(book_id)
    elif not current_user() and len(ids) >= FAVORITES_LIMIT:
        message = f"В избранное можно добавить до {FAVORITES_LIMIT} книг."
        if _wants_json():
            return {"error": message}, 422
        flash(message, "error")
        return redirect(next_path(), code=303)
    else:
        ids.add(book_id)
    update_favorites(ids)
    if _wants_json():
        return {"favorite": book_id in ids, "favorites_count": len(ids)}
    return redirect(next_path(), code=303)


def _validate(form):
    errors = {}
    for field, label, limit in (
        ("title", "Название", 200),
        ("author", "Автор", 160),
        ("genre", "Жанр", 80),
        ("description", "Описание", 5000),
    ):
        value = form[field]
        if not value and field != "description":
            errors[field] = "Заполните это поле."
        elif len(value) > limit:
            errors[field] = f"{label} может содержать до {limit} символов."
        elif "\x00" in value:
            errors[field] = "Удалите недопустимые символы."
    year = form["year"]
    if not (
        year.isdecimal() and len(year) <= 4 and 1 <= int(year) <= date.today().year
    ):
        errors["year"] = f"Укажите год от 1 до {date.today().year}."
    return errors


def _cleanup(key):
    if key and not key.startswith("demo/"):
        try:
            delete_cover(key)
        except CoverError:
            current_app.logger.warning("Не удалось удалить обложку %s.", key)


def _save(book, form, new_cover):
    created = book is None
    if created:
        book = Book()
        db.session.add(book)
    old_cover = book.cover_key
    for field, value in form.items():
        setattr(book, field, int(value) if field == "year" else value)
    if new_cover:
        book.cover_key = new_cover
    elif request.form.get("remove_cover"):
        book.cover_key = None

    change = None
    try:
        change = prepare_document(book)
        if created:
            db.session.flush()
            jobs = enqueue(book)
        db.session.commit()
    except (SQLAlchemyError, PdfError):
        db.session.rollback()
        if change:
            change.rolled_back()
        _cleanup(new_cover)
        raise
    change.committed()

    if old_cover != book.cover_key:
        _cleanup(old_cover)
    if created:
        dispatch_inline(jobs, notify_book_created)
    flash("Книга добавлена." if created else "Изменения сохранены.", "success")
    return redirect(url_for("detail", book_id=book.id), code=303)


def _book_form(book=None):
    fields = ("title", "author", "genre", "year", "description")
    form = {field: getattr(book, field, "") for field in fields}
    errors = {}
    if request.method == "POST":
        form = {field: request.form.get(field, "").strip() for field in fields}
        errors = _validate(form)
        upload = request.files.get("cover")
        new_cover = None
        if (
            upload
            and request.content_length
            and request.content_length > 6 * 1024 * 1024
            and not request.files.get("pdf")
        ):
            abort(413)
        if upload and not errors:
            try:
                new_cover = save_cover(upload)
            except CoverError as exc:
                errors["cover"] = str(exc)
        if not errors:
            try:
                return _save(book, form, new_cover)
            except PdfError as exc:
                errors["pdf"] = str(exc)
    return render_template(
        "form.html", book=book, form=form, errors=errors, genres=_genres()
    ), 422 if errors else 200


@staff_required
def create_book():
    return _book_form()


@staff_required
def edit_book(book_id):
    return _book_form(_book(book_id, lock=request.method == "POST"))


@staff_required
def delete_book(book_id):
    book = _book(book_id, lock=True)
    old_cover = book.cover_key
    change = prepare_document(book, deleting=True)
    db.session.delete(book)
    db.session.commit()
    _cleanup(old_cover)
    change.committed()
    flash("Книга удалена.", "success")
    return redirect(url_for("catalog"), code=303)


def healthz():
    db.session.execute(select(1))
    return {"status": "ok"}


def set_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if response.mimetype in {"text/html", "application/json"}:
        response.headers["Cache-Control"] = "no-store"
    return response


def database_error(error):
    db.session.rollback()
    current_app.logger.error("Database error: %s", type(error).__name__)
    return error_response(503)


def http_error(error):
    return error_response(error.code)


def error_response(code):
    messages = {
        400: "Обновите страницу и повторите действие.",
        403: "Для этого действия войдите как администратор.",
        404: "Книга или страница не найдена.",
        405: "Этот способ обращения к странице не поддерживается.",
        413: "Обложка должна быть до 5 МБ, PDF до 25 МБ.",
        503: "Библиотека временно недоступна. Попробуйте позже.",
    }
    message = messages.get(code, "Не удалось выполнить запрос. Попробуйте ещё раз.")
    if (
        request.endpoint == "healthz"
        or request.path.startswith("/api/")
        or _wants_json()
    ):
        return {"error": message}, code
    return render_template("error.html", code=code, message=message), code
