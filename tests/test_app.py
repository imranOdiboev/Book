from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError

from bookshelf import Book, create_app, db

BOOK = {
    "title": "Старый маяк",
    "author": "Анна Белова",
    "genre": "Повесть",
    "year": 2020,
    "description": "На берегу моря.",
}
JSON = {"Accept": "application/json"}


@pytest.fixture
def config(tmp_path):
    return {
        "TESTING": True,
        "SECRET_KEY": "test-key",
        "ADMIN_PASSWORD": "пароль",
        "SESSION_COOKIE_SECURE": False,
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SEED_DEMO": False,
        "COVER_DIR": tmp_path / "covers",
        "STORAGE_BACKEND": "local",
        "FUNCTION_URL": "",
    }


@pytest.fixture
def app(config):
    return create_app(config)


@pytest.fixture
def client(app):
    client = app.test_client()
    assert client.get("/login").status_code == 200
    return client


def post(client, path, data=None, **options):
    with client.session_transaction() as state:
        token = state["csrf_token"]
    return client.post(path, data={"csrf_token": token, **(data or {})}, **options)


@pytest.fixture
def admin(client):
    page = post(client, "/login", {"password": "пароль"}, follow_redirects=True)
    assert page.status_code == 200
    assert client.get("/books/new").status_code == 200
    return client


def image():
    stream = BytesIO()
    Image.new("RGB", (50, 75), "green").save(stream, "PNG")
    stream.seek(0)
    return stream, "cover.png"


def test_fresh_app_and_permissions(client):
    assert client.get("/healthz").json == {"status": "ok"}
    assert client.get("/").status_code == 200
    assert client.get("/books/1").status_code == 404
    assert client.get("/books/new").location.startswith("/login?next=")
    assert post(client, "/books/new", BOOK).status_code == 403
    assert post(client, "/books/1/edit", BOOK).status_code == 403
    assert post(client, "/books/1/delete").status_code == 403
    assert client.post("/login", data={"password": "пароль"}).status_code == 400
    assert post(client, "/login", {"password": "нет"}).status_code == 401
    login = post(client, "/login", {"password": "пароль", "next": "//example.org"})
    assert login.location == "/"
    client.get("/")
    assert client.post("/books/new", data=BOOK).status_code == 400
    assert post(client, "/logout").status_code == 303
    assert client.get("/books/new").status_code == 302


def test_admin_crud_covers_and_notification(app, admin, monkeypatch):
    events = []

    def on_create(book):
        assert not db.session().in_transaction()
        events.append(book.id)

    monkeypatch.setattr("bookshelf.routes.notify_book_created", on_create)
    path = post(admin, "/books/new", {**BOOK, "cover": image()}).location
    assert path == "/books/1"
    assert BOOK["description"] in admin.get(path).text
    assert BOOK["author"] in admin.get(f"{path}/edit").text
    assert admin.get(f"{path}/cover").mimetype == "image/webp"
    directory = app.config["COVER_DIR"]
    original = next(directory.iterdir())
    edit = {**BOOK, "title": "Новый маяк", "cover": image()}
    assert post(admin, f"{path}/edit", edit).location == path
    assert edit["title"] in admin.get(path).text
    assert not original.exists() and len(list(directory.iterdir())) == 1
    post(admin, f"{path}/edit", {**BOOK, "remove_cover": "on"})
    assert admin.get(f"{path}/cover").status_code == 404
    assert not list(directory.iterdir())
    post(admin, f"{path}/edit", {**BOOK, "cover": image()})
    assert post(admin, f"{path}/delete").location == "/"
    assert admin.get(path).status_code == 404
    assert not list(directory.iterdir())
    assert events == [1]


def test_invalid_input_never_persists(app, admin):
    for data in (
        {"author": " "},
        {"title": "я" * 201},
        {"genre": ""},
        {"year": "текст"},
        {"year": 9999},
        {"description": "а" * 5001},
        {"cover": (BytesIO(b"invalid"), "file.jpg")},
    ):
        response = post(admin, "/books/new", {**BOOK, **data})
        assert response.status_code == 422
    large = BytesIO(b"x" * app.config["MAX_CONTENT_LENGTH"]), "large.jpg"
    assert post(admin, "/books/new", {**BOOK, "cover": large}).status_code == 413
    with app.app_context():
        assert db.session.scalar(select(func.count(Book.id))) == 0


def test_failed_commit_removes_new_cover(app, admin, monkeypatch):
    def fail():
        raise SQLAlchemyError("database temporarily unavailable")

    monkeypatch.setattr(db.session, "commit", fail)
    result = post(admin, "/books/new", {**BOOK, "cover": image()})
    assert result.status_code == 503
    assert not list(app.config["COVER_DIR"].iterdir())


def test_search_filter_sort_and_paging(app, client):
    with app.app_context():
        db.session.add(Book(**BOOK))
        db.session.add_all(
            Book(title=f"Река {i:02}", author="Вера", genre="Роман", year=1990 + i)
            for i in range(11)
        )
        db.session.commit()
    for term in ("МаЯК", "бЕЛОВА"):
        page = client.get("/", query_string={"q": term, "genre": BOOK["genre"]})
        assert BOOK["title"] in page.text and "Река 01" not in page.text
    for filters in ({"q": "%"}, {"q": "_"}, {"q": "маяк", "genre": "Роман"}):
        assert BOOK["title"] not in client.get("/", query_string=filters).text
    assert BOOK["title"] not in client.get("/").text
    assert BOOK["title"] in client.get("/?page=2").text
    assert BOOK["title"] in client.get("/?sort=year").text
    names = client.get("/?sort=title").text
    assert names.index("Река 00") < names.index("Река 01")


def test_favorites_belong_to_one_browser_and_expire_on_deletion(app, admin):
    path = post(admin, "/books/new", BOOK).location
    reader = app.test_client()
    reader.get("/")
    endpoint = f"{path}/favorite"
    failure = reader.post(endpoint, headers=JSON)
    assert failure.status_code == 400 and failure.json["error"]
    result = post(reader, endpoint, headers=JSON)
    assert result.json == {"favorite": True, "favorites_count": 1}
    assert "Set-Cookie" not in reader.get(path).headers
    assert BOOK["title"] in reader.get("/favorites").text
    assert BOOK["title"] not in admin.get("/favorites").text
    assert not post(reader, endpoint, headers=JSON).json["favorite"]
    assert post(reader, endpoint, {"next": "/favorites"}).location == "/favorites"
    post(admin, f"{path}/delete")
    post(admin, "/books/new", BOOK)
    assert BOOK["title"] not in reader.get("/favorites").text


def test_first_launch_only_seeds_once(tmp_path, config):
    config.update(
        SEED_DEMO=True,
        SQLALCHEMY_DATABASE_URI=f"sqlite:///{(tmp_path / 'books.db').as_posix()}",
    )
    with create_app(config).app_context():
        assert db.session.scalar(select(func.count(Book.id))) > 0
        db.session.execute(delete(Book))
        db.session.commit()
        db.engine.dispose()
    with create_app(config).app_context():
        assert db.session.scalar(select(func.count(Book.id))) == 0
        db.session.remove()
        db.engine.dispose()


def test_production_requires_explicit_settings(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    for key in ("SECRET_KEY", "ADMIN_PASSWORD", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app()
