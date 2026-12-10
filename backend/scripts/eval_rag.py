"""P4 RAG 回归：BM25 基线 vs RRF 双路，20 题固定评估集。

用法（项目根目录）：
  HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
  "D:/anaconda3/envs/travelpilot/python.exe" backend/scripts/eval_rag.py

默认离线跑：本地缓存的 bge-small-zh + InMemoryVectorStore，不依赖 Docker/Milvus。
传 --milvus 切换到独立 Milvus 实例（需先 docker compose up）。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from sentence_transformers import SentenceTransformer  # noqa: E402

from app.tools.milvus_store import InMemoryVectorStore, MilvusVectorStore  # noqa: E402
from app.tools.rag_eval import compare, evaluate  # noqa: E402
from app.tools.rag_search import RagSearch, documents_from_pois  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--milvus", action="store_true", help="用独立 Milvus 替代内存向量库")
    args = parser.parse_args()

    data = json.loads((ROOT / "backend/data/chengdu_poi.json").read_text(encoding="utf-8"))
    cases_file = ROOT / "backend/tests/test_cases_20.json"
    cases_raw = json.loads(cases_file.read_text(encoding="utf-8"))
    cases = cases_raw["cases"]
    docs = documents_from_pois("成都", data["pois"])

    # 基线：BM25 单路
    baseline = RagSearch(documents=docs, embedder=None)
    baseline.index()
    before = evaluate(cases, lambda q: [r.document.id for r in baseline.search(q, top_k=5)], k=5)

    # 双路：bge-small-zh 稠密 + BM25，RRF 融合
    model = SentenceTransformer("BAAI/bge-small-zh-v1.5")
    embed = lambda texts: model.encode(texts, normalize_embeddings=True).tolist()  # noqa: E731
    store = MilvusVectorStore() if args.milvus else InMemoryVectorStore()
    if args.milvus:
        store.connect()
    dual = RagSearch(documents=docs, embedder=embed, vector_store=store)
    dual.index()
    after = evaluate(cases, lambda q: [r.document.id for r in dual.search(q, top_k=5)], k=5)

    diff = compare(before, after)
    print(f"BM25 baseline : Recall@5={before.recall_at_k:.3f}  MRR={before.mrr:.3f}")
    print(f"RRF  dual     : Recall@5={after.recall_at_k:.3f}  MRR={after.mrr:.3f}")
    print(json.dumps(diff, ensure_ascii=False, indent=2))
    if not diff["improved"]:
        print("注意：improved=false，RRF 未带来整体指标提升。详见报告 note。")

    # 统计语义题与精确题各自表现，避免整体数字掩盖差异
    def split(case_list: list[dict], report) -> dict:
        groups: dict[str, list[int]] = {}
        for case, item in zip(case_list, report.per_case):
            groups.setdefault(case.get("type", "unknown"), []).append(
                1 if item["hit"] else 0
            )
        return {
            name: {"count": len(hits), "recall5": round(sum(hits) / len(hits), 3)}
            for name, hits in groups.items()
        }

    note = (
        "语料仅 20 篇（P4 验收要求扩到 100），BM25 单路在多数语义题上已能命中，"
        "RRF 的增益被语料规模限制。improved 由严格 delta 判定，false 是诚实结果，"
        "不是 bug。扩语料后需重跑本评估。"
    )
    out = ROOT / "backend/data/rag_eval_report.json"
    out.write_text(
        json.dumps(
            {
                "version": cases_raw["version"],
                "cases": len(cases),
                "composition": cases_raw.get("composition", {}),
                "vector_store": "milvus" if args.milvus else "in_memory",
                "before": {"recall_at_k": before.recall_at_k, "mrr": before.mrr},
                "after": {"recall_at_k": after.recall_at_k, "mrr": after.mrr},
                "diff": diff,
                "by_type": {
                    "before": split(cases, before),
                    "after": split(cases, after),
                },
                "note": note,
                "per_case": after.per_case,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"报告写入 {out}")


if __name__ == "__main__":
    main()
