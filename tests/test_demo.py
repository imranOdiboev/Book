from io import BytesIO

from PIL import Image
from sqlalchemy import select

from bookshelf import Book, create_app, db
from bookshelf.seed import BOOKS


def test_catalogue_contains_readable_demo_covers():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SEED_DEMO": True,
        }
    )
    client = app.test_client()
    with app.app_context():
        books = db.session.scalars(select(Book).order_by(Book.id.desc())).all()
        assert [book.title for book in books] == [row[1] for row in BOOKS]
        for book in books:
            with client.get(f"/books/{book.id}/cover") as response:
                assert response.status_code == 200
                with Image.open(BytesIO(response.data)) as image:
                    assert image.format == "WEBP"
                    assert image.size == (600, 900)
                    image.load()
