"""P4 检索链路：bge-small-zh 向量 + Python BM25 + RRF，Rerank 默认关闭。

向量库用本机已有的 Milvus（独立 collection），不碰 DocRAG 的数据。
"""

import re
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
from pydantic import BaseModel

MILVUS_COLLECTION = "travelpilot_poi_v1"

Embedder = Callable[[list[str]], list[list[float]]]


class RagDocument(BaseModel):
    id: str
    title: str
    text: str
    source_url: str
    source_type: str = "official"
    city: str
    verified_at: str = "未获取"


class SearchResult(BaseModel):
    document: RagDocument
    score: float
    rerank_score: float | None = None


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for seg in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", text.lower()):
        if "\u4e00" <= seg[0] <= "\u9fff":
            tokens.extend(seg[i : i + 2] for i in range(len(seg) - 1)) if len(seg) > 1 else tokens.append(seg)
        else:
            tokens.append(seg)
    return tokens


def rrf_scores(dense: Sequence[str], sparse: Sequence[str], k: int = 60) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranking in (dense, sparse):
        for rank, doc_id in enumerate(ranking, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return scores


def rrf_fuse(dense: Sequence[str], sparse: Sequence[str], k: int = 60) -> list[str]:
    scores = rrf_scores(dense, sparse, k)
    return sorted(scores, key=lambda doc_id: (-scores[doc_id], doc_id))


def documents_from_pois(city: str, pois: list[dict]) -> list[RagDocument]:
    docs: list[RagDocument] = []
    for poi in pois:
        aliases = poi.get("aliases") or []
        parts = [poi.get("name", ""), *aliases]
        for field in ("opening_hours", "ticket_price", "notes", "suggested_duration_hours"):
            if poi.get(field):
                parts.append(str(poi[field]))
        suitable = poi.get("suitable_for") or []
        parts.extend(suitable)
        urls = poi.get("source_urls") or []
        docs.append(
            RagDocument(
                id=poi["id"],
                title=poi.get("name", poi["id"]),
                text=" ".join(str(p) for p in parts if p),
                source_url=urls[0] if urls else "未获取",
                source_type="official" if urls else "unverified",
                city=city,
                verified_at=poi.get("verified_at") or "未获取",
            )
        )
    return docs


class RagSearch:
    def __init__(
        self,
        documents: Sequence[RagDocument],
        embedder: Embedder | None = None,
        rerank: bool = False,
        include_private: bool = False,
        vector_store: Any | None = None,
    ) -> None:
        self.embedder = embedder
        self.rerank = rerank
        self.vector_store = vector_store
        self.documents = [
            d for d in documents if include_private or d.source_type != "private"
        ]
        self._by_id = {d.id: d for d in self.documents}
        self._bm25 = None
        self._vectors: np.ndarray | None = None
        self._doc_ids: list[str] = []

    def index(self) -> None:
        from rank_bm25 import BM25Okapi

        self._doc_ids = [d.id for d in self.documents]
        self._bm25 = BM25Okapi([tokenize(d.text) for d in self.documents])

        if self.embedder and self.documents:
            vectors = np.asarray(self.embedder([d.text for d in self.documents]), dtype=np.float32)
            self._vectors = vectors
            if self.vector_store is not None:
                self.vector_store.upsert(self.documents, vectors)

    def search(self, query: str, top_k: int = 5) -> list[SearchResult]:
        if self._bm25 is None:
            self.index()

        pool = max(top_k * 2, 10)
        sparse_scores = self._bm25.get_scores(tokenize(query))
        sparse_order = sorted(range(len(self._doc_ids)), key=lambda i: -sparse_scores[i])
        sparse = [self._doc_ids[i] for i in sparse_order[:pool]]

        dense: list[str] = []
        if self.embedder:
            query_vector = np.asarray(self.embedder([query])[0], dtype=np.float32)
            if self.vector_store is not None:
                dense = self.vector_store.search(query_vector, pool)
            elif self._vectors is not None:
                norm = np.linalg.norm(self._vectors, axis=1) * np.linalg.norm(query_vector)
                sims = np.divide(
                    self._vectors @ query_vector,
                    norm,
                    out=np.zeros(len(self._doc_ids), dtype=np.float32),
                    where=norm > 0,
                )
                dense = [self._doc_ids[i] for i in np.argsort(-sims)[:pool]]

        fused = [doc_id for doc_id in rrf_fuse(dense, sparse) if doc_id in self._by_id][:top_k]
        return [SearchResult(document=self._by_id[doc_id], score=1.0 / (60 + rank)) for rank, doc_id in enumerate(fused, start=1)]
