from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents.enrichment_agent import (
    Candidate,
    CandidateEvidence,
    CandidateIdentity,
    SourceTier,
    StaticEvidenceProvider,
    SimilarityResolver,
    enrich_catalog,
    enrich_poi,
    apply_enrichment,
)
from app.models.poi import Poi, UNVERIFIED


def poi(**overrides: object) -> Poi:
    data: dict[str, object] = {
        "id": "p1",
        "name": "某某景点",
        "opening_hours": UNVERIFIED,
        "ticket_price": UNVERIFIED,
        "suggested_duration_hours": UNVERIFIED,
        "verified_at": "2026-01-01",
    }
    data.update(overrides)
    return Poi.model_validate(data)


def identity(key: str = "c1", name: str = "某某景点", address: str | None = None) -> CandidateIdentity:
    return CandidateIdentity(key=key, name=name, address=address)


def evidence(
    field: str,
    value: str | float,
    *,
    key: str = "c1",
    tier: SourceTier = SourceTier.OFFICIAL,
    url: str = "https://example.org/official",
    fetched_at: str = "2026-12-09",
    raw: str = "",
) -> CandidateEvidence:
    return CandidateEvidence(
        key=key,
        field=field,
        value=value,
        tier=tier,
        source_url=url,
        fetched_at=fetched_at,
        raw=raw,
    )


def candidate(identity_: CandidateIdentity, *evidences: CandidateEvidence) -> Candidate:
    return Candidate(identity=identity_, evidences=tuple(evidences))


class ResolverProbe:
    """只验证接口形状：它拿到的候选身份里绝不能带数值字段。"""

    def __init__(self) -> None:
        self.seen: list[tuple[str, tuple[str, ...], list[object]]] = []

    def choose(
        self,
        target_name: str,
        aliases: tuple[str, ...],
        candidates: list[CandidateIdentity],
    ) -> str | None:
        self.seen.append((target_name, aliases, list(candidates)))
        return candidates[0].key if candidates else None


# --- 来源分级 ---------------------------------------------------------------


def test_official_single_value_is_applied() -> None:
    result = enrich_poi(
        poi(),
        [candidate(identity(), evidence("opening_hours", "09:00-17:00"))],
    )
    assert result.updates["opening_hours"] == "09:00-17:00"
    assert "https://example.org/official" in result.updates["source_urls"]
    assert result.updates["verified_at"] == "2026-12-09"
    assert result.applied_fields == ["opening_hours"]


def test_wiki_value_is_accepted_as_fact() -> None:
    result = enrich_poi(
        poi(),
        [
            candidate(
                identity(),
                evidence("ticket_price", "免费", tier=SourceTier.WIKI, url="https://wikidata.org/entity/Q1"),
            )
        ],
    )
    assert result.updates["ticket_price"] == "免费"


def test_third_party_only_goes_to_notes_not_fact() -> None:
    result = enrich_poi(
        poi(),
        [
            candidate(
                identity(),
                evidence(
                    "ticket_price",
                    "20 元",
                    tier=SourceTier.THIRD_PARTY,
                    url="https://ota.example.com/p/1",
                    raw="某 OTA 页面称 20 元",
                ),
            )
        ],
    )
    assert "ticket_price" not in result.updates
    assert result.poi().ticket_price == UNVERIFIED
    assert "20 元" in result.notes
    assert "https://ota.example.com/p/1" in result.notes


def test_official_wins_over_wiki_on_conflict() -> None:
    result = enrich_poi(
        poi(),
        [
            candidate(identity(), evidence("ticket_price", "10 元", url="https://official.example/ticket")),
            candidate(
                identity(key="c2"),
                evidence("ticket_price", "免费", tier=SourceTier.WIKI, url="https://wikidata.org/entity/Q2"),
            ),
        ],
    )
    assert result.updates["ticket_price"] == "10 元"


def test_same_tier_conflict_is_not_written() -> None:
    result = enrich_poi(
        poi(),
        [
            candidate(identity(), evidence("opening_hours", "09:00-17:00")),
            candidate(
                identity(key="c2"),
                evidence("opening_hours", "08:00-18:00", url="https://official.example/other"),
            ),
        ],
    )
    assert "opening_hours" not in result.updates
    assert "冲突" in result.notes


def test_evidence_without_source_url_is_rejected() -> None:
    result = enrich_poi(poi(), [candidate(identity(), evidence("ticket_price", "5 元", url=""))])
    assert "ticket_price" not in result.updates
    assert "来源" in result.notes


def test_empty_value_is_rejected() -> None:
    result = enrich_poi(poi(), [candidate(identity(), evidence("ticket_price", "   "))])
    assert "ticket_price" not in result.updates


# --- 只补空缺 ---------------------------------------------------------------


def test_already_verified_field_is_not_overwritten() -> None:
    result = enrich_poi(
        poi(
            opening_hours="08:00-17:30",
            verified_at="2026-01-02",
            source_urls=["https://existing.example/1"],
        ),
        [candidate(identity(), evidence("opening_hours", "09:00-17:00"))],
    )
    assert "opening_hours" not in result.updates
    updated = result.poi()
    assert updated.opening_hours == "08:00-17:30"
    assert updated.verified_at == "2026-01-02"


def test_unknown_field_is_ignored() -> None:
    result = enrich_poi(poi(), [candidate(identity(), evidence("telephone", "12345"))])
    assert result.updates == {}


# --- 坐标成对 ---------------------------------------------------------------


def test_coordinates_require_both_lat_and_lng() -> None:
    result = enrich_poi(
        poi(lat=None, lng=None),
        [candidate(identity(), evidence("lat", 30.65))],
    )
    assert "lat" not in result.updates
    assert "lng" not in result.updates
    assert "成对" in result.notes


def test_coordinate_pair_needs_coord_source() -> None:
    result = enrich_poi(
        poi(lat=None, lng=None),
        [
            candidate(
                identity(),
                evidence("lat", 30.65),
                evidence("lng", 104.07),
            )
        ],
    )
    assert "lat" not in result.updates
    assert "coord_source" in result.notes


def test_coordinate_pair_is_applied_with_source_note() -> None:
    result = enrich_poi(
        poi(lat=None, lng=None),
        [
            candidate(
                identity(),
                evidence("lat", 30.65),
                evidence("lng", 104.07),
                evidence("coord_source", "Wikidata Q1 P625，WGS84"),
            )
        ],
    )
    assert result.updates["lat"] == 30.65
    assert result.updates["lng"] == 104.07
    assert result.updates["coord_source"] == "Wikidata Q1 P625，WGS84"


# --- 候选匹配 ---------------------------------------------------------------


def test_resolver_only_receives_identity_not_values() -> None:
    probe = ResolverProbe()
    enrich_poi(
        poi(),
        [
            candidate(
                identity(name="某某景点", address="成都市青羊区"),
                evidence("ticket_price", "10 元"),
            )
        ],
        resolver=probe,
    )
    assert len(probe.seen) == 1
    assert probe.seen[0][0] == "某某景点"
    assert probe.seen[0][2][0].name == "某某景点"
    assert not any(hasattr(c, "value") for c in probe.seen[0][2])


def test_no_matching_candidate_leaves_poi_untouched() -> None:
    resolver = SimilarityResolver(threshold=0.95)
    result = enrich_poi(
        poi(name="玉林西路"),
        [candidate(identity(name=" totally unrelated "), evidence("ticket_price", "10 元"))],
        resolver=resolver,
    )
    assert result.updates == {}
    assert "未匹配" in result.notes


def test_unmatched_candidates_are_not_used_even_if_official() -> None:
    result = enrich_poi(
        poi(name="玉林西路"),
        [
            candidate(identity(key="c1", name="玉林西路"), evidence("opening_hours", "未获取")),
            candidate(identity(key="c2", name="成都博物馆"), evidence("ticket_price", "免费")),
        ],
        resolver=SimilarityResolver(threshold=0.95),
    )
    assert "ticket_price" not in result.updates


# --- 批量与写回 -------------------------------------------------------------


def test_apply_enrichment_returns_new_poi_with_merged_sources() -> None:
    original = poi(source_urls=["https://existing.example"])
    result = enrich_poi(
        original,
        [
            candidate(
                identity(),
                evidence("ticket_price", "8 元", url="https://new.example"),
            )
        ],
    )
    updated = apply_enrichment(original, result)
    assert updated.ticket_price == "8 元"
    assert updated.source_urls == ["https://existing.example", "https://new.example"]
    assert original.ticket_price == UNVERIFIED


def test_enrich_catalog_keeps_order_and_is_dry_run() -> None:
    first = poi(id="p1", name="甲景点")
    second = poi(id="p2", name="乙景点")
    provider = StaticEvidenceProvider(
        [
            candidate(identity(key="c1", name="甲景点"), evidence("ticket_price", "免费")),
            candidate(identity(key="c2", name="乙景点"), evidence("opening_hours", "09:00-17:00")),
        ]
    )
    results = enrich_catalog([first, second], provider, city="成都")
    assert [r.poi_id for r in results] == ["p1", "p2"]
    assert results[0].updates["ticket_price"] == "免费"
    assert results[1].updates["opening_hours"] == "09:00-17:00"
    assert first.ticket_price == UNVERIFIED
    assert second.opening_hours == UNVERIFIED


def test_static_provider_loads_snapshot_from_json(tmp_path: Path) -> None:
    snapshot = [
        {
            "identity": {"key": "c1", "name": "某某景点", "address": None},
            "evidences": [
                {
                    "field": "ticket_price",
                    "value": "12 元",
                    "tier": "official",
                    "source_url": "https://official.example/ticket",
                    "fetched_at": "2026-12-09",
                    "raw": "",
                }
            ],
        }
    ]
    path = tmp_path / "candidates.json"
    path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    provider = StaticEvidenceProvider.from_json(path)
    results = enrich_catalog([poi()], provider, city="成都")
    assert results[0].updates["ticket_price"] == "12 元"


def test_result_poi_revalidates_poi_model() -> None:
    result = enrich_poi(
        poi(source_urls=[]),
        [candidate(identity(), evidence("ticket_price", "5 元"))],
    )
    assert result.poi().source_urls == ["https://example.org/official"]
