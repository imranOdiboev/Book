import time
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image
from pypdf import PdfWriter
from sqlalchemy import select

from bookshelf import Book, create_app, db
from bookshelf.community import User
from bookshelf.reader import Bookmark, Document, ReadingProgress, prepare_document

SAMPLE = Path(__file__).parents[1] / "bookshelf" / "samples" / "mayak.pdf"


@pytest.fixture
def library(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "ADMIN_PASSWORD": "for-tests",
            "SECRET_KEY": "reader-test",
            "SESSION_COOKIE_SECURE": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "STORAGE_BACKEND": "local",
            "SEED_DEMO": True,
            "COVER_DIR": tmp_path,
            "EVENT_MODE": "worker",
            "REDIS_URL": "",
        }
    )
    with app.app_context():
        document = db.session.scalar(select(Document))
        assert document.book.title == "Маяк"
        assert document.pages == 4
        account = User(
            name="Читатель", email="test@example.org", password_hash="unused"
        )
        db.session.add(account)
        db.session.commit()
        return app, document.book_id, document.version


def _client(app, role="reader"):
    with app.app_context():
        user = db.session.scalar(select(User).where(User.role == role))
        client = app.test_client()
        with client.session_transaction() as state:
            state["user_id"] = user.id
            state["user_until"] = time.time() + 600
            state["csrf_token"] = "reader-test-token"
    client.environ_base["HTTP_X_CSRF_TOKEN"] = "reader-test-token"
    return client


def test_authenticated_png_and_bounds(library):
    app, book_id, _ = library
    reader = f"/books/{book_id}/read"
    assert app.test_client().get(reader).status_code == 302
    assert app.test_client().get(reader + "/1.png").status_code == 302
    client = _client(app)
    assert client.get(reader + "/5.png").status_code == 404
    response = client.get(reader + "/1.png")
    assert response.mimetype == "image/png"
    assert response.cache_control.private
    with Image.open(BytesIO(response.data)) as image:
        assert image.width <= 1600 and image.height <= 2200
    headers = {"If-None-Match": response.headers["ETag"]}
    assert client.get(reader + "/1.png", headers=headers).status_code == 304


def test_bookmarks_and_progress_are_per_user(library):
    app, book_id, version = library
    client = _client(app)
    reader = f"/books/{book_id}/read"
    progress = {"page": 3, "version": version}
    assert client.post(reader + "/progress", json=progress).status_code == 200
    for saved in (True, True):
        response = client.post(reader + "/bookmark", json={**progress, "saved": saved})
        assert response.status_code == 200
    reopened = _client(app).get(reader)
    assert 'data-page="3"' in reopened.text
    assert f"{reader}/3.png" in reopened.text
    outsider = _client(app, "admin").get(reader)
    assert 'data-page="3"' not in outsider.text
    assert f"{reader}/1.png" in outsider.text
    assert (
        client.post(reader + "/bookmark", json={**progress, "saved": False}).status_code
        == 200
    )
    assert 'data-page="3"' not in client.get(reader).text
    for value in (True, 0, 5, "1"):
        assert (
            client.post(
                reader + "/progress", json={**progress, "page": value}
            ).status_code
            == 400
        )
    assert (
        client.post(
            reader + "/progress", json={"page": 1, "version": "old"}
        ).status_code
        == 409
    )
    client.environ_base.pop("HTTP_X_CSRF_TOKEN")
    assert client.post(reader + "/progress", json=progress).status_code == 400


def test_upload_replace_and_remove(library, tmp_path):
    app, book_id, version = library
    client = _client(app, "admin")
    path = f"/books/{book_id}"
    form = {"title": "Маяк", "author": "Анна Белова", "genre": "Повесть", "year": 2026}
    progress = {"page": 2, "version": version}
    client.post(path + "/read/progress", json=progress)
    client.post(path + "/read/bookmark", json={**progress, "saved": True})

    def update(**fields):
        return client.post(path + "/edit", data={**form, **fields})

    assert update(pdf=(BytesIO(b"wrong type"), "bad.pdf")).status_code == 422
    encrypted = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(150, 200)
    writer.encrypt("protected")
    writer.write(encrypted)
    encrypted.seek(0)
    assert update(pdf=(encrypted, "locked.pdf")).status_code == 422
    assert update(pdf=(BytesIO(SAMPLE.read_bytes()), "../file.pdf")).status_code == 303
    with app.app_context():
        document = db.session.get(Document, book_id)
        assert document.version != version
        pdf = tmp_path / document.key
        assert pdf.parent == tmp_path / "books"
        assert pdf.read_bytes() == SAMPLE.read_bytes()
        assert db.session.scalar(select(ReadingProgress)) is None
        assert db.session.scalar(select(Bookmark)) is None
    assert update(remove_pdf="1").status_code == 303
    assert not pdf.exists()
    assert client.get(path + "/read").status_code == 404
    assert SAMPLE.is_file()


def test_s3_rollback_leaves_old_edition(library):
    app, book_id, version = library
    app.config.update(STORAGE_BACKEND="s3", S3_BUCKET="private")
    client = app.extensions["covers_s3"] = Mock()
    data = {"pdf": (BytesIO(SAMPLE.read_bytes()), "book.pdf")}
    with app.test_request_context("/", method="POST", data=data):
        change = prepare_document(db.session.get(Book, book_id))
        db.session.rollback()
        change.rolled_back()
        assert db.session.get(Document, book_id).version == version
        target = {"Bucket": "private", "Key": change.new}
        client.put_object.assert_called_once_with(
            **target, Body=SAMPLE.read_bytes(), ContentType="application/pdf"
        )
        client.delete_object.assert_called_once_with(**target)
