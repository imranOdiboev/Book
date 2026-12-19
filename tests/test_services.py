import base64
import json
import logging
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests
from botocore.exceptions import ClientError
from flask import Flask
from PIL import Image
from werkzeug.datastructures import FileStorage

from bookshelf import events, storage
from functions.book_created.index import handler

FUNCTION_URL = "https://functions.yandexcloud.net/test-function"
BOOK = SimpleNamespace(id=42, title="Маяк")
EVENT = {"event": "book.created", "book_id": BOOK.id}


@pytest.fixture
def app(tmp_path):
    app = Flask(__name__)
    app.config.update(STORAGE_BACKEND="local", COVER_DIR=tmp_path / "covers")
    with app.app_context():
        yield app


def image_file(fmt="PNG", size=(100, 150)):
    stream = BytesIO()
    Image.new("RGB", size, "#ff8811").save(stream, fmt)
    stream.seek(0)
    return FileStorage(stream, filename="../original.jpg")


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_local_cover_lifecycle(app, fmt):
    key = storage.save_cover(image_file(fmt, (1400, 2100)))
    assert key.endswith(".webp") and "/" not in key
    with Image.open(BytesIO(storage.open_cover(key))) as result:
        assert result.format == "WEBP"
        assert result.size == (1200, 1800)
    storage.delete_cover(key)
    storage.delete_cover(key)
    with pytest.raises(storage.CoverError):
        storage.open_cover(key)


def test_orientation_applied_before_metadata_removed(app):
    image = Image.new("RGB", (240, 160))
    metadata = image.getexif()
    metadata[274] = 6  # Rotate 90° clockwise.
    metadata[315] = "private author"
    stream = BytesIO()
    image.save(stream, "JPEG", exif=metadata)
    stream.seek(0)
    key = storage.save_cover(FileStorage(stream))
    with Image.open(BytesIO(storage.open_cover(key))) as result:
        assert result.size == (160, 240)
        assert not result.getexif()


@pytest.mark.parametrize("operation", [storage.open_cover, storage.delete_cover])
def test_untrusted_key_rejected(app, operation, tmp_path):
    (tmp_path / "outside.webp").write_bytes(b"untouched")
    with pytest.raises(storage.CoverError):
        operation("../outside.webp")
    assert (tmp_path / "outside.webp").read_bytes() == b"untouched"


def test_invalid_files_never_stored(app, monkeypatch):
    for data in (b"", b"not a jpeg", b"x" * (storage.MAX_BYTES + 1)):
        with pytest.raises(storage.CoverError):
            storage.save_cover(FileStorage(BytesIO(data), filename="test.jpg"))
    with pytest.raises(storage.CoverError):
        storage.save_cover(image_file("GIF"))
    monkeypatch.setattr(storage, "MAX_PIXELS", 100)
    with pytest.raises(storage.CoverError, match="мегапиксел"):
        storage.save_cover(image_file())
    assert not app.config["COVER_DIR"].exists()


def test_private_bucket_lifecycle(app):
    app.config.update(
        STORAGE_BACKEND="s3",
        S3_BUCKET="private",
        S3_ACCESS_KEY="fake",
        S3_SECRET_KEY="fake",
    )
    with patch("bookshelf.storage.boto3.session.Session") as session:
        client = session.return_value.client.return_value
        key = storage.save_cover(image_file())
        assert session.return_value.client.call_args.kwargs["endpoint_url"] == (
            "https://storage.yandexcloud.net"
        )
        target = {"Bucket": "private", "Key": key}
        data = client.put_object.call_args.kwargs["Body"]
        client.put_object.assert_called_once_with(
            **target, ContentType="image/webp", Body=data
        )
        body = BytesIO(data)
        client.get_object.return_value = {"Body": body}
        assert storage.open_cover(key) == data
        assert body.closed
        client.get_object.assert_called_once_with(**target)
        storage.delete_cover(key)
        client.delete_object.assert_called_once_with(**target)
        client.put_object.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "private details"}},
            "PutObject",
        )
        with pytest.raises(storage.CoverError) as err:
            storage.save_cover(image_file())
        assert "private details" not in str(err.value)
    assert not app.config["COVER_DIR"].exists()


def test_local_event_and_untrusted_url_make_no_requests(app, caplog):
    with (
        patch("bookshelf.events.requests.Session") as session,
        caplog.at_level(logging.INFO),
    ):
        events.notify_book_created(BOOK)
        assert "book.created book_id=42" in caplog.text
        app.config["FUNCTION_URL"] = "https://functions.yandexcloud.net.invalid/path"
        events.notify_book_created(BOOK)
        assert "notification failed" in caplog.text
        session.assert_not_called()


@pytest.fixture
def http(app):
    app.config["FUNCTION_URL"] = FUNCTION_URL
    with patch("bookshelf.events.requests.Session") as mock:
        session = mock.return_value.__enter__.return_value
        session.get.return_value.status_code = 200
        session.get.return_value.json.return_value = {"access_token": "fake-token"}
        session.post.return_value.status_code = 200
        yield session


def test_private_function_invocation(http, capsys):
    events.notify_book_created(BOOK)
    assert not http.trust_env
    http.get.assert_called_once_with(
        events.METADATA_URL,
        headers={"Metadata-Flavor": "Google"},
        timeout=(1, 1),
        allow_redirects=False,
    )
    http.post.assert_called_once_with(
        FUNCTION_URL,
        json=EVENT,
        headers={"Authorization": "Bearer fake-token"},
        timeout=(2, 4),
        allow_redirects=False,
    )
    request = {
        "httpMethod": "POST",
        "body": json.dumps(http.post.call_args.kwargs["json"]),
    }
    assert handler(request, None)["statusCode"] == 200
    log = json.loads(capsys.readouterr().out)
    assert log["book_id"] == 42 and log["event"] == "book.created"


def test_unavailable_function_does_not_break_creation(http, caplog):
    http.get.return_value.status_code = 302
    events.notify_book_created(BOOK)
    http.post.assert_not_called()
    http.get.return_value.status_code = 200
    http.post.return_value.status_code = 503
    events.notify_book_created(BOOK)
    http.post.side_effect = requests.Timeout("fake-token")
    events.notify_book_created(BOOK)
    assert "HTTP 302" in caplog.text and "HTTP 503" in caplog.text
    assert "Timeout" in caplog.text and "fake-token" not in caplog.text


def test_function_checks_payload_and_ignores_unrelated_fields(capsys):
    assert handler({"httpMethod": "GET"}, None)["statusCode"] == 405
    for text in (
        "",
        "[]",
        "{}",
        '{"event": "book.created", "book_id": true}',
        "x" * 1025,
    ):
        assert handler({"httpMethod": "POST", "body": text}, None)["statusCode"] == 400
    assert not capsys.readouterr().out
    data = json.dumps({**EVENT, "extra": "never log this"}).encode()
    body = base64.b64encode(data).decode()
    response = handler(
        {"httpMethod": "POST", "body": body, "isBase64Encoded": True}, None
    )
    assert response["statusCode"] == 200
    assert "never log this" not in capsys.readouterr().out
