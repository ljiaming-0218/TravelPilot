"""Milvus 向量存储：复用本机 Docker 实例，独立 collection。

默认嵌入维度 512（bge-small-zh-v1.5）。DocRAG 的 collection 不在此处引用。
"""

from typing import Any

import numpy as np
from pymilvus import Collection, CollectionSchema, DataType, FieldSchema, connections, utility

MILVUS_COLLECTION = "travelpilot_poi_v1"
EMBEDDING_DIM = 512


class InMemoryVectorStore:
    """测试与离线快照使用的内存实现，接口与 MilvusVectorStore 一致。"""

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        self.dim = dim
        self._ids: list[str] = []
        self._vectors: np.ndarray | None = None

    def upsert(self, documents: list[Any], vectors: np.ndarray) -> None:
        vectors = np.asarray(vectors, dtype=np.float32)
        if vectors.ndim != 2 or vectors.shape[1] != self.dim:
            raise ValueError(f"expected vectors of shape (n, {self.dim}), got {vectors.shape}")
        self._ids = [d.id for d in documents]
        self._vectors = vectors

    def search(self, query_vector: np.ndarray, top_k: int) -> list[str]:
        if self._vectors is None:
            return []
        q = np.asarray(query_vector, dtype=np.float32)
        norm = np.linalg.norm(self._vectors, axis=1) * np.linalg.norm(q)
        sims = np.divide(
            self._vectors @ q,
            norm,
            out=np.zeros(len(self._ids), dtype=np.float32),
            where=norm > 0,
        )
        return [self._ids[i] for i in np.argsort(-sims)[:top_k]]


class MilvusVectorStore:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 19531,
        collection_name: str = MILVUS_COLLECTION,
        dim: int = EMBEDDING_DIM,
    ) -> None:
        self.host = host
        self.port = port
        self.collection_name = collection_name
        self.dim = dim
        self._collection: Collection | None = None

    def connect(self) -> None:
        if not connections.has_connection("default"):
            connections.connect("default", host=self.host, port=str(self.port))
        if not utility.has_collection(self.collection_name):
            fields = [
                FieldSchema("id", DataType.VARCHAR, max_length=128, is_primary=True),
                FieldSchema("text", DataType.VARCHAR, max_length=8192),
                FieldSchema("city", DataType.VARCHAR, max_length=64),
                FieldSchema("source_url", DataType.VARCHAR, max_length=512),
                FieldSchema("embedding", DataType.FLOAT_VECTOR, dim=self.dim),
            ]
            schema = CollectionSchema(fields, description="travelpilot POI RAG corpus")
            self._collection = Collection(self.collection_name, schema=schema)
            self._collection.create_index(
                "embedding",
                {"index_type": "AUTOINDEX", "metric_type": "COSINE", "params": {}},
            )
        else:
            self._collection = Collection(self.collection_name)
        self._collection.load()

    def upsert(self, documents: list[Any], vectors: np.ndarray) -> None:
        if self._collection is None:
            self.connect()
        vectors = np.asarray(vectors, dtype=np.float32)
        if vectors.ndim != 2 or vectors.shape[1] != self.dim:
            raise ValueError(f"expected vectors of shape (n, {self.dim}), got {vectors.shape}")
        rows = [
            [d.id for d in documents],
            [d.text for d in documents],
            [d.city for d in documents],
            [d.source_url for d in documents],
            vectors.tolist(),
        ]
        self._collection.upsert(rows)
        self._collection.flush()

    def flush(self) -> None:
        if self._collection is not None:
            self._collection.flush()

    def search(self, query_vector: np.ndarray, top_k: int) -> list[str]:
        if self._collection is None:
            self.connect()
        hits = self._collection.search(
            data=[np.asarray(query_vector, dtype=np.float32).tolist()],
            anns_field="embedding",
            param={"metric_type": "COSINE", "params": {}},
            limit=top_k,
            output_fields=["id"],
        )
        return [hit.entity.get("id") for hit in hits[0]]

    def count(self) -> int:
        if self._collection is None:
            self.connect()
        return self._collection.num_entities
