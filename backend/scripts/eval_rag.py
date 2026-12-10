"""P4 RAG 回归：BM25 基线 vs RRF 双路，20 题固定评估集。

用法（项目根目录）：
  HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
  "D:/anaconda3/envs/travelpilot/python.exe" backend/scripts/eval_rag.py

需要先启动独立 Milvus：docker compose -f travelpilot-infra/compose.milvus.yaml up -d
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from sentence_transformers import SentenceTransformer  # noqa: E402

from app.tools.milvus_store import MilvusVectorStore  # noqa: E402
from app.tools.rag_eval import compare, evaluate  # noqa: E402
from app.tools.rag_search import RagSearch, documents_from_pois  # noqa: E402


def main() -> None:
    data = json.loads((ROOT / "backend/data/chengdu_poi.json").read_text(encoding="utf-8"))
    cases = json.loads((ROOT / "backend/tests/test_cases_20.json").read_text(encoding="utf-8"))["cases"]
    docs = documents_from_pois("成都", data["pois"])

    baseline = RagSearch(documents=docs, embedder=None)
    baseline.index()
    before = evaluate(cases, lambda q: [r.document.id for r in baseline.search(q, top_k=5)], k=5)

    model = SentenceTransformer("BAAI/bge-small-zh-v1.5")
    embed = lambda texts: model.encode(texts, normalize_embeddings=True).tolist()  # noqa: E731
    store = MilvusVectorStore()
    store.connect()
    dual = RagSearch(documents=docs, embedder=embed, vector_store=store)
    dual.index()
    after = evaluate(cases, lambda q: [r.document.id for r in dual.search(q, top_k=5)], k=5)

    print(f"BM25 baseline : Recall@5={before.recall_at_k:.3f}  MRR={before.mrr:.3f}")
    print(f"RRF  dual     : Recall@5={after.recall_at_k:.3f}  MRR={after.mrr:.3f}")
    print(json.dumps(compare(before, after), ensure_ascii=False, indent=2))

    out = ROOT / "backend/data/rag_eval_report.json"
    out.write_text(
        json.dumps(
            {
                "cases": len(cases),
                "before": {"recall_at_k": before.recall_at_k, "mrr": before.mrr},
                "after": {"recall_at_k": after.recall_at_k, "mrr": after.mrr},
                "diff": compare(before, after),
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
