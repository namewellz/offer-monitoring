"""Leitura da lista canônica (SKU) e da visão por Conceito — uma tabela, sem joins.

Tudo o que as telas precisam já está projetado em ``store_listings``,
``canonical_products`` e ``canonical_concepts`` no momento da escrita.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.catalog.v2.read import release_read_transaction
from app.db.models_v2 import (
    CanonicalConcept,
    CanonicalOverride,
    CanonicalProduct,
    StoreListing,
)

# Grupos em que a identidade canônica é confiável para comparação.
COMPARABLE_GROUPS = ("A1", "A2")

_SEARCH_STOPWORDS = frozenset(
    {"de", "da", "do", "das", "dos", "com", "sem", "para", "por", "em", "e", "a", "o", "as", "os"}
)
_ACCENT_FROM = "áàâãäåéèêëíìîïóòôõöúùûüçñ"
_ACCENT_TO = "aaaaaaeeeeiiiiooooouuuucn"
_LOCAL_CITIES = frozenset({"hortolandia", "monte mor"})


def _fold_ascii(value: str | None) -> str:
    norm = unicodedata.normalize("NFKD", value or "")
    return "".join(c for c in norm if not unicodedata.combining(c)).casefold()


def search_tokens(query: str | None) -> list[str]:
    """Quebra a busca em tokens sem acento e sem conectivos (ex.: 'peito de frango' -> ['peito', 'frango'])."""
    raw = re.findall(r"[a-z0-9]+", _fold_ascii(query))
    if not raw:
        return []
    filtered = [tok for tok in raw if tok not in _SEARCH_STOPWORDS]
    return filtered or raw


def _folded_column(column: Any) -> Any:
    return func.translate(func.lower(column), _ACCENT_FROM, _ACCENT_TO)


def _reference_store_badge(city: str | None, region_bucket: str | None) -> str | None:
    """Identifica loja de referência quando não há filial em Hortolândia/Monte Mor."""
    clean_city = (city or "").strip()
    if clean_city and _fold_ascii(clean_city) in _LOCAL_CITIES:
        return None
    if clean_city and _fold_ascii(clean_city) != "nacional":
        return f"Referência · {clean_city}"
    if (region_bucket or "").strip().casefold() == "online":
        return "Referência · Online"
    if clean_city:
        return f"Referência · {clean_city}"
    return None


def _unit_label(micros: int | None, unit: str | None) -> tuple[str, float | None]:
    """Converte micro-reais por unidade base no preço por kg / L / unidade."""
    if micros is None or unit is None:
        return "—", None
    value = micros * 1000 / 1_000_000 if unit in ("g", "ml") else micros / 1_000_000
    if unit == "g":
        return "kg", value
    if unit == "ml":
        return "L", value
    return "un", value


def canonical_products(
    db: Session,
    *,
    product: str | None = None,
    department: str | None = None,
    only_covered: bool = False,
    min_retailers: int = 1,
    limit: int = 100,
    offset: int = 0,
    with_total: bool = True,
) -> tuple[int | None, list[dict[str, Any]]]:
    """Uma linha por produto canônico (SKU), lida da tabela agregada."""
    conditions: list[Any] = []
    tokens = search_tokens(product)
    if tokens:
        folded_name = _folded_column(CanonicalProduct.canonical_name)
        folded_key = _folded_column(CanonicalProduct.identity_key)
        for token in tokens:
            pattern = f"%{token}%"
            conditions.append(or_(folded_name.like(pattern), folded_key.like(pattern)))
    if department:
        conditions.append(CanonicalProduct.department == department)
    if only_covered:
        conditions.append(CanonicalProduct.coverage_group.in_(COMPARABLE_GROUPS))
    if min_retailers > 1:
        conditions.append(CanonicalProduct.retailers >= min_retailers)

    total: int | None = None
    if with_total:
        total = int(
            db.scalar(
                select(func.count())
                .select_from(CanonicalProduct)
                .where(*conditions)
            )
            or 0
        )

    rows = db.execute(
        select(CanonicalProduct)
        .where(*conditions)
        .order_by(
            CanonicalProduct.retailers.desc(),
            CanonicalProduct.offers.desc(),
            CanonicalProduct.canonical_name,
        )
        .offset(max(offset, 0))
        .limit(max(limit, 1))
    ).scalars().all()

    results = []
    for row in rows:
        unit_name, min_value = _unit_label(
            row.min_unit_price_micros, row.comparison_unit
        )
        _, max_value = _unit_label(row.max_unit_price_micros, row.comparison_unit)
        results.append(
            {
                "identity_key": row.identity_key,
                "canonical_name": row.canonical_name or row.identity_key,
                "department": row.department or "Outros",
                "offers": int(row.offers),
                "retailers": int(row.retailers),
                "coverage_group": row.coverage_group,
                "unit": unit_name,
                "min_unit_price": min_value,
                "max_unit_price": max_value,
                "is_gtin": (row.identity_key or "").startswith("gtin:"),
                "spread_percent": (
                    round((max_value - min_value) / min_value * 100, 2)
                    if min_value and max_value and min_value > 0
                    else None
                ),
            }
        )
    release_read_transaction(db)
    return total, results


def _serialize_offer(listing: StoreListing) -> dict[str, Any]:
    unit_name, unit_value = _unit_label(
        listing.unit_price_micros, listing.comparison_unit
    )
    ref_badge = _reference_store_badge(listing.store_city, listing.store_region_bucket)
    return {
        "listing_id": int(listing.id),
        "source_product_id": int(listing.source_product_id),
        "product_name": listing.product_name,
        "brand": listing.product_brand,
        "gtin": listing.product_gtin,
        "department": listing.department,
        "retailer": listing.retailer_name,
        "retailer_slug": listing.retailer_slug,
        "store": listing.store_name,
        "store_city": listing.store_city,
        "store_region_bucket": listing.store_region_bucket,
        "reference_store_badge": ref_badge,
        "price": (Decimal(listing.effective_price_cents) / 100)
        if listing.effective_price_cents is not None
        else None,
        "regular_price": (Decimal(listing.regular_price_cents) / 100)
        if listing.regular_price_cents is not None
        else None,
        "comparison_quantity": listing.comparison_quantity,
        "base_unit": listing.comparison_unit,
        "unit": unit_name,
        "unit_price": unit_value,
        "coverage_group": listing.coverage_group,
        "identity_key": listing.identity_key,
        "canonical_name": listing.canonical_name,
        "identity_locked": bool(listing.identity_locked),
        "concept_key": listing.concept_key,
        "concept_name": listing.concept_name,
        "concept_locked": bool(listing.concept_locked),
        "observed_at": listing.last_confirmed_at,
        "is_offer": bool(listing.is_offer),
    }


def _dedupe_and_rank(rows: list[StoreListing], limit: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    seen: set[tuple[str, str, str]] = set()
    unique: list[StoreListing] = []
    for listing in rows:
        key = (
            listing.retailer_slug or "",
            listing.store_name or "",
            listing.product_name or "",
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(listing)
    unique.sort(
        key=lambda listing: (
            listing.unit_price_micros is None,
            listing.unit_price_micros or 0,
            listing.effective_price_cents or 0,
        )
    )
    offers = [_serialize_offer(listing) for listing in unique[: max(limit, 1)]]

    # Melhor oferta por rede (evita que 10 filiais da mesma rede escondam concorrentes).
    seen_retailers: set[str] = set()
    best_by_retailer: list[dict[str, Any]] = []
    for offer in offers:
        slug = offer["retailer_slug"] or ""
        if slug in seen_retailers:
            continue
        seen_retailers.add(slug)
        best_by_retailer.append(offer)
    return offers, best_by_retailer


def canonical_offers(
    db: Session, identity_key: str, *, limit: int = 200
) -> dict[str, Any]:
    """Todas as ofertas de um produto canônico (SKU), da mais barata para a mais cara."""
    rows = db.execute(
        select(StoreListing)
        .where(
            StoreListing.active,
            StoreListing.identity_key == identity_key,
            StoreListing.effective_price_cents.is_not(None),
            or_(
                StoreListing.store_region_bucket.is_(None),
                StoreListing.store_region_bucket != "fora",
            ),
        )
        .order_by(
            StoreListing.last_confirmed_at.desc().nulls_last(),
            StoreListing.unit_price_micros.asc().nulls_last(),
            StoreListing.effective_price_cents,
        )
    ).scalars().all()

    offers, best_by_retailer = _dedupe_and_rank(list(rows), limit)
    head = rows[0] if rows else None
    canonical_name = (head.canonical_name if head else None) or next(
        (o["product_name"] for o in offers), identity_key
    )
    concept_key = next((o["concept_key"] for o in offers if o.get("concept_key")), None)
    concept_name = next((o["concept_name"] for o in offers if o.get("concept_name")), None)
    release_read_transaction(db)
    return {
        "identity_key": identity_key,
        "canonical_name": canonical_name,
        "department": (head.department if head else None),
        "coverage_group": (head.coverage_group if head else None),
        "comparison_quantity": (head.comparison_quantity if head else None),
        "comparison_unit": (head.comparison_unit if head else None),
        "identity_locked": any(o["identity_locked"] for o in offers),
        "concept_key": concept_key,
        "concept_name": concept_name,
        "offers": offers,
        "best_by_retailer": best_by_retailer,
        "retailers_count": len(best_by_retailer),
        "observed_at": (head.last_confirmed_at if head else None),
    }


def canonical_concepts(
    db: Session,
    *,
    query: str | None = None,
    department: str | None = None,
    unit: str | None = None,
    min_retailers: int = 1,
    limit: int = 100,
    offset: int = 0,
    with_total: bool = True,
) -> tuple[int | None, list[dict[str, Any]]]:
    """Lista de conceitos comparáveis por unidade base (R$/kg, R$/L, R$/un)."""
    conditions: list[Any] = []
    tokens = search_tokens(query)
    if tokens:
        folded_name = _folded_column(CanonicalConcept.concept_name)
        folded_key = _folded_column(CanonicalConcept.concept_key)
        for token in tokens:
            pattern = f"%{token}%"
            conditions.append(or_(folded_name.like(pattern), folded_key.like(pattern)))
    if department:
        conditions.append(CanonicalConcept.department == department)
    if unit in ("g", "ml", "un"):
        conditions.append(CanonicalConcept.comparison_unit == unit)
    if min_retailers > 1:
        conditions.append(CanonicalConcept.retailers >= min_retailers)

    total: int | None = None
    if with_total:
        total = int(
            db.scalar(
                select(func.count())
                .select_from(CanonicalConcept)
                .where(*conditions)
            )
            or 0
        )

    rows = db.execute(
        select(CanonicalConcept)
        .where(*conditions)
        .order_by(
            CanonicalConcept.retailers.desc(),
            CanonicalConcept.offers.desc(),
            CanonicalConcept.concept_name,
        )
        .offset(max(offset, 0))
        .limit(max(limit, 1))
    ).scalars().all()

    results = []
    for row in rows:
        unit_name, min_value = _unit_label(
            row.min_unit_price_micros, row.comparison_unit
        )
        _, max_value = _unit_label(row.max_unit_price_micros, row.comparison_unit)
        ref_badge = _reference_store_badge(
            row.cheapest_store_region,
            "online" if (row.cheapest_store_region or "").casefold() == "online" else None,
        )
        results.append(
            {
                "concept_key": row.concept_key,
                "concept_name": row.concept_name or row.concept_key,
                "department": row.department or "Outros",
                "concept_source": row.concept_source or "llm",
                "base_unit": row.comparison_unit,
                "unit": unit_name,
                "offers": int(row.offers),
                "retailers": int(row.retailers),
                "sku_count": int(row.sku_count),
                "min_unit_price": min_value,
                "max_unit_price": max_value,
                "cheapest_retailer": row.cheapest_retailer,
                "cheapest_store": row.cheapest_store,
                "cheapest_reference_badge": ref_badge,
                "cheapest_product_name": row.cheapest_product_name,
                "spread_percent": (
                    round((max_value - min_value) / min_value * 100, 2)
                    if min_value and max_value and min_value > 0
                    else None
                ),
            }
        )
    release_read_transaction(db)
    return total, results


def canonical_concept_offers(
    db: Session,
    concept_key: str,
    *,
    unit: str | None = None,
    limit: int = 250,
) -> dict[str, Any]:
    """Todas as ofertas de um conceito comparável (ex.: peito de frango em R$/kg)."""
    conditions: list[Any] = [
        StoreListing.active,
        StoreListing.concept_key == concept_key,
        StoreListing.effective_price_cents.is_not(None),
        StoreListing.unit_price_micros.is_not(None),
        or_(
            StoreListing.store_region_bucket.is_(None),
            StoreListing.store_region_bucket != "fora",
        ),
    ]
    if unit in ("g", "ml", "un"):
        conditions.append(StoreListing.comparison_unit == unit)

    rows = db.execute(
        select(StoreListing)
        .where(*conditions)
        .order_by(
            StoreListing.last_confirmed_at.desc().nulls_last(),
            StoreListing.unit_price_micros.asc().nulls_last(),
            StoreListing.effective_price_cents,
        )
    ).scalars().all()

    available_units = sorted(
        {row.comparison_unit for row in rows if row.comparison_unit}
    )
    chosen_unit = unit if unit in available_units else (available_units[0] if available_units else None)
    if chosen_unit:
        filtered = [row for row in rows if row.comparison_unit == chosen_unit]
    else:
        filtered = list(rows)

    offers, best_by_retailer = _dedupe_and_rank(filtered, limit)
    head = filtered[0] if filtered else None
    unit_name, _ = _unit_label(1_000_000, chosen_unit) if chosen_unit else ("—", None)
    release_read_transaction(db)
    return {
        "concept_key": concept_key,
        "concept_name": (head.concept_name if head else None) or concept_key,
        "department": (head.department if head else None) or "Outros",
        "concept_source": (head.concept_source if head else None) or "llm",
        "base_unit": chosen_unit,
        "unit": unit_name,
        "available_units": available_units,
        "concept_locked": any(o["concept_locked"] for o in offers),
        "offers": offers,
        "best_by_retailer": best_by_retailer,
        "retailers_count": len(best_by_retailer),
        "sku_count": len({o["identity_key"] or o["product_name"] for o in offers}),
    }


def canonical_concepts_stats(db: Session) -> dict[str, Any]:
    total, multi = db.execute(
        select(
            func.count(),
            func.count().filter(CanonicalConcept.retailers >= 2),
        ).select_from(CanonicalConcept)
    ).one()
    overrides_sku, overrides_concept = db.execute(
        select(
            func.count().filter(CanonicalOverride.override_kind == "sku"),
            func.count().filter(CanonicalOverride.override_kind == "concept"),
        )
        .select_from(CanonicalOverride)
        .where(CanonicalOverride.active)
    ).one()
    release_read_transaction(db)
    return {
        "concepts_total": int(total or 0),
        "concepts_multi_retailer": int(multi or 0),
        "overrides_sku": int(overrides_sku or 0),
        "overrides_concept": int(overrides_concept or 0),
    }


def canonical_stats(db: Session) -> dict[str, Any]:
    """Cobertura: identidade e preço unitário por grupo."""
    rows = db.execute(
        select(
            StoreListing.coverage_group,
            func.count().label("listings"),
            func.count(StoreListing.unit_price_micros).label("priced"),
        )
        .where(StoreListing.active, StoreListing.identity_key.is_not(None))
        .group_by(StoreListing.coverage_group)
    ).all()
    by_group = {(group or "?"): int(listings) for group, listings, _ in rows}
    priced_by_group = {(group or "?"): int(priced) for group, _, priced in rows}

    total, priced_total, gtin_unified, locked_sku = db.execute(
        select(
            func.count(),
            func.count(StoreListing.effective_price_cents),
            func.count().filter(StoreListing.identity_key.like("gtin:%")),
            func.count().filter(StoreListing.identity_locked),
        ).where(StoreListing.active)
    ).one()
    comparable = sum(by_group.get(group, 0) for group in COMPARABLE_GROUPS)
    projected = sum(by_group.values())
    priced = sum(priced_by_group.values())
    release_read_transaction(db)
    return {
        "listings_total": int(total or 0),
        "listings_priced": int(priced_total or 0),
        "listings_with_identity": projected,
        "listings_comparable": comparable,
        "listings_with_unit_price": priced,
        "listings_gtin_unified": int(gtin_unified or 0),
        "listings_identity_locked": int(locked_sku or 0),
        "coverage_percent": round(priced / priced_total * 100, 1) if priced_total else 0.0,
        "by_group": by_group,
        "priced_by_group": priced_by_group,
    }
