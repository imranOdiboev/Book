"""Staff desk, statistics, bulk import and new-book feed."""

import csv
import json
from io import BytesIO, StringIO

import qrcode
import redis
from flask import (
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from .access import (
    admin_required,
    current_user,
    is_admin,
    login_required,
    staff_required,
)
from .community import ACTIVE, ADMIN_EMAIL, ROLES, Favorite, Loan, Review, User
from .models import Book, db
from .outbox import Delivery, dispatch_inline, enqueue, now
from .reader import Document, ReadingProgress
from .routes import _book, _validate


def _count(field, *filters):
    return db.session.scalar(select(func.count(field)).where(*filters))


def _genres():
    """Only public, nonpersonal aggregates are cached. Redis is optional."""
    cache = current_app.extensions.get("cache")
    key = "bookshelf:dashboard:genres:v1"
    if cache:
        try:
            if value := cache.get(key):
                return json.loads(value)
        except (redis.RedisError, ValueError):
            pass
    series = [
        [genre, n]
        for genre, n in db.session.execute(
            select(Book.genre, func.count(Book.id))
            .group_by(Book.genre)
            .order_by(func.count(Book.id).desc(), Book.genre)
            .limit(7)
        )
    ]
    if cache:
        try:
            cache.setex(key, 15, json.dumps(series))
        except redis.RedisError:
            pass
    return series


@staff_required
def dashboard():
    sections = ["summary", "loans", "import"]
    if is_admin():
        sections.extend(["users", "events"])
    section = request.args.get("tab", "summary")
    if section not in sections:
        abort(403)
    context = {"tab": section, "roles": ROLES, "primary_email": ADMIN_EMAIL}
    if section == "summary":
        genres = _genres()
        context.update(
            books_total=_count(Book.id),
            pdfs=_count(Document.book_id),
            readers=_count(User.id, User.role == "reader"),
            reviews=_count(Review.id),
            active=_count(Loan.id, Loan.status.in_(ACTIVE)),
            reading=_count(ReadingProgress.book_id),
            genres=genres,
            genre_max=genres[0][1] if genres else 1,
            popular=db.session.execute(
                select(Book, func.count(Favorite.user_id))
                .join(Favorite, Favorite.book_id == Book.id)
                .group_by(Book.id)
                .order_by(func.count(Favorite.user_id).desc(), Book.title)
                .limit(5)
            ).all(),
            latest=db.session.scalars(
                select(Review)
                .options(joinedload(Review.user), joinedload(Review.book))
                .order_by(Review.id.desc())
                .limit(5)
            ).all(),
        )
    elif section == "loans":
        context["loans"] = db.session.scalars(
            select(Loan)
            .options(joinedload(Loan.book), joinedload(Loan.user))
            .where(Loan.status.in_(ACTIVE))
            .order_by(Loan.created_at)
        ).all()
    elif section == "users":
        context["users"] = db.session.scalars(
            select(User).order_by(User.id.desc())
        ).all()
    elif section == "events":
        context["events"] = db.session.scalars(
            select(Delivery).order_by(Delivery.id.desc()).limit(100)
        ).all()
        context["mode"] = current_app.config["EVENT_MODE"]
    return render_template("dashboard.html", **context)


@admin_required
def change_role(user_id):
    member = db.get_or_404(User, user_id)
    role = request.form.get("role")
    if (
        member.email == ADMIN_EMAIL
        or member.id == current_user().id
        or role not in ROLES
    ):
        abort(403)
    member.role = role
    db.session.commit()
    flash("Роль пользователя обновлена.", "success")
    return redirect(url_for("dashboard", tab="users"), 303)


@admin_required
def retry_delivery(event_id):
    event = db.get_or_404(Delivery, event_id, with_for_update=True)
    if event.status not in {"failed", "pending"}:
        abort(409)
    event.status = "pending"
    event.attempts = 0
    event.available_at = now()
    db.session.commit()
    dispatch_inline([event])
    return redirect(url_for("dashboard", tab="events"), 303)


def _read_csv(upload):
    if not upload:
        raise ValueError("Выберите файл CSV.")
    data = upload.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("Файл должен быть не больше 1 МБ.")
    rows = csv.DictReader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    if rows.fieldnames != ["title", "author", "genre", "year", "description"]:
        raise ValueError("Проверьте заголовок по образцу CSV.")
    books = []
    seen = set()
    for line, row in enumerate(rows, 2):
        if line > 101:
            raise ValueError("За один раз можно добавить до 100 книг.")
        if None in row or None in row.values():
            raise ValueError(f"Строка {line} должна содержать пять полей.")
        data = {key: value.strip() for key, value in row.items()}
        errors = _validate(data)
        if errors:
            raise ValueError(
                f"Строка {line}, поле {next(iter(errors))}. {next(iter(errors.values()))}"
            )
        data["year"] = int(data["year"])
        key = (data["title"].lower(), data["author"].lower(), data["year"])
        if key in seen or db.session.scalar(
            select(Book.id).where(
                func.lower(Book.title) == key[0],
                func.lower(Book.author) == key[1],
                Book.year == key[2],
            )
        ):
            raise ValueError(f"Строка {line} повторяет уже существующее издание.")
        seen.add(key)
        books.append(Book(**data))
    if not books:
        raise ValueError("В файле нет книг.")
    return books


@staff_required
def import_csv():
    try:
        books = _read_csv(request.files.get("csv"))
    except (UnicodeError, csv.Error):
        flash("Нужен CSV в кодировке UTF-8 с разделителем-запятой.", "error")
    except ValueError as exc:
        flash(str(exc), "error")
    else:
        db.session.add_all(books)
        db.session.flush()
        jobs = [job for book in books for job in enqueue(book)]
        db.session.commit()
        dispatch_inline(jobs)
        flash(f"Добавлено книг — {len(books)}.", "success")
        return redirect(url_for("catalog"), 303)
    return redirect(url_for("dashboard", tab="import"), 303)


def qr(book_id):
    book = _book(book_id)
    address = url_for("detail", book_id=book.id, _external=True)
    output = BytesIO()
    qrcode.make(address, box_size=7).save(output, format="PNG")
    output.seek(0)
    return send_file(output, mimetype="image/png")


def _news():
    return (
        select(Delivery, Book)
        .join(Book, Book.id == Delivery.book_id)
        .where(Delivery.target != "telegram", Delivery.status == "sent")
        .order_by(Delivery.id.desc())
    )


@login_required
def inbox():
    news = db.session.execute(_news().limit(30)).all()
    if news:
        session["last_news"] = news[0][0].id
    return render_template("inbox.html", news=news)


def register_dashboard(app):
    if app.config["REDIS_URL"]:
        app.extensions["cache"] = redis.Redis.from_url(
            app.config["REDIS_URL"],
            socket_connect_timeout=0.25,
            socket_timeout=0.3,
            retry_on_timeout=False,
        )
    app.get("/admin")(dashboard)
    app.post("/admin/users/<int:user_id>/role")(change_role)
    app.post("/admin/events/<int:event_id>/retry")(retry_delivery)
    app.post("/admin/import")(import_csv)
    app.get("/books/<int:book_id>/qr.png")(qr)
    app.get("/notifications")(inbox)

    @app.context_processor
    def unread_news():
        unread = False
        if current_user() and request.endpoint != "inbox":
            unread = (
                db.session.scalar(
                    _news()
                    .with_only_columns(Delivery.id)
                    .where(Delivery.id > session.get("last_news", 0))
                    .limit(1)
                )
                is not None
            )
        return {"has_news": unread}
