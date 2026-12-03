"""SQS messages contain references to files, never file contents."""
import json
import time

import boto3
from botocore.config import Config


class JobQueue:
    def __init__(self, region: str, queue_url: str, profile_name: str | None = None):
        self.url = queue_url
        self.client = boto3.Session(region_name=region, profile_name=profile_name).client(
            "sqs", config=Config(read_timeout=30, connect_timeout=5)
        )

    def publish(self, file_id: str, object_key: str, mime_type: str):
        self.client.send_message(
            QueueUrl=self.url,
            MessageBody=json.dumps({"file_id": file_id, "object_key": object_key, "mime_type": mime_type}),
        )

    def receive(self):
        response = self.client.receive_message(
            QueueUrl=self.url, MaxNumberOfMessages=1, WaitTimeSeconds=20, VisibilityTimeout=180,
        )
        return response.get("Messages", [])

    def extend(self, receipt_handle):
        self.client.change_message_visibility(
            QueueUrl=self.url, ReceiptHandle=receipt_handle, VisibilityTimeout=180,
        )

    def acknowledge(self, receipt_handle):
        self.client.delete_message(QueueUrl=self.url, ReceiptHandle=receipt_handle)


def publish_pending(metadata, queue):
    """A crash after send may duplicate a message; the worker handles duplicates."""
    for file_id, object_key, mime_type in metadata.pending_jobs():
        queue.publish(file_id, object_key, mime_type)
        metadata.mark_published(file_id)


class LocalQueue:
    """Poll the durable Turso outbox while SQS is not configured."""
    def __init__(self, metadata):
        self.metadata = metadata
        self.failures = {}
        self.retry_at = {}

    def receive(self):
        jobs = self.metadata.pending_jobs(limit=20)
        for file_id, object_key, mime_type in jobs:
            if time.monotonic() >= self.retry_at.get(file_id, 0):
                return [{"ReceiptHandle": file_id, "Body": json.dumps({
                    "file_id": file_id, "object_key": object_key, "mime_type": mime_type,
                })}]
        # Avoid busy polling when the outbox is empty or all retries are deferred.
        time.sleep(5)
        return []

    def extend(self, receipt_handle):
        # Database leases still prevent competing workers from claiming the job.
        pass

    def acknowledge(self, receipt_handle):
        self.metadata.mark_published(receipt_handle)
        self.failures.pop(receipt_handle, None)
        self.retry_at.pop(receipt_handle, None)

    def defer(self, file_id):
        attempts = self.failures.get(file_id, 0) + 1
        self.failures[file_id] = attempts
        self.retry_at[file_id] = time.monotonic() + min(300, 10 * 2 ** min(attempts - 1, 5))
