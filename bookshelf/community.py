"""Accounts, saved books, reviews and circulation of individual titles."""

import re
from datetime import UTC, datetime, timedelta
from io import BytesIO

from flask import (
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    delete,
    or_,
    select,
)
from sqlalchemy import text as sql_text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Mapped, joinedload, mapped_column, relationship
from werkzeug.security import check_password_hash, generate_password_hash

from .access import current_user, is_staff, login_required, next_path, sign_in
from .models import Book, db
from .storage import CoverError, delete_cover, open_cover, save_cover

ADMIN_EMAIL = "admin@bookshelf.local"
ROLES = {"reader": "Читатель", "librarian": "Библиотекарь", "admin": "Администратор"}
ACTIVE = ("reserved", "borrowed")
_ACTIVE_FILTER = sql_text("status IN ('reserved', 'borrowed')")


def utcnow():
    return datetime.now(UTC)


class User(db.Model):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('reader','librarian','admin')"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(254), unique=True)
    role: Mapped[str] = mapped_column(String(16), default="reader")
    password_hash: Mapped[str] = mapped_column(String(255))
    avatar_key: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )

    @property
    def initials(self):
        return "".join(part[0] for part in self.name.split()[:2]).upper()


class Favorite(db.Model):
    __tablename__ = "favorites"
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True
    )


class Review(db.Model):
    __tablename__ = "reviews"
    __table_args__ = (
        UniqueConstraint("book_id", "user_id"),
        CheckConstraint("rating BETWEEN 1 AND 5"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"))
    rating: Mapped[int]
    text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    user: Mapped[User] = relationship()
    book: Mapped[Book] = relationship()


class Loan(db.Model):
    __tablename__ = "loans"
    __table_args__ = (
        CheckConstraint("status IN ('reserved','borrowed','returned','cancelled')"),
        Index(
            "one_active_loan",
            "book_id",
            unique=True,
            postgresql_where=_ACTIVE_FILTER,
            sqlite_where=_ACTIVE_FILTER,
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user: Mapped[User] = relationship()
    book: Mapped[Book] = relationship()


def bootstrap_admin():
    """Called under the schema initialization lock. No public admin registration."""
    user = db.session.scalar(select(User).where(User.email == ADMIN_EMAIL))
    password = current_app.config["ADMIN_PASSWORD"]
    if not user:
        user = User(
            name="Администратор",
            email=ADMIN_EMAIL,
            role="admin",
            password_hash=generate_password_hash(password),
        )
        db.session.add(user)
    elif not check_password_hash(user.password_hash, password):
        user.password_hash = generate_password_hash(password)


def favorite_ids():
    user = current_user()
    if user:
        if "account_favorites" not in g:
            # Serialize the read-modify-write cycle across the application VMs.
            if request.method == "POST":
                db.session.execute(
                    select(User.id).where(User.id == user.id).with_for_update()
                )
            g.account_favorites = set(
                db.session.scalars(
                    select(Favorite.book_id).where(Favorite.user_id == user.id)
                )
            )
        return g.account_favorites.copy()
    stored = set(session.get("favorites", []))
    if not stored:
        return set()
    existing = set(db.session.scalars(select(Book.id).where(Book.id.in_(stored))))
    if existing != stored:
        session["favorites"] = sorted(existing)
    return existing


def update_favorites(ids):
    user = current_user()
    if not user:
        session["favorites"] = sorted(ids)
        session.permanent = True
        return
    current = favorite_ids()
    desired = set(db.session.scalars(select(Book.id).where(Book.id.in_(ids))))
    if removed := current - desired:
        db.session.execute(
            delete(Favorite).where(
                Favorite.user_id == user.id, Favorite.book_id.in_(removed)
            )
        )
    for book_id in desired - current:
        db.session.add(Favorite(user_id=user.id, book_id=book_id))
    db.session.commit()
    g.account_favorites = desired


def register():
    if current_user():
        return redirect(url_for("profile"))
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    target = next_path() if request.values.get("next") else url_for("profile")
    error = None
    if request.method == "POST":
        if not 1 <= len(name) <= 80 or not name.isprintable():
            error = "Введите имя длиной до 80 символов."
        elif (
            len(email) > 254
            or not email.isprintable()
            or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email)
        ):
            error = "Введите корректный адрес электронной почты."
        elif not 8 <= len(password) <= 128 or not password.strip():
            error = "Используйте пароль от 8 до 128 символов."
        elif password != request.form.get("confirm", password):
            error = "Пароли не совпадают."
        else:
            user = User(
                name=name, email=email, password_hash=generate_password_hash(password)
            )
            db.session.add(user)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                error = "Этот адрес уже зарегистрирован. Войдите в аккаунт."
            else:
                sign_in(user)
                flash("Аккаунт создан.", "success")
                return redirect(target, code=303)
    return render_template(
        "register.html", next=target, name=name, email=email, error=error
    ), 422 if error else 200


def avatar_url(user):
    if user.avatar_key:
        return url_for("avatar", user_id=user.id, v=user.avatar_key)
    return None


def avatar(user_id):
    user = db.get_or_404(User, user_id)
    if not user.avatar_key:
        abort(404)
    try:
        data = open_cover(user.avatar_key)
    except CoverError:
        abort(404)
    return send_file(BytesIO(data), mimetype="image/webp", etag=user.avatar_key)


def _discard_avatar(key):
    if key:
        try:
            delete_cover(key)
        except CoverError:
            current_app.logger.warning("Не удалось удалить аватар.")


@login_required
def edit_profile():
    user = current_user()
    name = request.form.get("name", user.name).strip()
    if not 1 <= len(name) <= 80 or not name.isprintable():
        flash("Введите имя длиной до 80 символов.", "error")
        return redirect(url_for("profile"), code=303)
    old = user.avatar_key
    upload = request.files.get("avatar")
    if upload:
        try:
            user.avatar_key = save_cover(upload)
        except CoverError as exc:
            flash(str(exc), "error")
            return redirect(url_for("profile"), code=303)
    elif request.form.get("remove_avatar"):
        user.avatar_key = None
    user.name = name
    new = user.avatar_key
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        if new != old:
            _discard_avatar(new)
        raise
    if old != new:
        _discard_avatar(old)
    flash("Профиль обновлён.", "success")
    return redirect(url_for("profile"), code=303)


def recommend(book=None, user=None):
    query = select(Book)
    if book:
        query = query.where(
            Book.id != book.id,
            or_(Book.genre == book.genre, Book.author == book.author),
        )
        query = query.order_by((Book.author == book.author).desc())
    elif user:
        from .reader import ReadingProgress

        known = (
            select(Favorite.book_id)
            .where(Favorite.user_id == user.id)
            .union(
                select(ReadingProgress.book_id).where(
                    ReadingProgress.user_id == user.id
                ),
                select(Review.book_id).where(
                    Review.user_id == user.id, Review.rating >= 4
                ),
                select(Loan.book_id).where(
                    Loan.user_id == user.id, Loan.status != "cancelled"
                ),
            )
        )
        genres = select(Book.genre).where(Book.id.in_(known))
        query = query.where(Book.id.not_in(known)).order_by(
            Book.genre.in_(genres).desc()
        )
    return db.session.scalars(query.order_by(Book.id.desc()).limit(4)).all()


@login_required
def profile():
    from .reader import Bookmark, ReadingProgress

    account = current_user()

    def history(model):
        return db.session.scalars(
            select(model)
            .where(model.user_id == account.id)
            .options(joinedload(model.book))
            .order_by(model.updated_at.desc())
        ).all()

    return render_template(
        "profile.html",
        readings=history(ReadingProgress),
        bookmarks=history(Bookmark),
        loans=history(Loan),
        roles=ROLES,
        suggested=recommend(user=account),
        saved=db.session.scalars(
            select(Book)
            .join(Favorite)
            .where(Favorite.user_id == account.id)
            .order_by(Book.id.desc())
            .limit(4)
        ).all(),
        reviews=db.session.scalars(
            select(Review)
            .where(Review.user_id == account.id)
            .options(joinedload(Review.book))
            .order_by(Review.created_at.desc())
        ).all(),
    )


def _active(book_id):
    return db.session.scalar(
        select(Loan).where(Loan.book_id == book_id, Loan.status.in_(ACTIVE))
    )


def community_detail(book):
    reviews = db.session.scalars(
        select(Review)
        .options(joinedload(Review.user))
        .where(Review.book_id == book.id)
        .order_by(Review.created_at.desc())
    ).all()
    account = current_user()
    mine = next((r for r in reviews if account and r.user_id == account.id), None)
    average = sum(r.rating for r in reviews) / len(reviews) if reviews else None
    return {
        "reviews": reviews,
        "mine": mine,
        "average": average,
        "loan": _active(book.id),
        "related": recommend(book=book),
    }


@login_required
def save_review(book_id):
    db.get_or_404(Book, book_id)
    rating = request.form.get("rating", type=int)
    text = request.form.get("text", "").strip()
    if rating not in range(1, 6) or len(text) > 2000 or "\x00" in text:
        flash("Выберите оценку от 1 до 5 и напишите не более 2000 символов.", "error")
    else:
        account = current_user()
        review = db.session.scalar(
            select(Review).filter_by(book_id=book_id, user_id=account.id)
        )
        if not review:
            review = Review(book_id=book_id, user_id=account.id)
            db.session.add(review)
        review.rating, review.text = rating, text
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("Отзыв уже сохранён. Обновите страницу.", "error")
        else:
            flash("Отзыв сохранён.", "success")
    return redirect(url_for("detail", book_id=book_id, _anchor="reviews"), code=303)


@login_required
def delete_review(review_id):
    review = db.get_or_404(Review, review_id)
    if review.user_id != current_user().id and not is_staff():
        abort(403)
    book_id = review.book_id
    db.session.delete(review)
    db.session.commit()
    flash("Отзыв удалён.", "success")
    return redirect(url_for("detail", book_id=book_id, _anchor="reviews"), code=303)


@login_required
def loan_action(book_id, action):
    if action not in {"reserve", "borrow", "return", "cancel"}:
        abort(404)
    db.get_or_404(Book, book_id, with_for_update=True)
    user = current_user()
    loan = _active(book_id)
    target = url_for("detail", book_id=book_id, _anchor="loan")
    if request.form.get("next"):
        target = next_path()
    # A reservation may have been cancelled and replaced since the page loaded.
    expected = request.form.get("loan_id")
    if expected is not None and expected != str(loan.id if loan else 0):
        flash("Статус книги уже изменился. Проверьте доступность.", "error")
        return redirect(target, code=303)
    if not loan and action in {"reserve", "borrow"}:
        loan = Loan(book_id=book_id, user_id=user.id, status="reserved")
        db.session.add(loan)
    elif loan and loan.user_id != user.id and not is_staff():
        abort(403)
    elif not loan or (loan.status, action) not in {
        ("reserved", "borrow"),
        ("reserved", "cancel"),
        ("borrowed", "return"),
    }:
        flash("Статус книги уже изменился. Проверьте доступность.", "error")
        return redirect(target, code=303)

    loan.status = {
        "reserve": "reserved",
        "borrow": "borrowed",
        "return": "returned",
        "cancel": "cancelled",
    }[action]
    if action == "borrow":
        loan.due_at = utcnow() + timedelta(days=14)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("Книгу уже успели взять. Обновите страницу.", "error")
    else:
        flash(
            {
                "reserve": "Книга забронирована.",
                "borrow": "Книга выдана на 14 дней.",
                "return": "Книга возвращена.",
                "cancel": "Бронь отменена.",
            }[action],
            "success",
        )
    return redirect(target, code=303)


def register_community(app):
    app.route("/register", methods=["GET", "POST"])(register)
    app.get("/profile")(profile)
    app.post("/profile")(edit_profile)
    app.get("/users/<int:user_id>/avatar")(avatar)
    app.post("/books/<int:book_id>/review")(save_review)
    app.post("/reviews/<int:review_id>/delete")(delete_review)
    app.post("/books/<int:book_id>/loan/<action>")(loan_action)
    app.context_processor(
        lambda: {
            "user": current_user(),
            "is_staff": is_staff(),
            "avatar_url": avatar_url,
            "community_detail": community_detail,
        }
    )
