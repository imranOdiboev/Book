"""Per-process Prometheus registry and access logs with bounded labels."""

import json
import re
import time
from pathlib import Path
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from flask import Response, g, request
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from sqlalchemy import func, select

from .community import User
from .models import Book, db
from .outbox import Delivery


def storage_size(app):
    if app.config["STORAGE_BACKEND"] == "s3":
        from .storage import _s3_client

        pages = (
            _s3_client()
            .get_paginator("list_objects_v2")
            .paginate(Bucket=app.config["S3_BUCKET"])
        )
        return sum(item["Size"] for page in pages for item in page.get("Contents", []))
    directory = Path(app.config["COVER_DIR"])
    return sum(f.stat().st_size for f in directory.rglob("*") if f.is_file())


def register_metrics(app):
    registry = CollectorRegistry()
    calls = Counter(
        "bookshelf_http_requests_total",
        "Responses",
        ["method", "endpoint", "status"],
        registry=registry,
    )
    duration = Histogram(
        "bookshelf_http_duration_seconds", "Latency", ["endpoint"], registry=registry
    )
    events = Counter(
        "bookshelf_events_total", "Deliveries", ["result"], registry=registry
    )
    app.extensions["metrics"] = {"events": events}
    gauges = {
        name: Gauge("bookshelf_" + name, name, registry=registry)
        for name in ("books", "users", "events_pending", "storage_bytes")
    }
    node = app.config["INSTANCE_NAME"]

    @app.get("/livez")
    def livez():
        return {"status": "ok", "node": node}

    @app.get("/metrics")
    def metrics():
        gauges["books"].set(db.session.scalar(select(func.count(Book.id))))
        gauges["users"].set(db.session.scalar(select(func.count(User.id))))
        gauges["events_pending"].set(
            db.session.scalar(
                select(func.count(Delivery.id)).where(Delivery.status != "sent")
            )
        )
        try:
            gauges["storage_bytes"].set(storage_size(app))
        except (BotoCoreError, ClientError, OSError, ValueError):
            gauges["storage_bytes"].set(float("nan"))
        return Response(generate_latest(registry), content_type=CONTENT_TYPE_LATEST)

    @app.before_request
    def timer():
        g.start = time.perf_counter()
        rid = request.headers.get("X-Request-ID", "")
        g.request_id = (
            rid if re.fullmatch(r"[a-zA-Z0-9._-]{1,80}", rid) else uuid4().hex
        )

    @app.after_request
    def observe(response):
        response.headers["X-BookShelf-Node"] = node
        response.headers["X-Request-Id"] = g.request_id
        endpoint = request.endpoint or "unknown"
        if endpoint not in {"metrics", "static", "healthz", "livez"}:
            seconds = time.perf_counter() - g.start
            method = (
                request.method
                if request.method
                in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
                else "OTHER"
            )
            calls.labels(method, endpoint, str(response.status_code)).inc()
            duration.labels(endpoint).observe(seconds)
            if app.config["JSON_LOGS"]:
                print(
                    json.dumps(
                        {
                            "node": node,
                            "request_id": g.request_id,
                            "endpoint": endpoint,
                            "method": method,
                            "status": response.status_code,
                            "ms": round(seconds * 1000, 1),
                        }
                    ),
                    flush=True,
                )
        return response
