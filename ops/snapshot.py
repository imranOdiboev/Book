"""Offline copies of PostgreSQL and MinIO for the local Compose project."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from bucket import client

ROOT = Path("/backups")
BUCKET = os.environ["S3_BUCKET"]
storage = client()


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def objects():
    pages = storage.get_paginator("list_objects_v2").paginate(Bucket=BUCKET)
    for page in pages:
        yield from page.get("Contents", [])


def save():
    name = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    directory = ROOT / name
    directory.mkdir()
    dump = directory / "database.dump"
    subprocess.run(["pg_dump", "--format=custom", "--file", dump], check=True)
    records = []
    for index, obj in enumerate(objects()):
        filename = directory / f"blob-{index}"
        key = obj["Key"]
        metadata = storage.head_object(Bucket=BUCKET, Key=key)
        storage.download_file(BUCKET, key, str(filename))
        records.append(
            {"key": key, "sha256": sha(filename), "type": metadata["ContentType"]}
        )
    manifest = {"database": sha(dump), "objects": records}
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    print(name)


def read(name):
    if not name or not re.fullmatch(r"[0-9]{8}-[0-9]{6}", name):
        raise SystemExit("Supply the backup directory name YYYYMMDD-HHMMSS")
    directory = ROOT / name
    dump = directory / "database.dump"
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if sha(dump) != manifest["database"]:
        raise SystemExit("PostgreSQL dump checksum mismatch")
    subprocess.run(
        ["pg_restore", "--list", dump], stdout=subprocess.DEVNULL, check=True
    )
    items = []
    for index, obj in enumerate(manifest["objects"]):
        source = directory / f"blob-{index}"
        if sha(source) != obj["sha256"]:
            raise SystemExit(f"Object checksum mismatch for blob-{index}")
        items.append((obj, source))
    return dump, items


def restore(dump, items):
    # The target must be an empty Compose project. Never drop, truncate or replace data.
    occupied = subprocess.check_output(
        [
            "psql",
            "-XAt",
            "-c",
            "SELECT count(*) FROM pg_tables WHERE schemaname='public'",
        ],
        text=True,
    )
    if int(occupied) or next(objects(), None) is not None:
        raise SystemExit("Refusing to overwrite an existing database or bucket")
    for obj, source in items:
        storage.upload_file(
            str(source), BUCKET, obj["key"], ExtraArgs={"ContentType": obj["type"]}
        )
    subprocess.run(
        [
            "pg_restore",
            "--single-transaction",
            "--no-owner",
            "--no-acl",
            "--dbname",
            os.environ["PGDATABASE"],
            dump,
        ],
        check=True,
    )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["save", "check", "restore"])
    parser.add_argument("name", nargs="?")
    args = parser.parse_args()
    if args.action == "save":
        save()
    else:
        database, blobs = read(args.name)
        if args.action == "restore":
            restore(database, blobs)
        print(f"{args.action}: PostgreSQL + {len(blobs)} objects")
