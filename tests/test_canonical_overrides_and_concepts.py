"""Unit tests for canon-3.1 brand decisions, GTIN validation, overrides, and concept views."""

from __future__ import annotations

import pytest

from app.canonical.normalize import (
    ALL_RULES,
    NORMALIZER_VERSION,
    BrandDecisions,
    SourceRow,
    build_canonical_names,
    normalize_corpus,
)
from app.canonical.overrides import slugify_key, validate_override_payload
from app.canonical.pages import (
    render_canonical_detail,
    render_canonical_list,
    render_concept_detail,
    render_concepts_list,
    render_overrides_page,
)
from app.catalog.v2.canonical_read import _reference_store_badge, search_tokens


def _row(name: str, brand: str = "", retailer: str = "atacadao", cats=(), gtin: str = "", id: int = 1):
    return SourceRow(id, retailer, name, brand, gtin, tuple(cats))


def test_normalizer_version_bumped_to_canon_3_1() -> None:
    assert NORMALIZER_VERSION == "canon-3.1"


def test_approved_db_brand_promotes_inferred_item_from_b1_to_a2() -> None:
    rows = [
        _row("Biscoito Recheado Treloso Chocolate 130g", "Treloso", "a", id=1),
        _row("Biscoito Recheado Treloso Morango 130g", "Treloso", "a", id=2),
        _row("Biscoito Recheado Treloso Limao 130g", "Treloso", "a", id=3),
        _row("Biscoito Wafer Treloso Baunilha 115g", "", "b", id=4),
    ]
    without = {x.id: x for x in normalize_corpus(rows, ALL_RULES)}
    assert without[4].brand_origin == "inferred"
    assert without[4].group == "B1"

    decisions = BrandDecisions(approved={"treloso": "Treloso"})
    with_dec = {x.id: x for x in normalize_corpus(rows, ALL_RULES, decisions=decisions)}
    assert with_dec[4].brand_key == "treloso"
    assert with_dec[4].brand_origin == "inferred"
    assert with_dec[4].group == "A2"


def test_brand_alias_unifies_brand_key_across_retailers() -> None:
    rows = [
        _row("Café Torrado e Moído 3 Corações 500g", "3 Corações", "a", id=1),
        _row("Café Torrado e Moído Tres Coracoes 500g", "Três Corações", "b", id=2),
    ]
    decisions = BrandDecisions(
        approved={"3coracoes": "3 Corações"},
        aliases={"trescoracoes": "3coracoes"},
        alias_surfaces={"tres coracoes": "3coracoes"},
    )
    items = {x.id: x for x in normalize_corpus(rows, ALL_RULES, decisions=decisions)}
    assert items[1].brand_key == "3coracoes"
    assert items[2].brand_key == "3coracoes"
    assert items[1].group == "A1"
    assert items[2].group == "A1"


def test_blocked_db_brand_is_dropped_as_invalid() -> None:
    rows = [_row("Salgadinho Sabor Queijo 100g", "MarcaFalsa", "a", id=1)]
    decisions = BrandDecisions(blocked=frozenset({"marcafalsa"}))
    items = normalize_corpus(rows, ALL_RULES, decisions=decisions)
    assert items[0].brand_key == ""
    assert items[0].brand_origin == "none"


def test_invalid_checksum_gtin_never_creates_a1_match() -> None:
    # 7891000100104 has an invalid EAN-13 check digit (valid is 7891000100103).
    rows = [
        _row("Produto Alfa Especial 500g", "Alfa", "a", gtin="7891000100104", id=1),
        _row("Produto Beta Diferente 500g", "Beta", "b", gtin="7891000100104", id=2),
    ]
    items = normalize_corpus(rows, ALL_RULES)
    assert all(not x.gtin_match for x in items)
    assert all("gtin_bad_checksum" in x.flags for x in items)
    assert all(x.group == "A2" for x in items)


def test_accented_brand_not_duplicated_in_canonical_name() -> None:
    rows = [
        _row("Manteiga Aviação Com Sal 200g", "Aviacao", "a", id=1),
        _row("Açúcar União Refinado 1kg", "Uniao", "a", id=2),
    ]
    items = normalize_corpus(rows, ALL_RULES)
    build_canonical_names(items[0])
    build_canonical_names(items[1])
    assert items[0].canonical_name.lower().count("avia") == 1
    assert items[1].canonical_name.lower().count("uni") == 1


def test_search_tokens_strip_portuguese_connectors_and_accents() -> None:
    assert search_tokens("peito de frango") == ["peito", "frango"]
    assert search_tokens("Filé de Peito com Osso") == ["file", "peito", "osso"]
    assert search_tokens("Café 3 Corações") == ["cafe", "3", "coracoes"]
    assert search_tokens("   ") == []


def test_reference_store_badge_identifies_non_local_stores() -> None:
    assert _reference_store_badge("Hortolândia", "campinas") is None
    assert _reference_store_badge("Monte Mor", "campinas") is None
    assert _reference_store_badge("Campinas", "campinas") == "Referência · Campinas"
    assert _reference_store_badge("Nacional", "online") == "Referência · Online"


def test_validate_override_payload_sku_and_concept() -> None:
    sku = validate_override_payload(
        {
            "scope_type": "identity_key",
            "source_identity_key": "heineken|cerveja sleek|350ml|0",
            "override_kind": "sku",
            "target_key": "gtin:78936683",
            "target_name": "Cerveja Heineken Lata 350 ml",
            "target_department": "Bebidas",
            "note": "Mesclar sleek com lata 350ml",
        }
    )
    assert sku["locked"] is True
    assert sku["target_key"] == "gtin:78936683"

    concept = validate_override_payload(
        {
            "scope_type": "source_product",
            "source_product_id": "42",
            "override_kind": "concept",
            "target_name": "Peito de Frango",
            "comparison_unit": "kg",
            "comparison_quantity": "1000",
        }
    )
    assert concept["source_product_id"] == 42
    assert concept["target_key"] == "peito-de-frango"
    assert concept["comparison_unit"] == "g"

    with pytest.raises(ValueError):
        validate_override_payload({"scope_type": "bad", "override_kind": "sku"})
    with pytest.raises(ValueError):
        validate_override_payload(
            {"scope_type": "source_product", "source_product_id": "abc", "override_kind": "sku", "target_name": "X"}
        )


def test_slugify_key_handles_accents() -> None:
    assert slugify_key("Peito de Frango (Congelado)") == "peito-de-frango-congelado"
    assert slugify_key("Maçã Fuji") == "maca-fuji"


def test_rendered_sku_concept_and_override_pages_escape_and_include_controls() -> None:
    sku_html = render_canonical_list(
        stats={
            "listings_comparable": 100,
            "listings_with_unit_price": 90,
            "listings_gtin_unified": 50,
            "listings_identity_locked": 2,
            "coverage_percent": 90.0,
            "by_group": {"A1": 80, "A2": 20},
            "priced_by_group": {"A1": 75, "A2": 15},
        },
        results=[
            {
                "identity_key": "gtin:78936683",
                "canonical_name": "Cerveja Heineken 330 ml",
                "department": "Bebidas",
                "offers": 5,
                "retailers": 4,
                "coverage_group": "A1",
                "unit": "L",
                "min_unit_price": 15.12,
                "max_unit_price": 18.0,
                "is_gtin": True,
                "spread_percent": 19.05,
            }
        ],
        total_results=1,
        page=1,
        page_size=50,
        product="peito de frango",
        department=None,
        only_covered=True,
        min_retailers=2,
    )
    assert "Por conceito" in sku_html
    assert "GTIN" in sku_html
    assert "cn-check" in sku_html

    detail_html = render_canonical_detail(
        {
            "identity_key": "gtin:78936683",
            "canonical_name": "Cerveja Heineken 330 ml",
            "department": "Bebidas",
            "coverage_group": "A1",
            "comparison_unit": "ml",
            "identity_locked": False,
            "concept_key": "cerveja",
            "concept_name": "Cerveja",
            "offers": [
                {
                    "listing_id": 1,
                    "source_product_id": 10,
                    "product_name": "Cerveja Heineken 330ml",
                    "gtin": "78936683",
                    "retailer": "Max Atacadista",
                    "retailer_slug": "max-atacadista",
                    "store": "Max Campinas",
                    "reference_store_badge": "Referência · Campinas",
                    "price": 5.49,
                    "comparison_quantity": 330,
                    "base_unit": "ml",
                    "unit": "L",
                    "unit_price": 16.64,
                    "coverage_group": "A1",
                    "identity_locked": False,
                    "is_offer": True,
                }
            ],
            "best_by_retailer": [
                {
                    "listing_id": 1,
                    "source_product_id": 10,
                    "product_name": "Cerveja Heineken 330ml",
                    "gtin": "78936683",
                    "retailer": "Max Atacadista",
                    "retailer_slug": "max-atacadista",
                    "store": "Max Campinas",
                    "reference_store_badge": "Referência · Campinas",
                    "price": 5.49,
                    "comparison_quantity": 330,
                    "base_unit": "ml",
                    "unit": "L",
                    "unit_price": 16.64,
                    "coverage_group": "A1",
                    "identity_locked": False,
                    "is_offer": True,
                }
            ],
        }
    )
    assert "Referência · Campinas" in detail_html
    assert "330 ml" in detail_html
    assert "Salvar com lock" in detail_html

    concept_html = render_concepts_list(
        stats={"concepts_total": 10, "concepts_multi_retailer": 8, "overrides_sku": 1, "overrides_concept": 2},
        results=[
            {
                "concept_key": "peito-de-frango",
                "concept_name": "Peito de Frango",
                "department": "Açougue",
                "concept_source": "llm",
                "base_unit": "g",
                "unit": "kg",
                "offers": 12,
                "retailers": 5,
                "sku_count": 7,
                "min_unit_price": 16.99,
                "max_unit_price": 24.90,
                "cheapest_retailer": "Tenda Atacado",
                "cheapest_store": "Tenda Hortolândia",
                "cheapest_reference_badge": None,
                "spread_percent": 46.56,
            }
        ],
        total_results=1,
        page=1,
        page_size=50,
        query="peito de frango",
        department=None,
        unit="g",
        min_retailers=2,
    )
    assert "Peito de Frango" in concept_html
    assert "R$ 16,99/kg" in concept_html

    concept_detail_html = render_concept_detail(
        {
            "concept_key": "peito-de-frango",
            "concept_name": "Peito de Frango",
            "department": "Açougue",
            "concept_source": "llm",
            "base_unit": "g",
            "unit": "kg",
            "available_units": ["g"],
            "retailers_count": 1,
            "sku_count": 1,
            "offers": [
                {
                    "listing_id": 2,
                    "source_product_id": 22,
                    "product_name": "Filé Peito Frango Sadia 1kg",
                    "retailer": "Tenda Atacado",
                    "retailer_slug": "tenda",
                    "store": "Tenda Hortolândia",
                    "reference_store_badge": None,
                    "price": 16.99,
                    "comparison_quantity": 1000,
                    "base_unit": "g",
                    "unit": "kg",
                    "unit_price": 16.99,
                    "identity_key": "gtin:7893000394209",
                    "concept_locked": False,
                    "is_offer": True,
                }
            ],
            "best_by_retailer": [
                {
                    "listing_id": 2,
                    "source_product_id": 22,
                    "product_name": "Filé Peito Frango Sadia 1kg",
                    "retailer": "Tenda Atacado",
                    "retailer_slug": "tenda",
                    "store": "Tenda Hortolândia",
                    "reference_store_badge": None,
                    "price": 16.99,
                    "comparison_quantity": 1000,
                    "base_unit": "g",
                    "unit": "kg",
                    "unit_price": 16.99,
                    "identity_key": "gtin:7893000394209",
                    "concept_locked": False,
                    "is_offer": True,
                }
            ],
        }
    )
    assert "1 kg" in concept_detail_html
    assert "ver SKU" in concept_detail_html

    ov_html = render_overrides_page(
        [
            {
                "id": 7,
                "scope_type": "source_product",
                "source_product_id": 123,
                "source_retailer": "GoodBom",
                "source_product_name": "Cerveja Heineken 350ml",
                "source_external_id": "EXT-1",
                "source_identity_key": None,
                "override_kind": "sku",
                "target_key": "gtin:78936683",
                "target_name": "Cerveja Heineken 350 ml",
                "target_department": "Bebidas",
                "comparison_unit": "ml",
                "comparison_quantity": 350.0,
                "note": "Teste",
                "target_retailers": [
                    {
                        "retailer_slug": "goodbom",
                        "retailer": "GoodBom",
                        "min_price": 4.99,
                        "min_unit_price": 14.26,
                        "unit": "L",
                    },
                    {
                        "retailer_slug": "atacadao",
                        "retailer": "Atacadão",
                        "min_price": 4.49,
                        "min_unit_price": 12.83,
                        "unit": "L",
                    },
                ],
            }
        ],
        retailers=(("goodbom", "GoodBom"), ("atacadao", "Atacadão")),
    )
    assert "Revogar" in ov_html
    assert "+ Adicionar mercados" in ov_html
    assert "2 mercados neste grupo" in ov_html
    assert "Atacadão" in ov_html
    assert "Cerveja Heineken 350 ml" in ov_html
    assert "Vincular dois produtos pelo nome" in ov_html
    assert "/canonical/api/products/pick" in ov_html
    assert "/canonical/api/overrides/batch" in ov_html
    assert "Unificar selecionados entre si" in ov_html
    assert "GoodBom" in ov_html


def test_coverage_score_candidate_ranks_matching_brand_and_size_highest() -> None:
    from app.canonical.coverage import score_candidate

    orphan = {
        "canonical_name": "Cerveja Heineken Lata 350 ml",
        "product_name": "CERVEJA HEINEKEN LATA 350ML",
        "brand_key": "heineken",
        "department": "Bebidas",
        "base_unit": "ml",
        "comparison_quantity": 350.0,
    }
    good = {
        "canonical_name": "Cerveja Sleek Heineken 350 ml",
        "brand_key": "heineken",
        "department": "Bebidas",
        "base_unit": "ml",
        "comparison_quantity": 350.0,
    }
    wrong_size = {
        "canonical_name": "Cerveja Keg Heineken 5 L",
        "brand_key": "heineken",
        "department": "Bebidas",
        "base_unit": "ml",
        "comparison_quantity": 5000.0,
    }
    wrong_brand = {
        "canonical_name": "Cerveja Brahma Lata 350 ml",
        "brand_key": "brahma",
        "department": "Bebidas",
        "base_unit": "ml",
        "comparison_quantity": 350.0,
    }
    s_good = score_candidate(orphan, good)
    s_size = score_candidate(orphan, wrong_size)
    s_brand = score_candidate(orphan, wrong_brand)
    assert s_good >= 85
    assert s_good > s_size
    assert s_good > s_brand


def test_render_coverage_page_includes_scoreboard_filters_and_target_picker() -> None:
    from app.canonical.coverage import ORPHAN_REASONS
    from app.canonical.pages import render_coverage_page

    html = render_coverage_page(
        scoreboard={
            "total_skus": 1000,
            "matched_2plus": 400,
            "orphan_1": 600,
            "orphan_no_gtin_a": 250,
            "orphan_gtin": 300,
            "orphan_review": 50,
            "locked_sku_overrides": 3,
            "cross_pct": 40.0,
            "retailers": [
                {
                    "slug": "goodbom",
                    "name": "GoodBom",
                    "total_skus": 500,
                    "matched_2plus": 150,
                    "orphan_1": 350,
                    "cross_pct": 30.0,
                }
            ],
        },
        orphans={
            "total": 1,
            "page": 1,
            "page_size": 25,
            "items": [
                {
                    "source_product_id": 99,
                    "listing_id": 123,
                    "identity_key": "heineken|cerveja lata|350ml|0",
                    "canonical_name": "Cerveja Heineken Lata 350 ml",
                    "product_name": "Cerveja Heineken Lata 350ml",
                    "brand": "Heineken",
                    "brand_key": "heineken",
                    "gtin": "",
                    "department": "Bebidas",
                    "coverage_group": "A2",
                    "is_gtin": False,
                    "retailer_slug": "goodbom",
                    "retailer": "GoodBom",
                    "store": "GoodBom Hortolândia",
                    "reference_store_badge": None,
                    "price": 5.49,
                    "comparison_quantity": 350.0,
                    "base_unit": "ml",
                    "unit": "L",
                    "unit_price": 15.69,
                    "identity_locked": False,
                    "suggestions": [
                        {
                            "score": 95,
                            "identity_key": "gtin:7896045506873",
                            "canonical_name": "Cerveja Sleek Heineken 350 ml",
                            "department": "Bebidas",
                            "retailers": 2,
                            "offers": 4,
                            "unit": "L",
                            "min_unit_price": 13.97,
                            "is_gtin": True,
                            "already_in_retailer": False,
                            "members": [
                                {
                                    "source_product_id": 201,
                                    "external_id": "AR-1",
                                    "retailer_slug": "arena-atacado",
                                    "retailer": "Arena Atacado",
                                    "store": "Arena",
                                    "product_name": "Cerveja Heineken Lata Sleek 350ml",
                                    "brand": "Heineken",
                                    "gtin": "7896045506873",
                                    "department": "Bebidas",
                                    "price": 4.89,
                                    "comparison_quantity": 350.0,
                                    "base_unit": "ml",
                                    "unit": "L",
                                    "unit_price": 13.97,
                                },
                                {
                                    "source_product_id": 202,
                                    "external_id": "SV-2",
                                    "retailer_slug": "sao-vicente",
                                    "retailer": "São Vicente",
                                    "store": "São Vicente",
                                    "product_name": "Cerveja Heineken Zero 350ml",
                                    "brand": "Heineken",
                                    "gtin": "",
                                    "department": "Mercearia",
                                    "price": 5.19,
                                    "comparison_quantity": 350.0,
                                    "base_unit": "ml",
                                    "unit": "L",
                                    "unit_price": 14.83,
                                },
                            ],
                        }
                    ],
                }
            ],
        },
        retailer="goodbom",
        department="Bebidas",
        reason="no_gtin_a",
        query="heineken",
        reasons=ORPHAN_REASONS,
    )
    assert "Cobertura &amp; Órfãos" in html
    assert "GoodBom" in html
    assert "🔒 Vincular ao grupo (2)" in html
    assert "🔒 Só com este" in html
    assert "Cerveja Heineken Lata Sleek 350ml" in html
    assert "Cerveja Heineken Zero 350ml" in html
    assert "cov-dept-diff" in html
    assert "/canonical/api/overrides/pair" in html
    assert "cov-target-ret" in html
    assert "/canonical/api/coverage/targets" in html


def test_link_isolated_pair_rejects_same_or_invalid_ids() -> None:
    import pytest

    from app.canonical.overrides import link_isolated_pair

    with pytest.raises(ValueError, match="distintos"):
        link_isolated_pair(None, orphan_source_product_id=10, target_source_product_id=10)
    with pytest.raises(ValueError, match="inválido"):
        link_isolated_pair(None, orphan_source_product_id="abc", target_source_product_id=10)
