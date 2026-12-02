import io

from fastapi.testclient import TestClient
import pytest

from app.main import MAX_FILE_SIZE, create_app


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


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("AWS_REGION", raising=False)
    with TestClient(create_app()) as client:
        client.app.state.store = FakeStore()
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
    assert response.json() == {"key": key}
    assert content == b"hello" and content_type == "text/plain"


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


def test_filename_required(client):
    assert client.post("/api/uploads", content=b"x").status_code == 400


def test_cors(monkeypatch):
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://example.com")
    with TestClient(create_app()) as client:
        for origin, status in [("https://example.com", 200), ("https://other.com", 400)]:
            response = client.options("/api/uploads", headers={"origin": origin, "access-control-request-method": "POST"})
            assert response.status_code == status
