"""P4 固定评估集：20 题 Recall / MRR 回归。"""

import json
from pathlib import Path

import pytest

CASES_PATH = Path(__file__).parent / "test_cases_20.json"


def load_cases() -> list[dict]:
    return json.loads(CASES_PATH.read_text(encoding="utf-8"))["cases"]


def test_eval_set_has_exactly_20_cases() -> None:
    assert len(load_cases()) == 20


def test_each_case_has_query_and_relevant_ids() -> None:
    for case in load_cases():
        assert case["query"].strip()
        assert case["relevant_ids"]
        assert all(isinstance(i, str) for i in case["relevant_ids"])


def test_relevant_ids_exist_in_poi_library() -> None:
    data = json.loads((CASES_PATH.parent.parent / "data" / "chengdu_poi.json").read_text(encoding="utf-8"))
    known = {p["id"] for p in data["pois"]}
    for case in load_cases():
        assert set(case["relevant_ids"]) <= known, case["id"]


def test_recall_at_k_counts_hit() -> None:
    from app.tools.rag_eval import recall_at_k

    assert recall_at_k(["a", "b", "c"], {"a"}, 5) == 1.0
    assert recall_at_k(["x", "b", "c"], {"a"}, 5) == 0.0
    assert recall_at_k(["x", "a"], {"a"}, 1) == 0.0
    assert recall_at_k([], {"a"}, 5) == 0.0


def test_reciprocal_rank() -> None:
    from app.tools.rag_eval import reciprocal_rank

    assert reciprocal_rank(["x", "a", "b"], {"a"}) == 0.5
    assert reciprocal_rank(["a"], {"a"}) == 1.0
    assert reciprocal_rank(["x", "y"], {"a"}) == 0.0


def test_evaluate_returns_recall_and_mrr() -> None:
    from app.tools.rag_eval import evaluate

    report = evaluate(
        cases=[{"id": "q1", "query": "x", "relevant_ids": ["a"]}],
        retrieve=lambda q: ["a", "b"],
        k=5,
    )
    assert report.total == 1
    assert report.recall_at_k == 1.0
    assert report.mrr == 1.0
    assert report.per_case[0]["retrieved"] == ["a", "b"]


def test_evaluate_handles_empty_retrieval() -> None:
    from app.tools.rag_eval import evaluate

    report = evaluate(
        cases=[{"id": "q1", "query": "x", "relevant_ids": ["a"]}],
        retrieve=lambda q: [],
    )
    assert report.recall_at_k == 0.0
    assert report.mrr == 0.0


def test_compare_reports_before_after() -> None:
    from app.tools.rag_eval import EvalReport, compare

    before = EvalReport(total=2, recall_at_k=0.5, mrr=0.25, per_case=[])
    after = EvalReport(total=2, recall_at_k=1.0, mrr=0.5, per_case=[])
    diff = compare(before, after)
    assert diff["recall_delta"] == pytest.approx(0.5)
    assert diff["mrr_delta"] == pytest.approx(0.25)
    assert diff["improved"] is True


def test_bm25_baseline_on_fixed_cases() -> None:
    """BM25 单路基线：跑完整 20 题，作为 RRF 改动前的 before。"""
    from app.tools.rag_eval import evaluate
    from app.tools.rag_search import RagSearch, documents_from_pois

    data = json.loads((CASES_PATH.parent.parent / "data" / "chengdu_poi.json").read_text(encoding="utf-8"))
    search = RagSearch(documents=documents_from_pois("成都", data["pois"]), embedder=None)
    search.index()
    report = evaluate(
        cases=load_cases(),
        retrieve=lambda q: [r.document.id for r in search.search(q, top_k=5)],
        k=5,
    )
    assert report.total == 20
    assert 0.0 <= report.recall_at_k <= 1.0
    assert 0.0 <= report.mrr <= 1.0


def test_compare_delta_zero_is_not_improved() -> None:
    """delta 全为 0 时 improved 必须为 false（旧实现用 >=，错误地返回 true）。"""
    from app.tools.rag_eval import EvalReport, compare

    before = EvalReport(total=2, recall_at_k=0.9, mrr=0.8, per_case=[])
    after = EvalReport(total=2, recall_at_k=0.9, mrr=0.8, per_case=[])
    diff = compare(before, after)
    assert diff["recall_delta"] == 0.0
    assert diff["mrr_delta"] == 0.0
    assert diff["improved"] is False


def test_compare_one_metric_better_counts_as_improved() -> None:
    from app.tools.rag_eval import EvalReport, compare

    before = EvalReport(total=2, recall_at_k=0.9, mrr=0.8, per_case=[])
    after = EvalReport(total=2, recall_at_k=0.9, mrr=0.9, per_case=[])
    assert compare(before, after)["improved"] is True


def test_compare_regression_is_not_improved() -> None:
    from app.tools.rag_eval import EvalReport, compare

    before = EvalReport(total=2, recall_at_k=0.9, mrr=0.9, per_case=[])
    after = EvalReport(total=2, recall_at_k=0.9, mrr=0.8, per_case=[])
    assert compare(before, after)["improved"] is False
