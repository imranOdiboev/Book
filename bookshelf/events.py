"""Best-effort notification after a new book has been committed."""

import re

import requests
from flask import current_app

METADATA_URL = (
    "http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token"
)


def _send(url: str, payload: dict) -> None:
    # Only send the VM identity to the private Cloud Functions endpoint.
    if not re.fullmatch(r"https://functions\.yandexcloud\.net/[\w-]+", url, re.ASCII):
        raise ValueError("Invalid FUNCTION_URL")
    with requests.Session() as session:
        session.trust_env = False
        metadata = session.get(
            METADATA_URL,
            headers={"Metadata-Flavor": "Google"},
            allow_redirects=False,
            timeout=(1, 1),
        )
        if metadata.status_code != 200:
            raise requests.HTTPError(response=metadata)
        token = metadata.json()["access_token"]
        if not isinstance(token, str) or not token:
            raise ValueError("Invalid IAM token")
        response = session.post(
            url,
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            allow_redirects=False,
            timeout=(2, 4),
        )
        if not 200 <= response.status_code < 300:
            raise requests.HTTPError(response=response)


def notify_book_created(book) -> bool:
    book_id = book.id
    url = current_app.config.get("FUNCTION_URL")
    if not url:
        current_app.logger.info("book.created book_id=%s", book_id)
        return True
    try:
        _send(url, {"event": "book.created", "book_id": book_id})
        return True
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        # A logging outage must not make an already saved book look like a failed write.
        current_app.logger.warning(
            "book.created book_id=%s notification failed (%s, HTTP %s)",
            book_id,
            type(exc).__name__,
            getattr(getattr(exc, "response", None), "status_code", "-"),
        )
        return False
