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
        first_launch = not inspect(connection).has_table(Book.__tablename__)
        db.metadata.create_all(bind=connection)
        if first_launch and app.config["SEED_DEMO"]:
            from .seed import seed_demo

            seed_demo()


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
        MAX_CONTENT_LENGTH=6 * 1024 * 1024,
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

    from .routes import register_routes

    db.init_app(app)
    register_routes(app)
    with app.app_context():
        _initialize_database(app)
    return app


__all__ = ["Book", "create_app", "db"]
