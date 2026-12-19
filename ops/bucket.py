"""Private MinIO bucket used only by the local Compose stack."""

import os

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


def client():
    url = os.environ["S3_ENDPOINT_URL"]
    if url != "http://minio:9000":
        raise RuntimeError("Only the Compose MinIO service is supported")
    return boto3.client(
        "s3",
        endpoint_url=url,
        aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"],
        region_name=os.environ["S3_REGION"],
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


if __name__ == "__main__":
    name = os.environ["S3_BUCKET"]
    storage = client()
    try:
        storage.head_bucket(Bucket=name)
    except ClientError as error:
        if error.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
        storage.create_bucket(Bucket=name)
    print("Private bucket ready:", name)
