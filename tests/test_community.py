from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import select
from werkzeug.security import check_password_hash

from bookshelf import Book, create_app, db
from bookshelf.community import Loan, Review, User

PERSON = {"name": "Мария", "email": "maria@example.com", "password": "x-test-account"}


@pytest.fixture
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SEED_DEMO": False,
            "SESSION_COOKIE_SECURE": False,
            "SECRET_KEY": "test-key",
            "ADMIN_PASSWORD": "test-admin",
            "COVER_DIR": tmp_path,
            "STORAGE_BACKEND": "local",
            "FUNCTION_URL": "",
            "REDIS_URL": "",
        }
    )
    with app.app_context():
        db.session.add_all(
            [
                Book(title="Лес", genre="Повесть", author="Автор", year=2015),
                Book(title="Ручей", genre="Повесть", author="Другая", year=2016),
                Book(title="Город", genre="Поэзия", author="Поэт", year=2017),
            ]
        )
        db.session.commit()
    return app


def post(client, path, **fields):
    with client.session_transaction() as state:
        fields["csrf_token"] = state["csrf_token"]
    return client.post(path, data=fields)


def register(app, email=PERSON["email"]):
    client = app.test_client()
    assert client.get("/register").status_code == 200
    assert (
        post(
            client, "/register", **{**PERSON, "email": email}, role="admin"
        ).status_code
        == 303
    )
    assert client.get("/profile").status_code == 200
    return client


def test_registration_identity_and_favorites(app):
    client = app.test_client()
    assert client.get("/profile").status_code == 302
    client.get("/")
    post(client, "/books/1/favorite")
    assert post(client, "/register", **PERSON, confirm="typo").status_code == 422
    assert post(client, "/register", **PERSON, role="admin").location == "/profile"
    assert "Лес" in client.get("/favorites").text
    page = client.get("/profile").text
    assert "Мария" in page and "Ручей" in page
    assert page.index("Ручей") < page.index("Город")
    assert client.get("/books/new").status_code == 403
    with app.app_context():
        user = db.session.scalar(select(User).filter_by(email=PERSON["email"]))
        assert user.role == "reader"
        assert check_password_hash(user.password_hash, PERSON["password"])
    post(client, "/logout")
    assert "Лес" not in client.get("/favorites").text
    client.get("/register")
    assert post(client, "/register", **PERSON).status_code == 422
    other = app.test_client()
    other.get("/login")
    assert post(other, "/login", **PERSON).status_code == 303
    assert "Лес" in other.get("/favorites").text
    post(other, "/books/1/favorite")
    assert "Лес" not in other.get("/favorites").text


def test_profile_avatar_and_private_email(app):
    user = register(app)
    upload = BytesIO()
    Image.new("RGB", (36, 36), "blue").save(upload, "PNG")
    upload.seek(0)
    post(user, "/profile", name="Наташа", avatar=(upload, "picture.png"))
    assert "Наташа" in user.get("/profile").text
    with app.app_context():
        uid = db.session.scalar(select(User.id).filter_by(email=PERSON["email"]))
    avatar = f"/users/{uid}/avatar"
    assert user.get(avatar).mimetype == "image/webp"
    post(user, "/profile", remove_avatar="1")
    assert user.get(avatar).status_code == 404


def test_review_ownership_and_average(app):
    first = register(app)
    other = register(app, "other@example.com")
    post(first, "/books/1/review", rating=5, text="Отлично")
    post(first, "/books/1/review", rating=4, text="Хорошо")
    post(other, "/books/1/review", rating=3)
    post(other, "/books/1/review", rating=6)
    with app.app_context():
        entries = db.session.scalars(select(Review).order_by(Review.id)).all()
        assert [r.rating for r in entries] == [4, 3]
    assert post(other, "/reviews/1/delete").status_code == 403
    detail = other.get("/books/1").text
    assert PERSON["email"] not in detail
    assert "Хорошо" in detail and "3.5" in detail
    assert post(first, "/reviews/1/delete").status_code == 303
    assert "Хорошо" not in other.get("/books/1").text


def test_one_active_loan_and_staff_permissions(app):
    first = register(app)
    other = register(app, "other@example.com")
    path = "/books/1/loan/"
    assert post(first, path + "reserve").status_code == 303
    assert post(other, path + "borrow").status_code == 403
    post(first, path + "cancel")
    post(first, path + "reserve")
    post(first, path + "borrow", loan_id=1)
    with app.app_context():
        assert db.session.get(Loan, 2).status == "reserved"
    post(first, path + "borrow")
    assert post(other, path + "return").status_code == 403
    assert "Вернуть до" in first.get("/profile").text
    with app.app_context():
        librarian = db.session.scalar(select(User).filter_by(email="other@example.com"))
        librarian.role = "librarian"
        db.session.commit()
    assert other.get("/books/new").status_code == 200
    assert post(other, path + "return").status_code == 303
    post(other, path + "borrow")
    with app.app_context():
        assert db.session.scalars(select(Loan.status).order_by(Loan.id)).all() == [
            "cancelled",
            "returned",
            "borrowed",
        ]
