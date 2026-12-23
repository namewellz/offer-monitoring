"""Cross-retailer SKU coverage ("Cobertura") and orphan linking helper.

Answers:
- What % of each retailer's active SKUs already match at least 1 other chain?
- Which SKUs are still orphans (``retailers = 1``), filterable by retailer,
  department, orphan cause and product/brand search?
- What are the best multi-retailer candidates for each orphan (using
  ``rapidfuzz`` + brand/unit/size alignment), and how to search exact target
  products in any specific destination retailer to create a permanent
  ``source_product_id`` lock in ``canonical_overrides``?
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from typing import Any

from rapidfuzz import fuzz
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.canonical.normalize import NORMALIZER_VERSION, PIPELINE_VERSION
from app.catalog.v2.canonical_read import (
    _reference_store_badge,
    _unit_label,
    search_tokens,
)
from app.catalog.v2.read import release_read_transaction

ORPHAN_REASONS = (
    ("all", "Todos os órfãos (só 1 rede)"),
    ("no_gtin_a", "Sem EAN · A1/A2 (melhores candidatos)"),
    ("gtin_only", "Com GTIN válido só em 1 rede"),
    ("review", "Revisão · sem marca/tamanho (B1–B4, R, C)"),
)

_SCOREBOARD_SQL = text(
    """
    SELECT sl.retailer_slug,
           max(sl.retailer_name) AS retailer_name,
           count(DISTINCT sl.identity_key)::int AS total_skus,
           count(DISTINCT sl.identity_key) FILTER (WHERE cp.retailers >= 2)::int AS matched_2plus,
           count(DISTINCT sl.identity_key) FILTER (WHERE cp.retailers = 1)::int AS orphan_1,
           count(DISTINCT sl.identity_key) FILTER (
               WHERE cp.retailers = 1
                 AND cp.identity_key NOT LIKE 'gtin:%'
                 AND cp.coverage_group IN ('A1', 'A2')
           )::int AS orphan_no_gtin_a,
           count(DISTINCT sl.identity_key) FILTER (
               WHERE cp.retailers = 1
                 AND cp.identity_key LIKE 'gtin:%'
           )::int AS orphan_gtin,
           count(DISTINCT sl.identity_key) FILTER (
               WHERE cp.retailers = 1
                 AND COALESCE(cp.coverage_group, '') NOT IN ('A1', 'A2')
           )::int AS orphan_review
      FROM store_listings sl
      JOIN canonical_products cp ON cp.identity_key = sl.identity_key
     WHERE sl.active
       AND sl.effective_price_cents IS NOT NULL
       AND (sl.store_region_bucket IS NULL OR sl.store_region_bucket <> 'fora')
     GROUP BY sl.retailer_slug
     ORDER BY (
         count(DISTINCT sl.identity_key) FILTER (WHERE cp.retailers >= 2)::float
         / GREATEST(count(DISTINCT sl.identity_key), 1)
     ) ASC, sl.retailer_slug ASC
    """
)

_GLOBAL_SUMMARY_SQL = text(
    """
    SELECT count(*)::int AS total_skus,
           count(*) FILTER (WHERE retailers >= 2)::int AS matched_2plus,
           count(*) FILTER (WHERE retailers = 1)::int AS orphan_1,
           count(*) FILTER (
               WHERE retailers = 1
                 AND identity_key NOT LIKE 'gtin:%'
                 AND coverage_group IN ('A1', 'A2')
           )::int AS orphan_no_gtin_a,
           count(*) FILTER (
               WHERE retailers = 1 AND identity_key LIKE 'gtin:%'
           )::int AS orphan_gtin,
           count(*) FILTER (
               WHERE retailers = 1
                 AND identity_key NOT LIKE 'gtin:%'
                 AND COALESCE(coverage_group, '') NOT IN ('A1', 'A2')
           )::int AS orphan_review,
           (SELECT count(*)::int FROM canonical_overrides WHERE active AND override_kind = 'sku') AS locked_sku_overrides
      FROM canonical_products
    """
)

_ACCENT_FROM = "áàâãäåéèêëíìîïóòôõöúùûüçñ"
_ACCENT_TO = "aaaaaaeeeeiiiiooooouuuucn"


def _fold(value: str | None) -> str:
    norm = unicodedata.normalize("NFKD", value or "")
    cleaned = "".join(c for c in norm if not unicodedata.combining(c)).casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", cleaned)).strip()


def coverage_scoreboard(db: Session) -> dict[str, Any]:
    """Per-retailer and global cross-retailer SKU coverage metrics."""
    summary_row = db.execute(_GLOBAL_SUMMARY_SQL).mappings().one()
    retailer_rows = db.execute(_SCOREBOARD_SQL).mappings().all()
    retailers = []
    for row in retailer_rows:
        total = int(row["total_skus"] or 0)
        matched = int(row["matched_2plus"] or 0)
        pct = round(100.0 * matched / total, 1) if total else 0.0
        retailers.append(
            {
                "slug": row["retailer_slug"],
                "name": row["retailer_name"] or row["retailer_slug"],
                "total_skus": total,
                "matched_2plus": matched,
                "orphan_1": int(row["orphan_1"] or 0),
                "orphan_no_gtin_a": int(row["orphan_no_gtin_a"] or 0),
                "orphan_gtin": int(row["orphan_gtin"] or 0),
                "orphan_review": int(row["orphan_review"] or 0),
                "cross_pct": pct,
            }
        )
    g_total = int(summary_row["total_skus"] or 0)
    g_matched = int(summary_row["matched_2plus"] or 0)
    release_read_transaction(db)
    return {
        "total_skus": g_total,
        "matched_2plus": g_matched,
        "orphan_1": int(summary_row["orphan_1"] or 0),
        "orphan_no_gtin_a": int(summary_row["orphan_no_gtin_a"] or 0),
        "orphan_gtin": int(summary_row["orphan_gtin"] or 0),
        "orphan_review": int(summary_row["orphan_review"] or 0),
        "locked_sku_overrides": int(summary_row["locked_sku_overrides"] or 0),
        "cross_pct": round(100.0 * g_matched / g_total, 1) if g_total else 0.0,
        "retailers": retailers,
    }


def _reason_sql(reason: str) -> str:
    if reason == "no_gtin_a":
        return (
            "AND cp.identity_key NOT LIKE 'gtin:%' "
            "AND cp.coverage_group IN ('A1', 'A2')"
        )
    if reason == "gtin_only":
        return "AND cp.identity_key LIKE 'gtin:%'"
    if reason == "review":
        return "AND COALESCE(cp.coverage_group, '') NOT IN ('A1', 'A2')"
    return ""


def score_candidate(
    orphan: dict[str, Any],
    candidate: dict[str, Any],
) -> int:
    """Compute a 0-100 similarity score between an orphan SKU and a candidate target SKU."""
    o_text = _fold(orphan.get("canonical_name") or orphan.get("product_name"))
    c_text = _fold(candidate.get("canonical_name"))
    if not o_text or not c_text:
        return 0
    base = float(fuzz.token_set_ratio(o_text, c_text))
    sort_ratio = float(fuzz.token_sort_ratio(o_text, c_text))
    score = 0.65 * base + 0.35 * sort_ratio

    o_brand = _fold(orphan.get("brand_key") or orphan.get("brand"))
    c_brand = _fold(candidate.get("brand_key"))
    if o_brand and c_brand:
        if o_brand == c_brand:
            score += 14.0
        elif o_brand not in c_text and c_brand not in o_text:
            score -= 18.0

    o_unit = orphan.get("base_unit")
    c_unit = candidate.get("base_unit")
    if o_unit and c_unit and o_unit != c_unit:
        score -= 22.0

    o_qty = orphan.get("comparison_quantity")
    c_qty = candidate.get("comparison_quantity")
    if o_qty and c_qty:
        try:
            oq, cq = float(o_qty), float(c_qty)
            if oq > 0 and cq > 0:
                ratio = min(oq, cq) / max(oq, cq)
                if ratio >= 0.98:
                    score += 10.0
                elif ratio < 0.7:
                    score -= 18.0
        except (TypeError, ValueError):
            pass

    if orphan.get("department") and candidate.get("department"):
        if orphan["department"] == candidate["department"]:
            score += 4.0

    return max(0, min(100, int(round(score))))


def _group_member_products(
    db: Session,
    identity_keys: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Fetch individual active products inside each candidate canonical group.

    Returns detailed per-product metadata (source_product_id, exact store name,
    brand, GTIN, department, size/unit, price, unit price) so reviewers can
    decide whether the whole group matches or only one specific product does.
    """
    if not identity_keys:
        return {}
    rows = db.execute(
        text(
            """
            SELECT DISTINCT ON (sl.identity_key, sl.source_product_id)
                   sl.identity_key,
                   sl.source_product_id,
                   sl.product_external_id,
                   sl.retailer_slug,
                   sl.retailer_name,
                   sl.store_name,
                   sl.product_name,
                   sl.product_brand,
                   sl.product_gtin,
                   sl.department,
                   sl.effective_price_cents,
                   sl.comparison_quantity,
                   sl.comparison_unit,
                   sl.unit_price_micros
              FROM store_listings sl
             WHERE sl.active
               AND sl.effective_price_cents IS NOT NULL
               AND (sl.store_region_bucket IS NULL OR sl.store_region_bucket <> 'fora')
               AND sl.identity_key = ANY(:keys)
             ORDER BY sl.identity_key, sl.source_product_id, sl.effective_price_cents ASC
            """
        ),
        {"keys": identity_keys},
    ).mappings().all()

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        ik = row["identity_key"]
        if not ik:
            continue
        unit_name, unit_val = _unit_label(row["unit_price_micros"], row["comparison_unit"])
        grouped.setdefault(ik, []).append(
            {
                "source_product_id": int(row["source_product_id"]),
                "external_id": row["product_external_id"] or "",
                "retailer_slug": row["retailer_slug"] or "",
                "retailer": row["retailer_name"] or row["retailer_slug"] or "",
                "store": row["store_name"] or "",
                "product_name": row["product_name"] or "",
                "brand": row["product_brand"] or "",
                "gtin": row["product_gtin"] or "",
                "department": row["department"] or "Outros",
                "price": float(Decimal(row["effective_price_cents"]) / 100)
                if row["effective_price_cents"] is not None
                else None,
                "comparison_quantity": float(row["comparison_quantity"])
                if row["comparison_quantity"] is not None
                else None,
                "base_unit": row["comparison_unit"],
                "unit": unit_name,
                "unit_price": unit_val,
            }
        )
    for items in grouped.values():
        items.sort(
            key=lambda m: (
                m["unit_price"] if m["unit_price"] is not None else 1e12,
                m["price"] if m["price"] is not None else 1e12,
                m["retailer"],
            )
        )
    return grouped


def _attach_suggestions(
    db: Session,
    orphans: list[dict[str, Any]],
    *,
    top_k: int = 3,
    min_score: int = 58,
) -> None:
    """Attach top multi-retailer (or other-retailer) candidate SKUs to each orphan in 1 SQL pass."""
    if not orphans:
        return

    brand_keys = sorted({o["brand_key"] for o in orphans if o.get("brand_key") and o["brand_key"] != "semmarca"})
    departments = sorted({o["department"] for o in orphans if o.get("department")})
    if not brand_keys and not departments:
        return

    # Fetch pool of multi-retailer canonical SKUs sharing brand_key or department+unit.
    pool_rows = db.execute(
        text(
            """
            WITH meta AS (
                SELECT sl.identity_key,
                       mode() WITHIN GROUP (ORDER BY n.brand_key) AS brand_key,
                       mode() WITHIN GROUP (ORDER BY sl.comparison_quantity) AS comparison_quantity,
                       array_agg(DISTINCT sl.retailer_slug) AS retailer_slugs
                  FROM store_listings sl
                  JOIN canonical_products cp ON cp.identity_key = sl.identity_key
                  LEFT JOIN source_products sp ON sp.id = sl.source_product_id
                  LEFT JOIN normalized_product_versions n
                    ON n.source_product_version_id = sp.current_version_id
                   AND n.normalizer_version = :v
                   AND n.pipeline_version = :p
                 WHERE sl.active
                   AND sl.effective_price_cents IS NOT NULL
                   AND cp.retailers >= 2
                   AND (
                        (n.brand_key = ANY(:brands))
                        OR (cp.department = ANY(:depts) AND cp.retailers >= 3)
                   )
                 GROUP BY sl.identity_key
            )
            SELECT cp.identity_key,
                   cp.canonical_name,
                   cp.department,
                   cp.coverage_group,
                   cp.comparison_unit,
                   cp.retailers,
                   cp.offers,
                   cp.min_unit_price_micros,
                   m.brand_key,
                   m.comparison_quantity,
                   m.retailer_slugs
              FROM canonical_products cp
              JOIN meta m ON m.identity_key = cp.identity_key
            """
        ),
        {
            "v": NORMALIZER_VERSION,
            "p": PIPELINE_VERSION,
            "brands": brand_keys or ["__none__"],
            "depts": departments or ["__none__"],
        },
    ).mappings().all()

    by_brand: dict[str, list[dict[str, Any]]] = {}
    by_dept: dict[str, list[dict[str, Any]]] = {}
    for row in pool_rows:
        unit_name, min_val = _unit_label(row["min_unit_price_micros"], row["comparison_unit"])
        cand = {
            "identity_key": row["identity_key"],
            "canonical_name": row["canonical_name"],
            "department": row["department"] or "Outros",
            "coverage_group": row["coverage_group"],
            "base_unit": row["comparison_unit"],
            "unit": unit_name,
            "min_unit_price": min_val,
            "retailers": int(row["retailers"]),
            "offers": int(row["offers"]),
            "is_gtin": (row["identity_key"] or "").startswith("gtin:"),
            "brand_key": row["brand_key"] or "",
            "comparison_quantity": float(row["comparison_quantity"])
            if row["comparison_quantity"] is not None
            else None,
            "retailer_slugs": set(row["retailer_slugs"] or []),
        }
        if cand["brand_key"]:
            by_brand.setdefault(cand["brand_key"], []).append(cand)
        by_dept.setdefault(cand["department"], []).append(cand)

    for orphan in orphans:
        bk = orphan.get("brand_key") or ""
        dept = orphan.get("department") or ""
        o_slug = orphan.get("retailer_slug") or ""
        o_ik = orphan.get("identity_key") or ""

        # Narrow candidate bucket: same brand first, fallback to department pool.
        candidates = list(by_brand.get(bk, [])) if bk and bk != "semmarca" else []
        if len(candidates) < 25:
            seen_ik = {c["identity_key"] for c in candidates}
            for c in by_dept.get(dept, []):
                if c["identity_key"] not in seen_ik:
                    candidates.append(c)
                    seen_ik.add(c["identity_key"])

        scored: list[tuple[int, int, dict[str, Any]]] = []
        for cand in candidates:
            if cand["identity_key"] == o_ik:
                continue
            # Prefer candidates that do not already contain this exact retailer (or still allow if user wants to merge duplicates).
            sc = score_candidate(orphan, cand)
            if sc < min_score:
                continue
            if o_slug and o_slug not in cand["retailer_slugs"]:
                sc = min(100, sc + 3)
            scored.append((sc, cand["retailers"], cand))

        scored.sort(key=lambda t: (-t[0], -t[1], t[2]["canonical_name"]))
        orphan["suggestions"] = [
            {
                "score": sc,
                "identity_key": c["identity_key"],
                "canonical_name": c["canonical_name"],
                "department": c["department"],
                "retailers": c["retailers"],
                "offers": c["offers"],
                "unit": c["unit"],
                "min_unit_price": c["min_unit_price"],
                "is_gtin": c["is_gtin"],
                "already_in_retailer": bool(o_slug and o_slug in c["retailer_slugs"]),
                "members": [],
            }
            for sc, _ret, c in scored[:top_k]
        ]

    sugg_keys = sorted(
        {
            s["identity_key"]
            for o in orphans
            for s in (o.get("suggestions") or [])
            if s.get("identity_key")
        }
    )
    if sugg_keys:
        members_by_key = _group_member_products(db, sugg_keys)
        for orphan in orphans:
            for s in orphan.get("suggestions") or []:
                s["members"] = members_by_key.get(s["identity_key"], [])


def orphan_products(
    db: Session,
    *,
    retailer: str | None = None,
    department: str | None = None,
    reason: str = "all",
    query: str | None = None,
    page: int = 1,
    page_size: int = 25,
    with_suggestions: bool = True,
) -> dict[str, Any]:
    """Paginated list of single-retailer orphan products with automatic link suggestions."""
    where_parts = [
        "sl.active",
        "sl.effective_price_cents IS NOT NULL",
        "(sl.store_region_bucket IS NULL OR sl.store_region_bucket <> 'fora')",
        "cp.retailers = 1",
    ]
    params: dict[str, Any] = {
        "v": NORMALIZER_VERSION,
        "p": PIPELINE_VERSION,
        "lim": max(page_size, 1),
        "off": (max(page, 1) - 1) * max(page_size, 1),
    }
    if retailer:
        where_parts.append("sl.retailer_slug = :retailer")
        params["retailer"] = retailer
    if department:
        where_parts.append("sl.department = :department")
        params["department"] = department
    r_sql = _reason_sql(reason)
    if r_sql:
        where_parts.append(r_sql.removeprefix("AND "))

    tokens = search_tokens(query)
    for idx, tok in enumerate(tokens):
        pkey = f"tok_{idx}"
        params[pkey] = f"%{tok}%"
        where_parts.append(
            f"(translate(lower(COALESCE(sl.product_name, '') || ' ' || "
            f"COALESCE(sl.canonical_name, '') || ' ' || "
            f"COALESCE(sl.product_brand, '') || ' ' || "
            f"COALESCE(sl.product_gtin, '')), '{_ACCENT_FROM}', '{_ACCENT_TO}') LIKE :{pkey})"
        )

    where_clause = " AND ".join(where_parts)

    total = int(
        db.scalar(
            text(
                f"""
                SELECT count(DISTINCT sl.source_product_id)::int
                  FROM store_listings sl
                  JOIN canonical_products cp ON cp.identity_key = sl.identity_key
                 WHERE {where_clause}
                """
            ),
            params,
        )
        or 0
    )

    rows = db.execute(
        text(
            f"""
            WITH dedup AS (
                SELECT DISTINCT ON (sl.source_product_id)
                       sl.source_product_id,
                       sl.product_external_id,
                       sl.id AS listing_id,
                       sl.identity_key,
                       sl.canonical_name,
                       sl.product_name,
                       sl.product_brand,
                       sl.product_gtin,
                       sl.department,
                       sl.coverage_group,
                       sl.retailer_slug,
                       sl.retailer_name,
                       sl.store_name,
                       sl.store_city,
                       sl.store_region_bucket,
                       sl.effective_price_cents,
                       sl.comparison_quantity,
                       sl.comparison_unit,
                       sl.unit_price_micros,
                       sl.identity_locked,
                       n.brand_key,
                       n.brand_origin
                  FROM store_listings sl
                  JOIN canonical_products cp ON cp.identity_key = sl.identity_key
                  LEFT JOIN source_products sp ON sp.id = sl.source_product_id
                  LEFT JOIN normalized_product_versions n
                    ON n.source_product_version_id = sp.current_version_id
                   AND n.normalizer_version = :v
                   AND n.pipeline_version = :p
                 WHERE {where_clause}
                 ORDER BY sl.source_product_id, sl.effective_price_cents ASC
            )
            SELECT *
              FROM dedup
             ORDER BY
                 (CASE
                     WHEN identity_key NOT LIKE 'gtin:%' AND coverage_group IN ('A1', 'A2') THEN 0
                     WHEN identity_key LIKE 'gtin:%' THEN 1
                     ELSE 2
                 END),
                 canonical_name ASC
             LIMIT :lim OFFSET :off
            """
        ),
        params,
    ).mappings().all()

    items: list[dict[str, Any]] = []
    for row in rows:
        unit_name, unit_val = _unit_label(row["unit_price_micros"], row["comparison_unit"])
        items.append(
            {
                "source_product_id": int(row["source_product_id"]),
                "external_id": row["product_external_id"] or "",
                "listing_id": int(row["listing_id"]),
                "identity_key": row["identity_key"],
                "canonical_name": row["canonical_name"] or row["product_name"] or row["identity_key"],
                "product_name": row["product_name"] or "",
                "brand": row["product_brand"] or "",
                "brand_key": row["brand_key"] or "",
                "gtin": row["product_gtin"] or "",
                "department": row["department"] or "Outros",
                "coverage_group": row["coverage_group"] or "—",
                "is_gtin": (row["identity_key"] or "").startswith("gtin:"),
                "retailer_slug": row["retailer_slug"] or "",
                "retailer": row["retailer_name"] or row["retailer_slug"] or "",
                "store": row["store_name"] or "",
                "reference_store_badge": _reference_store_badge(
                    row["store_city"], row["store_region_bucket"]
                ),
                "price": float(Decimal(row["effective_price_cents"]) / 100)
                if row["effective_price_cents"] is not None
                else None,
                "comparison_quantity": float(row["comparison_quantity"])
                if row["comparison_quantity"] is not None
                else None,
                "base_unit": row["comparison_unit"],
                "unit": unit_name,
                "unit_price": unit_val,
                "identity_locked": bool(row["identity_locked"]),
                "suggestions": [],
            }
        )

    if with_suggestions and items:
        _attach_suggestions(db, items)

    release_read_transaction(db)
    return {
        "total": total,
        "page": max(page, 1),
        "page_size": max(page_size, 1),
        "items": items,
    }


def search_link_targets(
    db: Session,
    *,
    query: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    exclude_identity_key: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Search exact destination SKUs (optionally filtered by destination retailer) for manual linking."""
    tokens = search_tokens(query)
    if not tokens and not retailer:
        return []

    where_parts = [
        "sl.active",
        "sl.effective_price_cents IS NOT NULL",
        "(sl.store_region_bucket IS NULL OR sl.store_region_bucket <> 'fora')",
    ]
    params: dict[str, Any] = {"lim": min(max(limit, 1), 50)}
    if retailer:
        where_parts.append("sl.retailer_slug = :retailer")
        params["retailer"] = retailer
    if department:
        where_parts.append("sl.department = :department")
        params["department"] = department
    if exclude_identity_key:
        where_parts.append("cp.identity_key <> :excl")
        params["excl"] = exclude_identity_key

    for idx, tok in enumerate(tokens):
        pkey = f"tok_{idx}"
        params[pkey] = f"%{tok}%"
        where_parts.append(
            f"(translate(lower(COALESCE(cp.canonical_name, '') || ' ' || "
            f"COALESCE(sl.product_name, '') || ' ' || "
            f"COALESCE(sl.product_brand, '') || ' ' || "
            f"COALESCE(cp.identity_key, '')), '{_ACCENT_FROM}', '{_ACCENT_TO}') LIKE :{pkey})"
        )

    where_clause = " AND ".join(where_parts)
    rows = db.execute(
        text(
            f"""
            SELECT cp.identity_key,
                   cp.canonical_name,
                   cp.department,
                   cp.coverage_group,
                   cp.comparison_unit,
                   cp.retailers,
                   cp.offers,
                   cp.min_unit_price_micros,
                   min(sl.product_name) AS sample_name,
                   min(sl.retailer_name) AS sample_retailer,
                   min(sl.effective_price_cents) AS min_price_cents
              FROM store_listings sl
              JOIN canonical_products cp ON cp.identity_key = sl.identity_key
             WHERE {where_clause}
             GROUP BY cp.identity_key, cp.canonical_name, cp.department,
                      cp.coverage_group, cp.comparison_unit, cp.retailers,
                      cp.offers, cp.min_unit_price_micros
             ORDER BY cp.retailers DESC, cp.offers DESC, cp.canonical_name ASC
             LIMIT :lim
            """
        ),
        params,
    ).mappings().all()

    from app.canonical.overrides import _group_retailer_members

    target_keys = sorted({row["identity_key"] for row in rows if row["identity_key"]})
    members_map = _group_retailer_members(db, target_keys, kind="sku")
    products_map = _group_member_products(db, target_keys)

    results = []
    for row in rows:
        unit_name, min_val = _unit_label(row["min_unit_price_micros"], row["comparison_unit"])
        members = members_map.get(row["identity_key"], [])
        products = products_map.get(row["identity_key"], [])
        results.append(
            {
                "identity_key": row["identity_key"],
                "canonical_name": row["canonical_name"],
                "sample_name": row["sample_name"] or row["canonical_name"],
                "sample_retailer": row["sample_retailer"] or "",
                "department": row["department"] or "Outros",
                "coverage_group": row["coverage_group"] or "—",
                "retailers": max(int(row["retailers"]), len(members)),
                "retailer_members": members,
                "members": products,
                "offers": int(row["offers"]),
                "is_gtin": (row["identity_key"] or "").startswith("gtin:"),
                "unit": unit_name,
                "min_unit_price": min_val,
                "min_price": float(Decimal(row["min_price_cents"]) / 100)
                if row["min_price_cents"] is not None
                else None,
            }
        )
    release_read_transaction(db)
    return results
