"""固定评估集的纯代码指标计算。"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field


def recall_at_k(retrieved: Sequence[str], relevant: set[str], k: int) -> float:
    if not relevant:
        return 0.0
    return 1.0 if any(i in relevant for i in retrieved[:k]) else 0.0


def reciprocal_rank(retrieved: Sequence[str], relevant: set[str]) -> float:
    for rank, doc_id in enumerate(retrieved, start=1):
        if doc_id in relevant:
            return 1.0 / rank
    return 0.0


@dataclass
class EvalReport:
    total: int
    recall_at_k: float
    mrr: float
    per_case: list[dict] = field(default_factory=list)


def evaluate(
    cases: list[dict],
    retrieve: Callable[[str], list[str]],
    k: int = 5,
) -> EvalReport:
    if not cases:
        return EvalReport(total=0, recall_at_k=0.0, mrr=0.0)

    recalls: list[float] = []
    ranks: list[float] = []
    per_case: list[dict] = []
    for case in cases:
        relevant = set(case["relevant_ids"])
        retrieved = retrieve(case["query"])
        r = recall_at_k(retrieved, relevant, k)
        rr = reciprocal_rank(retrieved, relevant)
        recalls.append(r)
        ranks.append(rr)
        per_case.append(
            {
                "id": case["id"],
                "query": case["query"],
                "retrieved": retrieved[:k],
                "relevant_ids": sorted(relevant),
                "hit": bool(r),
                "reciprocal_rank": rr,
            }
        )

    return EvalReport(
        total=len(cases),
        recall_at_k=sum(recalls) / len(recalls),
        mrr=sum(ranks) / len(ranks),
        per_case=per_case,
    )


def compare(before: EvalReport, after: EvalReport) -> dict:
    recall_delta = after.recall_at_k - before.recall_at_k
    mrr_delta = after.mrr - before.mrr
    # 必须至少一项严格变好、且另一项不退步，才算改进。delta 全为 0 时 improved=false。
    improved = (recall_delta > 0 or mrr_delta > 0) and recall_delta >= 0 and mrr_delta >= 0
    return {
        "recall_delta": recall_delta,
        "mrr_delta": mrr_delta,
        "improved": improved,
        "before": {"recall_at_k": before.recall_at_k, "mrr": before.mrr},
        "after": {"recall_at_k": after.recall_at_k, "mrr": after.mrr},
    }
