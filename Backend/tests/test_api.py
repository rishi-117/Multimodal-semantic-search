import io
import sqlite3

from fastapi.testclient import TestClient
import pytest

from app.main import MAX_FILE_SIZE, create_app
from app.database import MetadataStore


class FakeStore:
    def __init__(self, fail=False):
        self.fail = fail
        self.uploads = []

    def list_files(self):
        if self.fail:
            raise RuntimeError("private details")
        return [{"key": "uploads/example.txt", "size": 5}]

    def put(self, key, body, content_type):
        if self.fail:
            raise RuntimeError("private details")
        self.uploads.append((key, body.read(), content_type))


class FakeQueue:
    def __init__(self):
        self.messages = []

    def publish(self, file_id, object_key, mime_type):
        self.messages.append((file_id, object_key, mime_type))


@pytest.fixture(autouse=True)
def no_real_turso(monkeypatch):
    # Never connect tests to credentials in the developer's local .env.
    monkeypatch.setenv("TURSO_DATABASE_URL", "")
    monkeypatch.setenv("TURSO_AUTH_TOKEN", "")
    monkeypatch.setenv("SQS_QUEUE_URL", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("QDRANT_URL", "")


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("S3_BUCKET", "")
    monkeypatch.setenv("AWS_REGION", "")
    with TestClient(create_app()) as client:
        client.app.state.store = FakeStore()
        metadata = MetadataStore("", "")
        metadata._connect = lambda: sqlite3.connect(tmp_path / "metadata.db")
        metadata.initialize()
        client.app.state.metadata = metadata
        client.app.state.queue = FakeQueue()
        yield client


def test_list_and_health(client):
    assert client.get("/api/health").json() == {"status": "ok", "storageConfigured": True}
    response = client.get("/api/files")
    assert response.status_code == 200
    assert response.json() == {"files": [{"key": "uploads/example.txt", "size": 5}]}


def test_upload_preserves_contract(client):
    response = client.post("/api/uploads", params={"filename": "../hello world.txt"}, content=b"hello", headers={"content-type": "text/plain"})
    assert response.status_code == 201
    key, content, content_type = client.app.state.store.uploads[0]
    assert key.startswith("uploads/") and key.endswith("-hello_world.txt")
    file_id = response.json()["file_id"]
    assert response.json()["key"] == key
    assert response.json()["status"] == "queued"
    assert key.startswith(f"uploads/{file_id}-")
    assert content == b"hello" and content_type == "text/plain"
    with client.app.state.metadata._connect() as db:
        row = db.execute("SELECT s3_key, filename, content_type, size_bytes, status FROM files WHERE id = ?", (file_id,)).fetchone()
    assert row == (key, "../hello world.txt", "text/plain", 5, "queued")
    assert client.app.state.queue.messages == [(file_id, key, "text/plain")]
    assert client.app.state.metadata.pending_jobs() == []
    listing = client.get('/api/files').json()['files']
    # FakeStore exposes a different existing object, so it remains compatible.
    assert listing == [{"key": "uploads/example.txt", "size": 5}]


def test_file_listing_includes_original_filename_and_status(client):
    response = client.post('/api/uploads', params={'filename': 'résumé image.png'}, content=b'hello', headers={'content-type': 'image/png'})
    file_id, key = response.json()['file_id'], response.json()['key']
    client.app.state.store.list_files = lambda: [{'key': key, 'size': 5}]
    result = client.get('/api/files').json()['files'][0]
    assert result == {'key': key, 'size': 5, 'file_id': file_id, 'filename': 'résumé image.png', 'status': 'queued'}


def test_indexed_image_preview(client):
    response = client.post('/api/uploads', params={'filename': 'picture.png'}, content=b'image content', headers={'content-type': 'image/png'})
    file_id = response.json()['file_id']
    assert client.get(f'/api/files/{file_id}/preview').status_code == 404
    client.app.state.metadata.set_status(file_id, 'INDEXED')
    client.app.state.store.open_object = lambda key: io.BytesIO(b'image content')
    preview = client.get(f'/api/files/{file_id}/preview')
    assert preview.status_code == 200
    assert preview.headers['content-type'] == 'image/png'
    assert preview.headers['x-content-type-options'] == 'nosniff'
    assert preview.content == b'image content'
    assert client.get('/api/files/missing/preview').status_code == 404


def test_rejects_large_upload_before_sending_to_s3(client):
    response = client.post("/api/uploads?filename=big.txt", content=io.BytesIO(b"x" * (MAX_FILE_SIZE + 1)))
    assert response.status_code == 413
    assert client.app.state.store.uploads == []


def test_unconfigured_and_storage_failure(client):
    client.app.state.store = None
    assert client.get("/api/files").status_code == 503
    assert client.post("/api/uploads?filename=x", content=b"x").status_code == 503
    client.app.state.store = FakeStore(fail=True)
    for response in [client.get("/api/files"), client.post("/api/uploads?filename=x", content=b"x")]:
        assert response.status_code == 502
        assert "private details" not in response.text

    with client.app.state.metadata._connect() as db:
        assert db.execute("SELECT status FROM files").fetchall() == [("upload_failed",)]


def test_missing_metadata_stops_upload(client):
    client.app.state.metadata = None
    response = client.post("/api/uploads?filename=x", content=b"x")
    assert response.status_code == 503
    assert client.app.state.store.uploads == []


def test_metadata_error_before_s3_upload(client, monkeypatch):
    def fail(*args):
        raise RuntimeError("private database details")

    monkeypatch.setattr(client.app.state.metadata, "create_file", fail)
    response = client.post("/api/uploads?filename=x", content=b"x")
    assert response.status_code == 502
    assert "private database details" not in response.text
    assert client.app.state.store.uploads == []


def test_metadata_error_after_s3_upload(client, monkeypatch):
    def fail(*args):
        raise RuntimeError("private database details")

    monkeypatch.setattr(client.app.state.metadata, "queue_file", fail)
    response = client.post("/api/uploads?filename=x", content=b"x")
    assert response.status_code == 502
    assert len(client.app.state.store.uploads) == 1
    assert "private database details" not in response.text


def test_queue_error_leaves_job_for_retry(client, monkeypatch):
    def fail(*args):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(client.app.state.queue, "publish", fail)
    response = client.post("/api/uploads?filename=x", content=b"hello")
    assert response.status_code == 201
    assert client.app.state.metadata.pending_jobs()[0][0] == response.json()["file_id"]


def test_upload_without_queue_keeps_job_for_later(client):
    client.app.state.queue = None
    response = client.post("/api/uploads?filename=later.txt", content=b"hello", headers={"content-type": "text/plain"})
    assert response.status_code == 201
    file_id = response.json()["file_id"]
    assert client.app.state.metadata.pending_jobs() == [(file_id, response.json()["key"], "text/plain")]
    assert client.app.state.metadata.get_job(file_id)[2] == "queued"
    assert client.app.state.store.uploads[0][1] == b"hello"


def test_filename_required(client):
    assert client.post("/api/uploads", content=b"x").status_code == 400


def test_cors(monkeypatch):
    monkeypatch.setenv("S3_BUCKET", "")
    monkeypatch.setenv("AWS_REGION", "")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://example.com")
    with TestClient(create_app()) as client:
        for origin, status in [("https://example.com", 200), ("https://other.com", 400)]:
            response = client.options("/api/uploads", headers={"origin": origin, "access-control-request-method": "POST"})
            assert response.status_code == status
