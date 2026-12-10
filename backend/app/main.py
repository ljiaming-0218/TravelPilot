from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

from app import config
from app.agent.graph import (
    NODE_SEQUENCE,
    TripDeps,
    build_graph,
    dedupe_notes,
    default_matrix_source,
    default_poi_source,
    default_transport_source,
)
from app.agents import transport_agent
from app.agents.super_agent import CollectionState
from app.agents.verifier import verify
from app.models.itinerary import Itinerary
from app.models.poi import Poi
from app.services import budget_service
from app.services import itinerary as itinerary_service
from app.services import incremental as incremental_service
from app.services import preferences as pref_service
from app.services import ticket_budget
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


class ExportRequest(BaseModel):
    itinerary: dict
    narrative: str | None = None
    notes: list[str] | None = None


class PreferenceRequest(BaseModel):
    key: str
    value: str
    source_text: str


@app.post("/api/trip/export")
async def export_itinerary(request: ExportRequest) -> dict:
    """把前端已生成的行程渲染成 Markdown。景点库从快照重新加载，不信任前端传来的价格。

    请求里的 budget 一律丢弃：导出只渲染时间线与需求，预算表由后端按行程重算，
    避免把前端传来的金额原样渲染成一份看似闭合的预算表。
    """
    raw = dict(request.itinerary)
    raw.pop("budget", None)
    itinerary = Itinerary.model_validate(raw)
    pois: list[Poi] = default_poi_source(itinerary.requirement.destination_city)
    # 预算由后端重算，不采信请求里的任何金额
    ticket_items = ticket_budget.build_ticket_items(itinerary.days, pois)
    itinerary = itinerary.model_copy(
        update={
            "budget": budget_service.estimate_budget(
                itinerary.requirement,
                budget_service.load_city_ranges(),
                ticket_items,
            )
        }
    )
    # 偏好解释写进行程单
    notes = list(request.notes or [])
    store = pref_service.load()
    for pref in store.preferences:
        explanation = store.explain(pref.key)
        if explanation:
            notes.append(explanation)
    md = itinerary_service.export_markdown(
        itinerary, pois, narrative=request.narrative, notes=notes
    )
    return {"markdown": md}


@app.post("/api/trip/change")
async def change_itinerary(request: dict) -> dict:
    """增量修改。换景点走局部重排（冻结交通与酒店），其余改动要求全量重跑。

    只接收景点 id 与需求，不接收前端算好的时间、价格或预算表：
    请求里的 budget 字段一律丢弃，预算由后端按新行程重算，校验由 verifier 重跑。
    """
    raw_itinerary = dict(request.get("itinerary") or {})
    # 红线：价格只来自工具结果。前端回传的预算金额一律不采信，
    # 否则把门票改成 0 元就能得到一份「预算闭合」的行程单。
    raw_itinerary.pop("budget", None)
    itinerary = Itinerary.model_validate(raw_itinerary)
    change = incremental_service.ChangeRequest.model_validate(request.get("change") or {})
    city = itinerary.requirement.destination_city
    pois: list[Poi] = default_poi_source(city)
    matrix = default_matrix_source(pois)

    # 冻结项：跨城交通与住宿来自后端自己的数据源，不从请求里取。
    transport_plan = transport_agent.plan_transport(
        origin=itinerary.requirement.origin_city,
        destination=itinerary.requirement.destination_city,
        depart_date=itinerary.requirement.start_date,
        people=itinerary.requirement.people,
        options=default_transport_source(
            itinerary.requirement.origin_city,
            itinerary.requirement.destination_city,
            itinerary.requirement.start_date,
        ),
        preference=itinerary.requirement.transport_pref,
    )
    frozen_extra = [transport_plan.item] if transport_plan.item else []

    try:
        result = incremental_service.apply_change(
            itinerary, change, pois, matrix, frozen_extra_items=frozen_extra
        )
    except ValueError as exc:
        return {"error": str(exc), "needs_full_rerun": False, "itinerary": None}

    scope = result.scope
    report = None
    if result.itinerary is not None:
        lookup = {p.id: p for p in pois}
        verification = verify(result.itinerary, lookup)
        report = {
            "passed": verification.passed,
            "errors": [i.model_dump(mode="json") for i in verification.errors],
            "warnings": [i.model_dump(mode="json") for i in verification.warnings],
        }
    return {
        "scope": {
            "replan_days": list(scope.replan_days),
            "recluster": scope.recluster,
            "rebook_lodging": scope.rebook_lodging,
            "requery_transport": scope.requery_transport,
            "full_rerun": scope.full_rerun,
            "description": scope.describe(),
        },
        "needs_full_rerun": result.needs_full_rerun,
        "itinerary": result.itinerary.model_dump(mode="json") if result.itinerary else None,
        "report": report,
        "notes": result.notes + (transport_plan.notes if result.itinerary else []),
    }


@app.get("/api/preferences")
async def get_preferences() -> dict:
    return pref_service.load().model_dump(mode="json")


@app.post("/api/preferences")
async def add_preference(request: PreferenceRequest) -> dict:
    store = pref_service.load()
    from datetime import datetime

    store = pref_service.remember(
        store, request.key, request.value, request.source_text, now=datetime.now()
    )
    pref_service.save(store)
    return store.model_dump(mode="json")


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse(PAGE_PATH.read_text(encoding="utf-8"))
