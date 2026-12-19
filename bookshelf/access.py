import hmac
import secrets
import time
from functools import wraps

from flask import (
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import select
from werkzeug.security import check_password_hash

from .models import db


def current_user():
    from .community import User

    if "active_user" not in g:
        g.active_user = None
        if session.get("user_id") and session.get("user_until", 0) > time.time():
            g.active_user = db.session.get(User, session["user_id"])
    return g.active_user


def is_admin():
    user = current_user()
    return user is not None and user.role == "admin"


def is_staff():
    user = current_user()
    return user is not None and user.role in {"admin", "librarian"}


def _require(permission):
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if not permission():
                if request.method == "GET" and not current_user():
                    return redirect(
                        url_for("login", next=request.full_path.rstrip("?"))
                    )
                abort(403)
            return view(*args, **kwargs)

        return wrapper

    return decorator


login_required = _require(current_user)
staff_required = _require(is_staff)
admin_required = _require(is_admin)


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def verify_csrf():
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    expected = session.get("csrf_token")
    supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
    if not expected or not hmac.compare_digest(expected.encode(), supplied.encode()):
        abort(400)


def next_path():
    target = request.form.get("next") or request.args.get("next", "")
    if (
        target.startswith("/")
        and not target.startswith("//")
        and "\\" not in target
        and target.isprintable()
    ):
        return target
    return url_for("catalog")


def sign_in(user):
    from .community import favorite_ids, update_favorites

    guest_favorites = set(session.get("favorites", []))
    session.clear()
    session.permanent = True
    session["user_id"] = user.id
    session["user_until"] = (
        int(time.time()) + (8 if user.role != "reader" else 720) * 3600
    )
    g.active_user = user
    if guest_favorites:
        update_favorites(favorite_ids() | guest_favorites)


def login():
    from .community import ADMIN_EMAIL, User

    target = next_path()
    error = None
    email = request.form.get("email", "").strip().lower()
    if request.method == "POST":
        password = request.form.get("password", "")
        address = email or ADMIN_EMAIL
        user = None
        if len(address) <= 254 and "\x00" not in address:
            user = db.session.scalar(select(User).where(User.email == address))
        if user and check_password_hash(user.password_hash, password):
            sign_in(user)
            return redirect(target, code=303)
        error = "Неверная почта или пароль."
    return render_template(
        "login.html", error=error, next=target, email=email
    ), 401 if error else 200


def logout():
    session.clear()
    g.active_user = None
    flash("Вы вышли из аккаунта.", "success")
    return redirect(url_for("catalog"), code=303)
