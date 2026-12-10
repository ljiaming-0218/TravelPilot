from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

from app import config
from app.agent.graph import NODE_SEQUENCE, TripDeps, build_graph, dedupe_notes
from app.agents.super_agent import CollectionState
from app.tools.llm import LlmClient

PAGE_PATH = Path(__file__).resolve().parent / "static" / "index.html"

config.load_env_file(config.ENV_PATH)

app = FastAPI(title="TravelPilot 行程管家")

NODE_LABELS = {
    "collect_requirement": "收集需求",
    "fetch_transport": "查询跨城交通",
    "fetch_hotels": "搜索酒店线索",
    "budget_precheck": "预算可行性预检",
    "fetch_pois": "筛选候选景点",
    "cluster": "地理分区",
    "plan": "排线",
    "budget_calc": "预算核算",
    "verify": "规则校验",
    "narrate": "生成行程说明",
}


class TripRequest(BaseModel):
    text: str


def _sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _serialize(result) -> dict:
    itinerary = result.itinerary
    return {
        "progress": result.progress,
        "status": result.collection.status,
        "questions": result.collection.questions,
        "message": result.collection.message,
        "assumptions": result.assumptions,
        "notes": result.notes,
        "feasibility": result.feasibility.model_dump(mode="json") if result.feasibility else None,
        "alternatives": [a.model_dump(mode="json") for a in result.alternatives],
        "affordable_days": result.affordable_days,
        "booking_links": [
            {"label": link.label, "url": link.url} for link in result.booking_links
        ],
        "hotel_leads": [
            lead.model_dump(mode="json") for lead in (result.hotels.leads if result.hotels else [])
        ],
        "transport": result.transport.picked.model_dump(mode="json")
        if result.transport and result.transport.picked
        else None,
        "itinerary": itinerary.model_dump(mode="json") if itinerary else None,
        "narrative": result.narrative,
        "report": {
            "passed": result.report.passed,
            "errors": [i.model_dump(mode="json") for i in result.report.errors],
            "warnings": [i.model_dump(mode="json") for i in result.report.warnings],
        }
        if result.report
        else None,
    }


async def trip_stream(text: str) -> AsyncIterator[str]:
    graph = build_graph()
    yield _sse("start", {"nodes": list(NODE_SEQUENCE), "labels": NODE_LABELS})

    state = {
        "user_text": text,
        "deps": TripDeps(llm=LlmClient.from_env()),
        "collection": CollectionState(),
        "progress": [],
        "notes": [],
    }

    seen: list[str] = []
    async for chunk in graph.astream(state, stream_mode="updates"):
        for node in chunk:
            if node in seen:
                continue
            seen.append(node)
            yield _sse("node", {"node": node, "label": NODE_LABELS.get(node, node)})
            await asyncio.sleep(0)

    final = await graph.ainvoke(state)
    collection: CollectionState = final["collection"]
    from app.agent.graph import TripResult

    result = TripResult(
        collection=collection,
        requirement=final.get("requirement"),
        feasibility=final.get("feasibility"),
        alternatives=final.get("alternatives", []),
        affordable_days=final.get("affordable_days"),
        itinerary=final.get("itinerary"),
        report=final.get("report"),
        progress=final.get("progress", []),
        notes=dedupe_notes(final.get("notes", [])),
        assumptions=collection.assumptions,
        transport=final.get("transport"),
        hotels=final.get("hotels"),
        booking_links=final.get("booking_links", []),
        narrative=final.get("narrative"),
    )
    yield _sse("done", _serialize(result))


@app.post("/api/trip/stream")
async def trip_endpoint(request: TripRequest) -> StreamingResponse:
    return StreamingResponse(
        trip_stream(request.text),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse(PAGE_PATH.read_text(encoding="utf-8"))
