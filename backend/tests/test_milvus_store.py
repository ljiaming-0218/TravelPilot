"""Milvus 向量存储层：独立 collection，不碰 DocRAG 数据。"""

import numpy as np
import pytest


def test_collection_name_is_separate_from_docrag() -> None:
    from app.tools.milvus_store import MILVUS_COLLECTION

    assert MILVUS_COLLECTION.startswith("travelpilot_")
    assert MILVUS_COLLECTION != "docrag_bge_local_v1"


def test_default_port_does_not_collide_with_docrag() -> None:
    import inspect

    from app.tools.milvus_store import MilvusVectorStore

    sig = inspect.signature(MilvusVectorStore.__init__)
    assert sig.parameters["port"].default != 19530
    assert sig.parameters["port"].default == 19531


def test_store_search_returns_ids_in_similarity_order() -> None:
    from app.tools.milvus_store import InMemoryVectorStore

    store = InMemoryVectorStore(dim=2)
    docs = [type("D", (), {"id": "a"})(), type("D", (), {"id": "b"})()]
    store.upsert(docs, np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32))
    assert store.search(np.array([1.0, 0.0], dtype=np.float32), 2) == ["a", "b"]


def test_store_rejects_wrong_dimension() -> None:
    from app.tools.milvus_store import InMemoryVectorStore

    store = InMemoryVectorStore(dim=2)
    with pytest.raises(ValueError):
        store.upsert([], np.zeros((1, 3), dtype=np.float32))


def test_rag_search_accepts_vector_store() -> None:
    from app.tools.milvus_store import InMemoryVectorStore
    from app.tools.rag_search import RagDocument, RagSearch

    docs = [
        RagDocument(id="a", title="a", text="熊猫基地", source_url="https://x.gov.cn/a", city="成都"),
        RagDocument(id="b", title="b", text="武侯祠", source_url="https://x.gov.cn/b", city="成都"),
    ]
    store = InMemoryVectorStore(dim=2)
    search = RagSearch(
        documents=docs,
        embedder=lambda texts: [[1.0, 0.0] if "熊猫" in t else [0.0, 1.0] for t in texts],
        vector_store=store,
    )
    search.index()
    assert search.search("熊猫", top_k=1)[0].document.id == "a"
