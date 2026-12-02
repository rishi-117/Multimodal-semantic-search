"""S3 storage operations for OmniSeek."""
from typing import BinaryIO

import boto3
from boto3.s3.transfer import TransferConfig


class S3Store:
    def __init__(self, region: str, bucket: str):
        self.bucket = bucket
        self.client = boto3.Session(region_name=region).client("s3")
        # Keep uploads within the API's file limit as a single PutObject.
        self.transfer_config = TransferConfig(multipart_threshold=51 * 1024 * 1024)

    def list_files(self) -> list[dict]:
        files = []
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket):
            for item in page.get("Contents", []):
                key = item["Key"]
                if key and not key.endswith("/"):
                    files.append({"key": key, "size": item["Size"]})
        return files

    def put(self, key: str, body: BinaryIO, content_type: str) -> None:
        self.client.upload_fileobj(
            body, self.bucket, key,
            ExtraArgs={"ContentType": content_type},
            Config=self.transfer_config,
        )
