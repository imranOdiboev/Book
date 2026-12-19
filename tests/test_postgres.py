"""Opt in with TEST_DATABASE_URL pointing at a disposable PostgreSQL service.

The test user needs CREATEDB. The supplied database is only used to create and
drop a uniquely named test database. All application queries use the latter.
"""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, make_url, select
from sqlalchemy.pool import NullPool

from bookshelf import Book, create_app, db
from bookshelf.seed import BOOKS


@pytest.fixture
def temporary_database():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set TEST_DATABASE_URL to run the PostgreSQL integration test")
    url = make_url(dsn)
    if url.get_backend_name() != "postgresql":
        pytest.fail("TEST_DATABASE_URL must be a PostgreSQL connection URL")
    url = url.set(drivername="postgresql+psycopg")
    name = "bookshelf_test_" + uuid4().hex
    server = create_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with server.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
        try:
            yield url.set(database=name)
        finally:
            connection.exec_driver_sql(f'DROP DATABASE "{name}"')


def _post(client, path, **fields):
    with client.session_transaction() as session:
        fields["csrf_token"] = session["csrf_token"]
    response = client.post(path, data=fields)
    assert response.status_code == 303
    return response.location


def test_two_instances_share_catalog(temporary_database):
    config = {
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": temporary_database,
        "SQLALCHEMY_ENGINE_OPTIONS": {"poolclass": NullPool},
        "SEED_DEMO": True,
        "FUNCTION_URL": "",
        "STORAGE_BACKEND": "local",
        "SECRET_KEY": uuid4().hex,
        "ADMIN_PASSWORD": uuid4().hex,
        "SESSION_COOKIE_SECURE": False,
    }

    # Both application instances may create and seed the catalog at the same time.
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(create_app, (config, config))
    with second.app_context():
        titles = db.session.scalars(select(Book.title)).all()
        assert sorted(titles) == sorted(book[1] for book in BOOKS)

    admin, reader = first.test_client(), second.test_client()
    assert reader.get("/healthz").status_code == 200
    assert admin.get("/login").status_code == 200
    target = _post(admin, "/login", password=config["ADMIN_PASSWORD"])
    assert admin.get(target).status_code == 200

    book = {
        "title": "Тёплый маяк",
        "author": "Алёна Яркая",
        "genre": "Повесть",
        "year": 2020,
    }
    path = _post(admin, "/books/new", **book)
    assert book["title"] in reader.get(path).get_data(as_text=True)
    for query in ("ТЁПЛЫЙ", "ярКАЯ"):
        page = reader.get("/", query_string={"q": query, "genre": book["genre"]})
        assert book["title"] in page.get_data(as_text=True)
    book["title"] = "Холодный маяк"
    _post(admin, f"{path}/edit", **book)
    assert book["title"] in reader.get(path).get_data(as_text=True)
    _post(admin, f"{path}/delete")
    assert reader.get(path).status_code == 404
