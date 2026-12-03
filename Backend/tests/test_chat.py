import sqlite3
import math
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from app.chat import ChatService, retrieval_query
from app.database import MetadataStore
from app.main import create_app
from app.vectors import VectorStore


class FakeModels:
    def text_vectors(self, texts):
        return [[1.0] + [0.0] * 383 for _ in texts]

    def clip_text_vector(self, text):
        return [1.0] + [0.0] * 511


class FakeGroq:
    def __init__(self):
        self.calls = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='The answer is blue. [1]'))])

    def close(self):
        pass


@pytest.fixture
def setup_chat(tmp_path):
    metadata = MetadataStore('', '')
    metadata._connect = lambda: sqlite3.connect(tmp_path / 'chat.db')
    metadata.initialize()
    client = QdrantClient(':memory:')
    vectors = VectorStore('', client=client)
    vectors.initialize()
    groq = FakeGroq()
    service = ChatService({}, metadata, vectors=client, models=FakeModels(), groq=groq)
    yield service, vectors, metadata, groq
    service.close()


def test_chat_empty_does_not_call_groq(setup_chat):
    service, _, _, groq = setup_chat
    result = service.ask('What is inside?', [])
    assert 'no indexed files' in result['answer'].lower()
    assert not result['sources'] and not groq.calls


def test_chat_uses_indexed_text_and_separate_visuals(setup_chat):
    service, vectors, metadata, groq = setup_chat
    file_id, stale_id = uuid4().hex, uuid4().hex
    for fid, status, name in [(file_id, 'INDEXED', 'notes.txt'), (stale_id, 'processing_failed', 'stale.txt')]:
        metadata.create_file(fid, f'uploads/{fid}', name, 'text/plain', 12)
        metadata.set_status(fid, status)
        vectors.upsert(fid, f'uploads/{fid}', 'text', 0, [1.0]+[0.0]*383, {'text': f'The color is blue: {name}', 'page': 2})
    vectors.upsert(file_id, f'uploads/{file_id}', 'image', 0, [1.0]+[0.0]*511, {'source':'video_frame','timestamp_seconds':5})
    result = service.ask('What color?', [])
    assert result['answer'] == 'The answer is blue. [1]'
    assert len(result['sources']) == 1 and result['sources'][0]['filename'] == 'notes.txt'
    assert result['sources'][0]['page'] == 2
    assert result['visual_matches'][0]['timestamp_seconds'] == 5
    prompt = groq.calls[0]['messages'][-1]['content']
    assert 'notes.txt' in prompt and 'stale.txt' not in prompt


def test_visual_only_does_not_invent_an_answer(setup_chat):
    service, vectors, metadata, groq = setup_chat
    file_id = uuid4().hex
    metadata.create_file(file_id, f'uploads/{file_id}', 'photo.png', 'image/png', 12)
    metadata.set_status(file_id, 'INDEXED')
    vectors.upsert(file_id, f'uploads/{file_id}', 'image', 0, [1.0]+[0.0]*511, {'source':'image'})
    result = service.ask('A blue sky', [])
    assert result['visual_matches'][0]['filename'] == 'photo.png'
    assert not groq.calls
    assert 'visually similar' in result['answer']


def test_visual_search_hides_weak_matches_but_keeps_close_ones(setup_chat):
    service, vectors, metadata, _ = setup_chat
    for name, score, status in [
        ('dog.jpg', 0.244, 'INDEXED'),
        ('ghost.jpg', 0.225, 'INDEXED'),
        ('other-dog.jpg', 0.242, 'INDEXED'),
        ('unfinished.jpg', 0.95, 'processing'),
    ]:
        file_id = uuid4().hex
        metadata.create_file(file_id, f'uploads/{file_id}', name, 'image/jpeg', 12)
        metadata.set_status(file_id, status)
        vector = [score, math.sqrt(1 - score ** 2)] + [0.0] * 510
        vectors.upsert(file_id, f'uploads/{file_id}', 'image', 0, vector, {'source': 'image'})
    matches = service.ask('barks', [])['visual_matches']
    assert [match['filename'] for match in matches] == ['dog.jpg', 'other-dog.jpg']


def test_visual_search_rejects_a_weak_best_match(setup_chat):
    service, vectors, metadata, _ = setup_chat
    file_id = uuid4().hex
    metadata.create_file(file_id, f'uploads/{file_id}', 'cat-video.webm', 'video/webm', 12)
    metadata.set_status(file_id, 'INDEXED')
    score = 0.235
    vector = [score, math.sqrt(1 - score ** 2)] + [0.0] * 510
    vectors.upsert(file_id, f'uploads/{file_id}', 'image', 0, vector, {'source':'video_frame', 'timestamp_seconds':15})
    text_id = uuid4().hex
    metadata.create_file(text_id, f'uploads/{text_id}', 'solar.txt', 'text/plain', 30)
    metadata.set_status(text_id, 'INDEXED')
    vectors.upsert(text_id, f'uploads/{text_id}', 'text', 0, [1.0] + [0.0] * 383, {'text': 'Solar panels produce renewable energy.'})
    result = service.ask('renewable energy', [])
    assert result['visual_matches'] == []
    assert result['sources'][0]['filename'] == 'solar.txt'


def test_video_frames_appear_once_with_best_timestamp(setup_chat):
    service, vectors, metadata, _ = setup_chat
    video_id, image_id = uuid4().hex, uuid4().hex
    for file_id, name in [(video_id, 'video.webm'), (image_id, 'cat.png')]:
        metadata.create_file(file_id, f'uploads/{file_id}', name, 'application/octet-stream', 12)
        metadata.set_status(file_id, 'INDEXED')
    for index, score in enumerate([0.38, 0.45, 0.40, 0.39, 0.37]):
        vector = [score, math.sqrt(1 - score ** 2)] + [0.0] * 510
        vectors.upsert(video_id, f'uploads/{video_id}', 'image', index, vector, {'source': 'video_frame', 'timestamp_seconds': index * 5})
    vector = [0.36, math.sqrt(1 - 0.36 ** 2)] + [0.0] * 510
    vectors.upsert(image_id, f'uploads/{image_id}', 'image', 0, vector, {'source': 'image'})
    matches = service.ask('cat opening door', [])['visual_matches']
    assert [match['filename'] for match in matches] == ['video.webm', 'cat.png']
    assert matches[0]['timestamp_seconds'] == 5


def test_search_uses_at_most_two_distinct_text_sources(setup_chat):
    service, vectors, metadata, groq = setup_chat
    ids = [uuid4().hex for _ in range(3)]
    for file_id, filename in zip(ids, ['best.txt', 'second.txt', 'third.txt'], strict=True):
        metadata.create_file(file_id, f'uploads/{file_id}', filename, 'text/plain', 30)
        metadata.set_status(file_id, 'INDEXED')
    for file_id, index, score in [(ids[0], 0, 0.8), (ids[0], 1, 0.79), (ids[1], 0, 0.78), (ids[2], 0, 0.77)]:
        vector = [score, math.sqrt(1 - score ** 2)] + [0.0] * 382
        vectors.upsert(file_id, f'uploads/{file_id}', 'text', index, vector, {'text': f'Passage {index}'})
    result = service.ask('What is the answer?', [])
    assert [source['filename'] for source in result['sources']] == ['best.txt', 'second.txt']
    assert 'third.txt' not in groq.calls[0]['messages'][-1]['content']


def test_search_discards_weak_text_sources(setup_chat):
    service, vectors, metadata, _ = setup_chat
    for name, score in [('relevant.txt', 0.80), ('unrelated.txt', 0.30)]:
        file_id = uuid4().hex
        metadata.create_file(file_id, f'uploads/{file_id}', name, 'text/plain', 30)
        metadata.set_status(file_id, 'INDEXED')
        vector = [score, math.sqrt(1 - score ** 2)] + [0.0] * 382
        vectors.upsert(file_id, f'uploads/{file_id}', 'text', 0, vector, {'text': name})
    assert [source['filename'] for source in service.ask('Search', [])['sources']] == ['relevant.txt']


def test_independent_short_search_does_not_inherit_previous_subject():
    history = [{'role': 'user', 'content': 'ghost'}]
    assert retrieval_query('barks', history) == 'barks'
    assert retrieval_query('what color is it?', history) == 'ghost\nwhat color is it?'


def test_chat_endpoint_validates_and_returns_response(monkeypatch):
    for name in ('TURSO_DATABASE_URL', 'TURSO_AUTH_TOKEN', 'SQS_QUEUE_URL', 'GROQ_API_KEY', 'QDRANT_URL', 'S3_BUCKET', 'AWS_REGION'):
        monkeypatch.setenv(name, '')
    class FakeChat:
        def ask(self, question, history):
            return {'answer': question, 'sources': [], 'visual_matches': []}
        def close(self):
            pass
    with TestClient(create_app()) as client:
        assert client.post('/api/chat', json={'message': 'hello'}).status_code == 503
        client.app.state.chat = FakeChat()
        assert client.post('/api/chat', json={'message': '   '}).status_code == 400
        assert client.post('/api/chat', json={'message': 'Hi'}).json()['answer'] == 'Hi'
        assert client.post('/api/chat', json={'message': 'x', 'history': [{'role':'system','content':'hack'}]}).status_code == 422
