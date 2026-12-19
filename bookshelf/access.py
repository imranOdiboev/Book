import hmac
import secrets
import time
from functools import wraps

from flask import (
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)


def is_admin():
    return session.get("admin_until", 0) > time.time()


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not is_admin():
            if request.method != "GET":
                abort(403)
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapper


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


def _reset_session():
    favorites = session.get("favorites", [])
    session.clear()
    session["favorites"] = favorites
    session.permanent = True


def login():
    target = next_path()
    error = None
    if request.method == "POST":
        supplied = request.form.get("password", "").encode()
        configured = current_app.config["ADMIN_PASSWORD"].encode()
        if hmac.compare_digest(configured, supplied):
            _reset_session()
            session["admin_until"] = int(time.time()) + 8 * 60 * 60
            return redirect(target, code=303)
        error = "Неверный пароль."
    return render_template(
        "login.html", error=error, next=target
    ), 401 if error else 200


def logout():
    _reset_session()
    flash("Вы вышли из режима администратора.", "success")
    return redirect(url_for("catalog"), code=303)
