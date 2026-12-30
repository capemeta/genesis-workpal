"""Unit tests for canonical marketplace category normalization and facet collapsing."""

from __future__ import annotations

from jiuwenswarm.server.runtime.marketplace.listing import (
    build_category_facets,
    filter_cards,
    normalize_market_category_label,
    resolve_category,
)


def test_normalize_market_category_label_maps_aliases_and_collapses_uncategorized() -> None:
    assert normalize_market_category_label("Office Productivity") == "Office Productivity"
    assert normalize_market_category_label("Office & Productivity") == "Office Productivity"
    assert normalize_market_category_label("office-productivity") == "Office Productivity"
    assert normalize_market_category_label("办公效率") == "Office Productivity"

    assert normalize_market_category_label("Multimodal & Media") == "Multimodal & Media"
    assert normalize_market_category_label("multimodal-media") == "Multimodal & Media"
    assert normalize_market_category_label("多模态媒体") == "Multimodal & Media"

    assert normalize_market_category_label("education") == "Education & Training"
    assert normalize_market_category_label("education-training") == "Education & Training"
    assert normalize_market_category_label("legal") == "Compliance & Legal"
    assert normalize_market_category_label("engineering") == "Software Development"
    assert normalize_market_category_label("business-operations") == "Business & Operations"
    assert normalize_market_category_label("商业运营") == "Business & Operations"

    for empty_like in ("", "   ", None, "other", "Other", "others", "其他", "未分类"):
        assert normalize_market_category_label(empty_like) == ""


def test_build_category_facets_never_emits_duplicate_other_bucket() -> None:
    cards = [
        {"id": "1", "category": ""},
        {"id": "2", "category": "其他"},
        {"id": "3", "category": "other"},
        {"id": "4", "category": "Office & Productivity"},
        {"id": "5", "category": "Office Productivity"},
        {"id": "6", "category": "education"},
        {"id": "7", "category": "legal"},
        {"id": "8", "category": "engineering"},
    ]
    facets = build_category_facets(cards)
    by_cat = {entry["category"]: entry["count"] for entry in facets}
    assert by_cat == {
        "": 3,
        "Office Productivity": 2,
        "Education & Training": 1,
        "Compliance & Legal": 1,
        "Software Development": 1,
    }


def test_filter_cards_matches_canonical_ids_aliases_and_other() -> None:
    cards = [
        {"id": "a", "category": ""},
        {"id": "b", "category": "其他"},
        {"id": "c", "category": "Office & Productivity"},
        {"id": "d", "category": "education"},
        {"id": "e", "category": "Multimodal & Media"},
    ]

    assert [c["id"] for c in filter_cards(cards, category="other")] == ["a", "b"]
    assert [c["id"] for c in filter_cards(cards, category="其他")] == ["a", "b"]
    assert [c["id"] for c in filter_cards(cards, category="office-productivity")] == ["c"]
    assert [c["id"] for c in filter_cards(cards, category="education-training")] == ["d"]
    assert [c["id"] for c in filter_cards(cards, category="multimodal-media")] == ["e"]
    assert resolve_category("all") == ""
