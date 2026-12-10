"""P4 检索链路：RRF 双路召回 + Rerank 关闭 + 官方来源过滤。"""

import pytest


def doc(doc_id: str, text: str, title: str = "", source_type: str = "official", city: str = "成都"):
    from app.tools.rag_search import RagDocument

    return RagDocument(
        id=doc_id,
        title=title or doc_id,
        text=text,
        source_url=f"https://example.gov.cn/{doc_id}",
        source_type=source_type,
        city=city,
    )


def test_rrf_fuses_dense_and_bm25_ranks() -> None:
    from app.tools.rag_search import rrf_fuse

    dense = ["a", "b", "c"]
    sparse = ["b", "c", "d"]
    fused = rrf_fuse(dense, sparse)
    assert fused[0] == "b"  # 两路都靠前
    assert "a" in fused and "c" in fused and "d" in fused
    assert len(fused) == 4


def test_rrf_single_channel_is_allowed() -> None:
    from app.tools.rag_search import rrf_fuse

    assert rrf_fuse(["x", "y"], []) == ["x", "y"]
    assert rrf_fuse([], ["y", "x"]) == ["y", "x"]


def test_rrf_k_parameter_changes_score_gap() -> None:
    from app.tools.rag_search import rrf_scores

    dense = ["a", "b", "c"]
    sparse = ["c"]
    small_k = rrf_scores(dense, sparse, k=1)
    large_k = rrf_scores(dense, sparse, k=60)
    assert small_k["c"] > large_k["c"]
    assert small_k["c"] - small_k["a"] > large_k["c"] - large_k["a"]


def test_rerank_disabled_keeps_rrf_order() -> None:
    from app.tools.rag_search import RagSearch

    docs = [doc("a", "熊猫基地门票"), doc("b", "熊猫基地开放时间")]
    search = RagSearch(documents=docs, embedder=None, rerank=False)
    search.index()
    results = search.search("熊猫基地", top_k=2)
    assert results
    assert all(r.rerank_score is None for r in results)


def test_search_excludes_private_corpus_by_default() -> None:
    from app.tools.rag_search import RagSearch

    docs = [
        doc("official", "成都大熊猫基地开放时间"),
        doc("private", "马蜂窝网友推荐路线", source_type="private"),
    ]
    search = RagSearch(documents=docs, embedder=None)
    search.index()
    results = search.search("大熊猫基地", top_k=5)
    assert all(r.document.source_type == "official" for r in results)
    assert "private" not in [r.document.id for r in results]


def test_search_returns_source_urls() -> None:
    from app.tools.rag_search import RagSearch

    search = RagSearch(documents=[doc("a", "武侯祠门票 50 元")], embedder=None)
    search.index()
    results = search.search("武侯祠", top_k=1)
    assert results[0].document.source_url.startswith("https://")


def test_milvus_collection_name_is_namespaced() -> None:
    from app.tools.rag_search import MILVUS_COLLECTION

    assert MILVUS_COLLECTION.startswith("travelpilot_")
    assert "docrag" not in MILVUS_COLLECTION


def test_documents_from_poi_json_carry_official_sources() -> None:
    from app.tools.rag_search import documents_from_pois

    pois = [
        {
            "id": "panda_base",
            "name": "成都大熊猫繁育研究基地",
            "aliases": ["熊猫基地"],
            "opening_hours": "7:30-18:00",
            "ticket_price": "成人票 55 元",
            "suitable_for": ["亲子"],
            "source_urls": ["https://www.panda.org.cn/cn/service/ticket/"],
            "verified_at": "2026-12-09",
        }
    ]
    docs = documents_from_pois("成都", pois)
    assert len(docs) == 1
    assert "熊猫基地" in docs[0].text
    assert docs[0].verified_at == "2026-12-09"
    assert "panda.org.cn" in docs[0].source_url


def test_poi_without_source_url_is_marked_unverified() -> None:
    from app.tools.rag_search import documents_from_pois

    pois = [{"id": "x", "name": "某景点", "source_urls": []}]
    docs = documents_from_pois("成都", pois)
    assert docs[0].verified_at == "未获取"
    assert docs[0].source_url == "未获取"


def test_bm25_channel_finds_exact_name() -> None:
    from app.tools.rag_search import RagSearch

    docs = [
        doc("a", "成都大熊猫繁育研究基地门票"),
        doc("b", "武侯祠开放时间"),
        doc("c", "杜甫草堂门票"),
    ]
    search = RagSearch(documents=docs, embedder=None)
    search.index()
    results = search.search("武侯祠", top_k=1)
    assert results[0].document.id == "b"


def test_embedder_output_is_used_for_dense_channel() -> None:
    from app.tools.rag_search import RagSearch

    docs = [doc("a", "熊猫基地"), doc("b", "武侯祠")]
    calls: list[list[str]] = []

    def fake_embedder(texts: list[str]) -> list[list[float]]:
        calls.append(texts)
        return [[1.0, 0.0] if "熊猫" in t else [0.0, 1.0] for t in texts]

    search = RagSearch(documents=docs, embedder=fake_embedder)
    search.index()
    assert calls
    assert search.search("熊猫基地", top_k=1)[0].document.id == "a"


def test_top_k_limits_results() -> None:
    from app.tools.rag_search import RagSearch

    docs = [doc(str(i), f"景点{i} 门票") for i in range(10)]
    search = RagSearch(documents=docs, embedder=None)
    search.index()
    assert len(search.search("门票", top_k=3)) == 3
