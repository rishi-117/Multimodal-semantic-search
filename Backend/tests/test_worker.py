import json
import sqlite3
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient

from app.database import MetadataStore
from app.queue import publish_pending
from app.vectors import VectorStore
from app.worker import process_message


class FakeQueue:
    def __init__(self):
        self.published = []
        self.deleted = []

    def publish(self, *args):
        self.published.append(args)

    def acknowledge(self, receipt):
        self.deleted.append(receipt)

    def extend(self, receipt):
        pass


class FakeStorage:
    def download(self, key, path):
        path.write_text('example content')


@pytest.fixture
def metadata(tmp_path):
    store = MetadataStore('', '')
    store._connect = lambda: sqlite3.connect(tmp_path / 'metadata.db')
    store.initialize()
    return store


def create_job(store):
    file_id = uuid4().hex
    key = f'uploads/{file_id}-example.txt'
    store.create_file(file_id, key, 'example.txt', 'text/plain', 15)
    store.queue_file(file_id, key, 'text/plain')
    return file_id, key


def test_publishes_durable_jobs(metadata):
    file_id, key = create_job(metadata)
    queue = FakeQueue()
    publish_pending(metadata, queue)
    assert queue.published == [(file_id, key, 'text/plain')]
    assert metadata.pending_jobs() == []


def test_worker_indexes_and_acknowledges_once(metadata, monkeypatch):
    file_id, key = create_job(metadata)
    queue = FakeQueue()
    vectors = VectorStore('', client=QdrantClient(':memory:'))
    vectors.initialize()
    monkeypatch.setattr('app.worker.process_file', lambda *args: iter([
        ('text', [0.1] * 384, {'text': 'example content', 'page': 1}),
    ]))
    message = {'ReceiptHandle': 'receipt', 'Body': json.dumps({'file_id': file_id, 'object_key': key, 'mime_type': 'text/plain'})}
    process_message(message, queue, metadata, FakeStorage(), vectors, None)
    assert metadata.get_job(file_id)[2] == 'INDEXED'
    assert queue.deleted == ['receipt']
    assert vectors.client.count('omniseek_text_minilm_v1', exact=True).count == 1
    process_message(message, queue, metadata, FakeStorage(), vectors, None)
    assert vectors.client.count('omniseek_text_minilm_v1', exact=True).count == 1
    assert queue.deleted == ['receipt', 'receipt']


def test_failed_processing_is_not_acknowledged(metadata, monkeypatch):
    file_id, key = create_job(metadata)
    queue = FakeQueue()
    def fail(*args):
        raise RuntimeError('index unavailable')
    monkeypatch.setattr('app.worker.process_file', fail)
    message = {'ReceiptHandle': 'receipt', 'Body': json.dumps({'file_id': file_id, 'object_key': key, 'mime_type': 'text/plain'})}
    process_message(message, queue, metadata, FakeStorage(), None, None)
    assert metadata.get_job(file_id)[2] == 'processing_failed'
    assert queue.deleted == []


def test_message_cannot_change_s3_key(metadata):
    file_id, _ = create_job(metadata)
    queue = FakeQueue()
    message = {'ReceiptHandle': 'receipt', 'Body': json.dumps({'file_id': file_id, 'object_key': 'other-key', 'mime_type': 'text/plain'})}
    process_message(message, queue, metadata, FakeStorage(), None, None)
    assert metadata.get_job(file_id)[2] == 'queued'
    assert queue.deleted == []


def test_sqs_send_receive_visibility_and_delete():
    import boto3
    from botocore.stub import Stubber
    from app.queue import JobQueue

    client = boto3.client('sqs', region_name='us-east-1', aws_access_key_id='test', aws_secret_access_key='test')
    queue = JobQueue.__new__(JobQueue)
    queue.client = client
    queue.url = 'https://sqs.us-east-1.amazonaws.com/123456789012/test'
    body = json.dumps({'file_id': 'a' * 32, 'object_key': 'uploads/file', 'mime_type': 'text/plain'})
    with Stubber(client) as stub:
        stub.add_response('send_message', {'MessageId': 'test-id'}, {'QueueUrl': queue.url, 'MessageBody': body})
        stub.add_response('receive_message', {'Messages': [{'Body': body, 'ReceiptHandle': 'receipt'}]}, {
            'QueueUrl': queue.url, 'MaxNumberOfMessages': 1, 'WaitTimeSeconds': 20, 'VisibilityTimeout': 180,
        })
        stub.add_response('change_message_visibility', {}, {'QueueUrl': queue.url, 'ReceiptHandle': 'receipt', 'VisibilityTimeout': 180})
        stub.add_response('delete_message', {}, {'QueueUrl': queue.url, 'ReceiptHandle': 'receipt'})
        queue.publish('a' * 32, 'uploads/file', 'text/plain')
        assert queue.receive()[0]['Body'] == body
        queue.extend('receipt')
        queue.acknowledge('receipt')


def test_worker_lease_prevents_concurrent_claim(metadata):
    file_id, _ = create_job(metadata)
    assert metadata.claim_job(file_id, 'worker-a')
    assert not metadata.claim_job(file_id, 'worker-b')
    assert not metadata.finish_job(file_id, 'worker-b')
    assert metadata.renew_lease(file_id, 'worker-a')
    assert metadata.finish_job(file_id, 'worker-a')
    assert not metadata.claim_job(file_id, 'worker-b')


def test_local_queue_polls_outbox_and_acknowledges(metadata, monkeypatch):
    from app.queue import LocalQueue
    monkeypatch.setattr('app.queue.time.sleep', lambda seconds: None)
    file_id, key = create_job(metadata)
    queue = LocalQueue(metadata)
    message = queue.receive()[0]
    assert json.loads(message['Body']) == {'file_id': file_id, 'object_key': key, 'mime_type': 'text/plain'}
    queue.acknowledge(message['ReceiptHandle'])
    assert queue.receive() == []


def test_local_queue_defers_failures(metadata, monkeypatch):
    from app.queue import LocalQueue
    monkeypatch.setattr('app.queue.time.sleep', lambda seconds: None)
    monkeypatch.setattr('app.queue.time.monotonic', lambda: 100)
    file_id, _ = create_job(metadata)
    queue = LocalQueue(metadata)
    assert queue.receive()
    queue.defer(file_id)
    assert queue.receive() == []
