"""Yandex Cloud Functions HTTPS handler. No third-party dependencies."""

import base64
import json


def handler(event, context):
    if not isinstance(event, dict) or event.get("httpMethod") != "POST":
        return {
            "statusCode": 405,
            "headers": {"Allow": "POST"},
            "body": "POST required",
        }

    try:
        body = event["body"]
        if not isinstance(body, str) or len(body) > 1024:
            raise ValueError
        if event.get("isBase64Encoded"):
            body = base64.b64decode(body, validate=True)
        payload = json.loads(body)
        book_id = payload["book_id"]
        if (
            payload["event"] != "book.created"
            or type(book_id) is not int
            or book_id < 1
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return {"statusCode": 400, "body": "Invalid book.created event"}

    # Never log HTTP headers, credentials or arbitrary user input.
    entry = {
        "level": "INFO",
        "message": "book.created",
        "event": "book.created",
        "book_id": book_id,
    }
    print(json.dumps(entry))
    return {"statusCode": 200, "body": "OK"}
