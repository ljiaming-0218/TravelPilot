from __future__ import annotations

import datetime
import json

import pytest

from app.tools import cache


def test_ticket_and_hours_cache_for_months() -> None:
    assert cache.TTL["poi_static"] == datetime.timedelta(days=180)


def test_commute_matrix_cache_for_seven_days() -> None:
    assert cache.TTL["commute_matrix"] == datetime.timedelta(days=7)


def test_price_is_never_cached() -> None:
    """票价与余票不缓存：TTL 表里根本不该有这个类别。"""
    assert "price" not in cache.TTL
    assert "fare" not in cache.TTL
    assert "seat" not in cache.TTL


def test_fresh_entry_is_returned(tmp_path) -> None:
    store = cache.CacheStore(tmp_path / "c.json")
    store.put("poi_static", "k1", {"v": 1})
    assert store.get("poi_static", "k1") == {"v": 1}


def test_expired_entry_is_not_returned(tmp_path) -> None:
    store = cache.CacheStore(tmp_path / "c.json")
    old = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=400)
    store.put("poi_static", "k1", {"v": 1}, now=old)
    assert store.get("poi_static", "k1") is None


def test_commute_matrix_expires_after_seven_days(tmp_path) -> None:
    store = cache.CacheStore(tmp_path / "c.json")
    eight_days_ago = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=8)
    store.put("commute_matrix", "k1", {"v": 1}, now=eight_days_ago)
    assert store.get("commute_matrix", "k1") is None


def test_price_category_cannot_be_cached(tmp_path) -> None:
    """票价类写入必须直接拒绝，不是靠调用方自觉。"""
    store = cache.CacheStore(tmp_path / "c.json")
    with pytest.raises(ValueError):
        store.put("price", "k1", {"v": 1})
    assert store.get("price", "k1") is None


def test_unknown_category_cannot_be_cached(tmp_path) -> None:
    store = cache.CacheStore(tmp_path / "c.json")
    with pytest.raises(ValueError):
        store.put("whatever", "k1", {"v": 1})


def test_cache_persists_to_disk(tmp_path) -> None:
    path = tmp_path / "c.json"
    store = cache.CacheStore(path)
    store.put("poi_static", "k1", {"v": 42})
    reloaded = cache.CacheStore(path)
    assert reloaded.get("poi_static", "k1") == {"v": 42}


def test_cache_file_is_valid_json(tmp_path) -> None:
    path = tmp_path / "c.json"
    store = cache.CacheStore(path)
    store.put("poi_static", "k1", {"v": 1})
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "entries" in data


def test_missing_cache_file_is_not_an_error(tmp_path) -> None:
    store = cache.CacheStore(tmp_path / "nope.json")
    assert store.get("poi_static", "k1") is None


def test_corrupt_cache_file_is_ignored(tmp_path) -> None:
    path = tmp_path / "c.json"
    path.write_text("not json at all", encoding="utf-8")
    store = cache.CacheStore(path)
    assert store.get("poi_static", "k1") is None


# --- 降量 ---------------------------------------------------------------------


def test_matrix_only_for_same_cluster_pairs() -> None:
    """只算同一分区内矩阵：跨区不查，省配额。"""
    clusters = [["a", "b"], ["c", "d"]]
    pairs = cache.intra_cluster_pairs(clusters)
    assert ("a", "b") in pairs
    assert ("c", "d") in pairs
    assert ("a", "c") not in pairs
    assert ("b", "d") not in pairs


def test_pairs_are_directed() -> None:
    """A→B 与 B→A 时长不同，两个方向都要查。"""
    clusters = [["a", "b"]]
    pairs = cache.intra_cluster_pairs(clusters)
    assert ("a", "b") in pairs
    assert ("b", "a") in pairs


def test_no_self_pairs() -> None:
    clusters = [["a", "b"]]
    assert ("a", "a") not in cache.intra_cluster_pairs(clusters)


def test_pair_count_is_far_lower_than_full_matrix() -> None:
    """18 个景点分 3 区：全量矩阵 306 条边，分区内只需 54 条。"""
    clusters = [list("abcdef"), list("ghijkl"), list("mnopqr")]
    assert len(cache.intra_cluster_pairs(clusters)) == 3 * 6 * 5


def test_single_poi_cluster_has_no_pairs() -> None:
    assert cache.intra_cluster_pairs([["a"], ["b"]]) == []
