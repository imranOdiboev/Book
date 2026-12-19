"""Durable events, written in the same transaction as the book.

Each destination gets its own row. The worker leases one row, commits before
doing I/O, then records the result. Delivery is at-least-once after crashes.
"""

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import click
import requests
from flask import current_app
from sqlalchemy import String, select, update
from sqlalchemy.orm import Mapped, mapped_column

from .events import notify_book_created
from .models import db


def now():
    return datetime.now(UTC).replace(tzinfo=None)


class Delivery(db.Model):
    __tablename__ = "deliveries"
    id: Mapped[int] = mapped_column(primary_key=True)
    # Keep the audit trail even after the book is removed.
    book_id: Mapped[int]
    title: Mapped[str] = mapped_column(String(200))
    target: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(12), index=True, default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(default=now)
    available_at: Mapped[datetime] = mapped_column(default=now)
    lease: Mapped[str | None] = mapped_column(String(32))


def enqueue(book):
    cfg = current_app.config
    targets = ["function" if cfg["FUNCTION_URL"] else "journal"]
    if cfg["TELEGRAM_BOT_TOKEN"] and cfg["TELEGRAM_CHAT_ID"]:
        targets.append("telegram")
    jobs = [Delivery(book_id=book.id, title=book.title, target=t) for t in targets]
    db.session.add_all(jobs)
    return jobs


def _telegram(job):
    token = current_app.config["TELEGRAM_BOT_TOKEN"]
    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={
            "chat_id": current_app.config["TELEGRAM_CHAT_ID"],
            "text": f"В BookShelf добавлена книга «{job.title}» (№{job.book_id})",
        },
        timeout=(2, 5),
        allow_redirects=False,
    )
    return response.status_code == 200 and response.json().get("ok") is True


def _deliver(job, send):
    try:
        if job.target == "telegram":
            ok = _telegram(job)
        else:
            ok = send(SimpleNamespace(id=job.book_id, title=job.title)) is not False
    except (requests.RequestException, ValueError, AttributeError):
        # Do not log request URLs, which may contain a bot token.
        ok = False
    status = "sent" if ok else ("failed" if job.attempts >= 5 else "pending")
    db.session.execute(
        update(Delivery)
        .where(Delivery.id == job.id, Delivery.lease == job.lease)
        .values(
            status=status,
            lease=None,
            available_at=now() + timedelta(seconds=2**job.attempts),
        )
    )
    db.session.commit()
    current_app.extensions["metrics"]["events"].labels(status).inc()
    current_app.logger.info(
        "delivery id=%s target=%s status=%s", job.id, job.target, status
    )


def _claim(job_id=None):
    ready = Delivery.available_at <= now()
    eligible = Delivery.status.in_(("pending", "working"))
    query = (
        select(Delivery)
        .where(ready, eligible)
        .order_by(Delivery.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job_id is not None:
        query = query.where(Delivery.id == job_id)
    job = db.session.scalar(query)
    if job:
        job.lease = uuid4().hex
        job.status = "working"
        job.attempts += 1
        job.available_at = now() + timedelta(seconds=60)
    db.session.commit()
    return job


def dispatch_inline(jobs, send=notify_book_created):
    if current_app.config["EVENT_MODE"] == "inline":
        for candidate in jobs:
            job = _claim(candidate.id)
            if job:
                _deliver(job, send)


def register_worker(app):
    @app.cli.command("worker")
    @click.option("--once", is_flag=True, help="Drain ready jobs and exit.")
    def worker(once):
        """Process the database outbox. Run a single worker with SQLite."""
        while True:
            job = _claim()
            if job:
                _deliver(job, notify_book_created)
            elif once:
                return
            else:
                time.sleep(1)
            db.session.remove()
