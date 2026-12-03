"""Two Qdrant collections keep MiniLM and CLIP vector spaces separate."""
from uuid import NAMESPACE_URL, uuid5

from qdrant_client import QdrantClient, models


class VectorStore:
    COLLECTIONS = {"text": ("omniseek_text_minilm_v1", 384), "image": ("omniseek_image_clip_v1", 512)}

    def __init__(self, url, api_key=None, client=None):
        self.client = client or QdrantClient(url=url, api_key=api_key or None, timeout=30)

    def initialize(self):
        for name, dimensions in self.COLLECTIONS.values():
            if not self.client.collection_exists(name):
                try:
                    self.client.create_collection(
                        collection_name=name,
                        vectors_config=models.VectorParams(size=dimensions, distance=models.Distance.COSINE),
                    )
                except Exception:
                    # Another worker may have created the collection concurrently.
                    if not self.client.collection_exists(name):
                        raise
            info = self.client.get_collection(name)
            vector_config = info.config.params.vectors
            if not isinstance(vector_config, models.VectorParams) or vector_config.size != dimensions:
                raise ValueError(f"Qdrant collection {name} has unexpected vector dimensions")

    def upsert(self, file_id, object_key, space, index, vector, location):
        collection, dimensions = self.COLLECTIONS[space]
        if len(vector) != dimensions:
            raise ValueError(f"Expected {dimensions} dimensions for {space} embedding")
        # The same file/chunk produces the same point ID on retries or duplicate deliveries.
        point_id = str(uuid5(NAMESPACE_URL, f"omniseek:{file_id}:{space}:{index}"))
        payload = {"file_id": file_id, "object_key": object_key, **location}
        self.client.upsert(collection_name=collection, wait=True, points=[
            models.PointStruct(id=point_id, vector=vector, payload=payload)
        ])
