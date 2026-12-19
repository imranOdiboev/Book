import logging
import os
import secrets
from pathlib import Path

from flask import Flask
from sqlalchemy import event, inspect, text

from .models import Book, db


def _flag(name, default):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _initialize_database(app):
    dialect = db.engine.dialect.name
    if dialect == "sqlite":
        # SQLite's built-in lower() only handles ASCII.
        @event.listens_for(db.engine, "connect")
        def unicode_lower(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.create_function(
                "lower", 1, lambda s: s.lower() if s is not None else None
            )

    # The two VMs and all Gunicorn workers can boot at the same time.
    # Serialize schema creation and optional seeding in one transaction.
    with db.session.begin():
        if dialect == "postgresql":
            db.session.execute(text("SELECT pg_advisory_xact_lock(74070423)"))
        elif dialect == "sqlite":
            db.session.execute(text("BEGIN IMMEDIATE"))
        connection = db.session.connection()
        from .community import bootstrap_admin
        from .reader import Document, seed_reader

        schema = inspect(connection)
        first_launch = not schema.has_table(Book.__tablename__)
        first_documents = not schema.has_table(Document.__tablename__)
        db.metadata.create_all(bind=connection)
        bootstrap_admin()
        if first_launch and app.config["SEED_DEMO"]:
            from .seed import seed_demo

            seed_demo()
        if first_documents and app.config["SEED_DEMO"]:
            from .seed import BOOKS

            if not first_launch:
                # Upgrade a v1 demo, leaving empty and user-only libraries untouched.
                demo = (
                    db.session.query(Book).filter(Book.cover_key.like("demo/%")).first()
                )
                if (
                    demo
                    and not db.session.query(Book)
                    .filter_by(cover_key="demo/light.webp")
                    .first()
                ):
                    slug, title, author, genre, year, description = BOOKS[0]
                    db.session.add(
                        Book(
                            title=title,
                            author=author,
                            year=year,
                            genre=genre,
                            description=description,
                            cover_key=f"demo/{slug}.webp",
                        )
                    )
            db.session.flush()
            seed_reader()


def create_app(test_config=None):
    app = Flask(__name__)
    app.logger.setLevel(logging.INFO)
    production = os.getenv("APP_ENV", "development").lower() == "production"
    url = os.getenv("DATABASE_URL", "" if production else "sqlite:///bookshelf.db")
    if url.startswith(("postgresql://", "postgres://")):
        url = "postgresql+psycopg://" + url.split("://", 1)[1]
    app.config.from_mapping(
        SECRET_KEY=os.getenv("SECRET_KEY")
        or (None if production else secrets.token_hex(32)),
        ADMIN_PASSWORD=os.getenv("ADMIN_PASSWORD", "" if production else "bookshelf"),
        SQLALCHEMY_DATABASE_URI=url,
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
        SEED_DEMO=_flag("SEED_DEMO", not production),
        STORAGE_BACKEND=os.getenv("STORAGE_BACKEND", "local"),
        COVER_DIR=os.getenv("COVER_DIR", str(Path(app.instance_path) / "covers")),
        S3_BUCKET=os.getenv("S3_BUCKET", ""),
        S3_ACCESS_KEY=os.getenv("S3_ACCESS_KEY", ""),
        S3_SECRET_KEY=os.getenv("S3_SECRET_KEY", ""),
        FUNCTION_URL=os.getenv("FUNCTION_URL", ""),
        INSTANCE_NAME=os.getenv("INSTANCE_NAME", "local"),
        S3_ENDPOINT_URL=os.getenv("S3_ENDPOINT_URL", ""),
        S3_REGION=os.getenv("S3_REGION", "ru-central1"),
        REDIS_URL=os.getenv("REDIS_URL", ""),
        TELEGRAM_BOT_TOKEN=os.getenv("TELEGRAM_BOT_TOKEN", ""),
        TELEGRAM_CHAT_ID=os.getenv("TELEGRAM_CHAT_ID", ""),
        EVENT_MODE=os.getenv("EVENT_MODE", "inline"),
        JSON_LOGS=_flag("JSON_LOGS", production),
        MAX_CONTENT_LENGTH=32 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=_flag("COOKIE_SECURE", production),
        # A slow cover request must not overwrite more recent favorites or login.
        SESSION_REFRESH_EACH_REQUEST=False,
    )
    if test_config:
        app.config.update(test_config)
    for key in ("SECRET_KEY", "ADMIN_PASSWORD", "SQLALCHEMY_DATABASE_URI"):
        if not app.config[key]:
            name = "DATABASE_URL" if key == "SQLALCHEMY_DATABASE_URI" else key
            raise RuntimeError(f"Задайте переменную {name}.")

    from .api import register_api
    from .community import register_community
    from .dashboard import register_dashboard
    from .metrics import register_metrics
    from .outbox import register_worker
    from .reader import register_reader
    from .routes import register_routes

    db.init_app(app)
    register_metrics(app)
    register_routes(app)
    register_community(app)
    register_reader(app)
    register_dashboard(app)
    register_api(app)
    register_worker(app)
    with app.app_context():
        _initialize_database(app)
    return app


__all__ = ["Book", "create_app", "db"]
