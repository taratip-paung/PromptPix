"""S3/MinIO object storage wrapper. Every local-disk image/file path in app.py
(previews/, processed/, FINISH_DIR, uploads/metadata_only/, csv/) is rewired
through this module during the App Server phase of the migration."""
import boto3
from botocore.client import Config as BotoConfig

import config

_client = None


def _get_client():
    global _client
    if _client is None:
        _client = boto3.client(
            "s3",
            endpoint_url=config.S3_ENDPOINT,
            aws_access_key_id=config.S3_ACCESS_KEY,
            aws_secret_access_key=config.S3_SECRET_KEY,
            region_name=config.S3_REGION,
            config=BotoConfig(signature_version="s3v4"),
        )
    return _client


def ensure_bucket():
    client = _get_client()
    try:
        client.head_bucket(Bucket=config.S3_BUCKET)
    except Exception:
        client.create_bucket(Bucket=config.S3_BUCKET)


def upload_bytes(key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    _get_client().put_object(
        Bucket=config.S3_BUCKET, Key=key, Body=data, ContentType=content_type
    )
    return key


def download_bytes(key: str) -> bytes:
    obj = _get_client().get_object(Bucket=config.S3_BUCKET, Key=key)
    return obj["Body"].read()


def exists(key: str) -> bool:
    try:
        _get_client().head_object(Bucket=config.S3_BUCKET, Key=key)
        return True
    except Exception:
        return False


def delete(key: str) -> None:
    _get_client().delete_object(Bucket=config.S3_BUCKET, Key=key)


def presigned_url(key: str, expires: int = 3600) -> str:
    return _get_client().generate_presigned_url(
        "get_object",
        Params={"Bucket": config.S3_BUCKET, "Key": key},
        ExpiresIn=expires,
    )
