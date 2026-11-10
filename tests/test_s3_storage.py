"""S3FileStorage (Phase 15) against moto's in-process fake S3 — no AWS account needed."""

import io
import uuid

import boto3
import pytest
from moto import mock_aws

from app.services.storage import S3FileStorage

BUCKET = "charika-test-documents"


@pytest.fixture
def s3(monkeypatch):
    for name, value in {
        "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_DEFAULT_REGION": "eu-west-3",
    }.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        client = boto3.client("s3", region_name="eu-west-3")
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "eu-west-3"})
        yield client


def key() -> str:
    return f"{uuid.uuid4()}/{uuid.uuid4()}"


async def test_save_open_exists_delete(s3):
    storage = S3FileStorage(BUCKET, prefix="documents/", client=s3)
    k = key()
    data = b"x" * (200 * 1024 + 7)  # several chunks
    assert not await storage.exists(k)
    await storage.save(k, io.BytesIO(data))
    assert await storage.exists(k)
    assert b"".join([c async for c in storage.open(k)]) == data

    head = s3.head_object(Bucket=BUCKET, Key=f"documents/{k}")
    assert head["ServerSideEncryption"] == "AES256"

    await storage.delete(k)
    assert not await storage.exists(k)
    await storage.delete(k)  # idempotent


async def test_save_reads_from_the_current_position(s3):
    storage = S3FileStorage(BUCKET, client=s3)
    source = io.BytesIO(b"HEADERcontent")
    source.seek(6)
    k = key()
    await storage.save(k, source)
    assert b"".join([c async for c in storage.open(k)]) == b"content"


async def test_rejects_keys_that_are_not_server_generated(s3):
    storage = S3FileStorage(BUCKET, client=s3)
    with pytest.raises(ValueError):
        await storage.exists("../other-bucket/secret")
