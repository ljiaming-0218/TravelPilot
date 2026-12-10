from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import Enum
from pathlib import Path
from typing import Any, Literal, Protocol, Sequence

from app.models.poi import UNVERIFIED, Poi

ENRICHABLE_FIELDS = (
    "opening_hours",
    "ticket_price",
    "suggested_duration_hours",
)
COORD_FIELDS = ("lat", "lng", "coord_source")


class SourceTier(str, Enum):
    OFFICIAL = "official"
    WIKI = "wiki"
    THIRD_PARTY = "third_party"


_TIER_ORDER = {
    SourceTier.OFFICIAL: 0,
    SourceTier.WIKI: 1,
    SourceTier.THIRD_PARTY: 2,
}
_FACT_TIERS = (SourceTier.OFFICIAL, SourceTier.WIKI)


@dataclass(frozen=True)
class CandidateIdentity:
    """候选身份。匹配器只看这些字段，数值证据不进入匹配环节。"""

    key: str
    name: str
    address: str | None = None
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class CandidateEvidence:
    key: str
    field: str
    value: str | float
    tier: SourceTier
    source_url: str
    fetched_at: str
    raw: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CandidateEvidence:
        return cls(
            key=str(data["key"]),
            field=str(data["field"]),
            value=data["value"],
            tier=SourceTier(data["tier"]),
            source_url=str(data.get("source_url", "")),
            fetched_at=str(data.get("fetched_at", "")),
            raw=str(data.get("raw", "")),
        )


@dataclass(frozen=True)
class Candidate:
    identity: CandidateIdentity
    evidences: tuple[CandidateEvidence, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Candidate:
        ident = data["identity"]
        return cls(
            identity=CandidateIdentity(
                key=str(ident["key"]),
                name=str(ident["name"]),
                address=ident.get("address"),
                aliases=tuple(ident.get("aliases", ())),
            ),
            evidences=tuple(
                CandidateEvidence.from_dict({**e, "key": e.get("key", str(ident["key"]))})
                for e in data.get("evidences", ())
            ),
        )


class MatchResolver(Protocol):
    def choose(
        self,
        target_name: str,
        aliases: tuple[str, ...],
        candidates: Sequence[CandidateIdentity],
    ) -> str | None: ...


def _normalize(text: str) -> str:
    return "".join(text.split()).lower()


class SimilarityResolver:
    """标准库实现的候选匹配，不调用模型，不接触价格/时间/坐标。"""

    def __init__(self, threshold: float = 0.6) -> None:
        if not 0 < threshold <= 1:
            raise ValueError("threshold must be in (0, 1]")
        self.threshold = threshold

    def choose(
        self,
        target_name: str,
        aliases: tuple[str, ...],
        candidates: Sequence[CandidateIdentity],
    ) -> str | None:
        if not candidates:
            return None
        target = _normalize(target_name)
        names = [target] + [_normalize(a) for a in aliases if a]
        best_key: str | None = None
        best_score = 0.0
        for candidate in candidates:
            score = max(
                SequenceMatcher(None, name, _normalize(candidate.name)).ratio() for name in names
            )
            score = max(
                [score]
                + [
                    SequenceMatcher(None, name, _normalize(alias)).ratio()
                    for name in names
                    for alias in candidate.aliases
                    if alias
                ]
            )
            if score > best_score:
                best_key, best_score = candidate.key, score
        return best_key if best_score >= self.threshold else None


class EvidenceProvider(Protocol):
    def search(self, name: str, aliases: tuple[str, ...], city: str) -> list[Candidate]: ...


class StaticEvidenceProvider:
    """离线快照 provider。P3 接高德/Tavily 时换实现，决策逻辑不变。"""

    def __init__(
        self,
        candidates: Sequence[Candidate],
        resolver: MatchResolver | None = None,
    ) -> None:
        self.candidates = list(candidates)
        self.resolver = resolver or SimilarityResolver()

    @classmethod
    def from_json(cls, path: Path | str, resolver: MatchResolver | None = None) -> StaticEvidenceProvider:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        candidates = [Candidate.from_dict(item) for item in raw]
        return cls(candidates, resolver)

    def search(self, name: str, aliases: tuple[str, ...], city: str) -> list[Candidate]:
        matched: list[Candidate] = []
        for candidate in self.candidates:
            key = self.resolver.choose(name, aliases, [candidate.identity])
            if key == candidate.identity.key:
                matched.append(candidate)
        return matched


@dataclass(frozen=True)
class FieldDecision:
    field: str
    action: Literal["apply", "conflict", "note_only", "keep"]
    value: str | float | None = None
    source_url: str | None = None
    fetched_at: str | None = None
    detail: str = ""


@dataclass
class PoiEnrichment:
    poi_id: str
    source_poi: Poi
    decisions: list[FieldDecision] = field(default_factory=list)
    updates: dict[str, Any] = field(default_factory=dict)
    notes: str = ""

    @property
    def applied_fields(self) -> list[str]:
        return [d.field for d in self.decisions if d.action == "apply"]

    def poi(self) -> Poi:
        return apply_enrichment(self.source_poi, self)

    def to_dict(self) -> dict[str, Any]:
        return {
            "poi_id": self.poi_id,
            "applied_fields": self.applied_fields,
            "updates": self.updates,
            "notes": self.notes,
        }


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip() or UNVERIFIED in value
    return False


def _distinct(evidences: Sequence[CandidateEvidence]) -> dict[str, CandidateEvidence]:
    result: dict[str, CandidateEvidence] = {}
    for ev in evidences:
        result.setdefault(str(ev.value), ev)
    return result


def _decide_field(
    name: str,
    evidences: Sequence[CandidateEvidence],
) -> FieldDecision:
    usable = [e for e in evidences if not _is_empty(e.value) and e.source_url.strip()]
    if not usable:
        return FieldDecision(
            field=name,
            action="keep",
            detail="无可用证据（值为空、未获取或缺少来源 URL）",
        )

    best_tier = min(usable, key=lambda e: _TIER_ORDER[e.tier]).tier
    top = [e for e in usable if e.tier is best_tier]

    if best_tier is SourceTier.THIRD_PARTY:
        detail = "；".join(
            f"{e.value}（{e.raw or '无原文'}，来源 {e.source_url}）" for e in top
        )
        return FieldDecision(field=name, action="note_only", detail=detail)

    distinct = _distinct(top)
    if len(distinct) > 1:
        detail = "；".join(f"{value}（{ev.source_url}）" for value, ev in distinct.items())
        return FieldDecision(field=name, action="conflict", detail=f"{name} 同优先级来源冲突：{detail}")

    chosen = next(iter(distinct.values()))
    return FieldDecision(
        field=name,
        action="apply",
        value=chosen.value,
        source_url=chosen.source_url,
        fetched_at=chosen.fetched_at,
    )


def _decide_coordinates(
    poi: Poi,
    evidences: Sequence[CandidateEvidence],
) -> tuple[list[FieldDecision], list[str]]:
    notes: list[str] = []
    if (poi.lat is None) != (poi.lng is None):
        return [], ["经纬度只缺其一，不做单点补全，需成对证据"]

    if poi.lat is not None and poi.lng is not None:
        return [], []

    by_field = {
        name: [e for e in evidences if e.field == name and not _is_empty(e.value)]
        for name in COORD_FIELDS
    }

    for tier in _FACT_TIERS:
        lats = [e for e in by_field["lat"] if e.tier is tier and e.source_url.strip()]
        lngs = [e for e in by_field["lng"] if e.tier is tier and e.source_url.strip()]
        if not lats and not lngs:
            continue
        if not lats or not lngs:
            notes.append("坐标不完整：经纬度需来自同一来源层且成对出现")
            break
        if len(_distinct(lats)) > 1 or len(_distinct(lngs)) > 1:
            notes.append("坐标冲突：同一来源层出现多组经纬度，未采信")
            break

        sources = [
            e
            for e in by_field["coord_source"]
            if _TIER_ORDER[e.tier] <= _TIER_ORDER[tier] and e.source_url.strip()
        ]
        if not sources:
            notes.append("坐标缺少 coord_source 说明或来源 URL，未采信")
            break

        source = sources[0]
        return (
            [
                FieldDecision(
                    field="lat",
                    action="apply",
                    value=lats[0].value,
                    source_url=lats[0].source_url,
                    fetched_at=lats[0].fetched_at,
                ),
                FieldDecision(
                    field="lng",
                    action="apply",
                    value=lngs[0].value,
                    source_url=lngs[0].source_url,
                    fetched_at=lngs[0].fetched_at,
                ),
                FieldDecision(
                    field="coord_source",
                    action="apply",
                    value=source.value,
                    source_url=source.source_url,
                    fetched_at=source.fetched_at,
                ),
            ],
            notes,
        )

    notes.append("未找到可采信的成对坐标证据")
    return [], notes


def enrich_poi(
    poi: Poi,
    candidates: Sequence[Candidate],
    resolver: MatchResolver | None = None,
) -> PoiEnrichment:
    """只补空缺字段。数值一律来自证据原文，本函数不生成价格/时间/坐标。"""
    matcher = resolver or SimilarityResolver()
    notes: list[str] = []
    matched: list[Candidate] = []

    for candidate in candidates:
        key = matcher.choose(poi.name, tuple(poi.aliases), [candidate.identity])
        if key == candidate.identity.key:
            matched.append(candidate)

    if not matched:
        return PoiEnrichment(
            poi_id=poi.id,
            source_poi=poi,
            notes="未匹配到可信候选，未做任何补全",
        )

    evidences = [e for c in matched for e in c.evidences]
    decisions: list[FieldDecision] = []

    for name in ENRICHABLE_FIELDS:
        if not _is_empty(getattr(poi, name)):
            continue
        field_evidences = [e for e in evidences if e.field == name]
        decisions.append(_decide_field(name, field_evidences))
        if field_evidences and decisions[-1].action == "keep":
            notes.append(f"{name}：{decisions[-1].detail}")

    coord_decisions, coord_notes = _decide_coordinates(poi, evidences)
    decisions.extend(coord_decisions)
    notes.extend(coord_notes)

    for decision in decisions:
        if decision.action == "conflict":
            notes.append(decision.detail)
        elif decision.action == "note_only":
            notes.append(f"{decision.field} 仅有第三方线索，未采信为事实：{decision.detail}")

    updates: dict[str, Any] = {}
    for decision in decisions:
        if decision.action == "apply":
            updates[decision.field] = decision.value

    applied = [d for d in decisions if d.action == "apply"]
    if applied:
        urls = list(poi.source_urls)
        for decision in applied:
            if decision.source_url and decision.source_url not in urls:
                urls.append(decision.source_url)
        updates["source_urls"] = urls
        updates["verified_at"] = max(d.fetched_at for d in applied if d.fetched_at)

    return PoiEnrichment(
        poi_id=poi.id,
        source_poi=poi,
        decisions=decisions,
        updates=updates,
        notes=" ".join(n for n in notes if n),
    )


def apply_enrichment(poi: Poi, enrichment: PoiEnrichment) -> Poi:
    merged = poi.model_dump()
    merged.update(enrichment.updates)
    if enrichment.notes:
        merged["notes"] = " ".join(n for n in (poi.notes, enrichment.notes) if n)
    return Poi.model_validate(merged)


def enrich_catalog(
    pois: Sequence[Poi],
    provider: EvidenceProvider,
    city: str,
    resolver: MatchResolver | None = None,
) -> list[PoiEnrichment]:
    results: list[PoiEnrichment] = []
    for poi in pois:
        candidates = provider.search(poi.name, tuple(poi.aliases), city)
        results.append(enrich_poi(poi, candidates, resolver))
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="用证据快照补全文旅 POI 空缺字段（默认只输出报告，不写回）")
    parser.add_argument("--input", required=True, help="POI JSON 路径")
    parser.add_argument("--candidates", required=True, help="证据候选 JSON 路径")
    parser.add_argument("--city", default="成都")
    parser.add_argument("--report", help="报告输出路径，缺省打印到标准输出")
    parser.add_argument("--write", help="写回后的 POI JSON 路径；不给则不写回")
    args = parser.parse_args()

    raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
    pois = [Poi.model_validate(item) for item in raw["pois"]]
    provider = StaticEvidenceProvider.from_json(args.candidates)
    results = enrich_catalog(pois, provider, args.city)

    report = json.dumps([r.to_dict() for r in results], ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(report + "\n", encoding="utf-8")
    else:
        print(report)

    if args.write:
        applied = {r.poi_id: r for r in results if r.updates}
        for poi in pois:
            if poi.id in applied:
                poi = poi.model_copy(update=applied[poi.id].updates, deep=True)
                poi.notes = apply_enrichment(poi, applied[poi.id]).notes
        raw["pois"] = [poi.model_dump(mode="json") for poi in pois]
        Path(args.write).write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
