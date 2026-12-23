"""Locked manual overrides ("tabelona manual") for SKU and Concept resolution.

Never mutates ``source_products`` or ``normalized_product_versions``. Every
decision is saved in ``canonical_overrides`` with ``locked=True`` by default,
and ``app.canonical.project`` applies active locked overrides on top of the
deterministic normalizer so future collections and backfills preserve them.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.catalog.taxonomy import CANONICAL_DEPARTMENTS
from app.db.models_v2 import CanonicalOverride, SourceProduct

VALID_SCOPES = frozenset({"source_product", "identity_key"})
VALID_KINDS = frozenset({"sku", "concept"})
VALID_UNITS = frozenset({"g", "ml", "un"})


def slugify_key(value: str) -> str:
    """Stable ASCII slug for concept or custom SKU keys."""
    text_norm = unicodedata.normalize("NFKD", value or "")
    text_norm = "".join(c for c in text_norm if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", text_norm.casefold()).strip("-")[:200]


def validate_override_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a manual override request. Raises ValueError."""
    scope_type = str(payload.get("scope_type") or "").strip()
    if scope_type not in VALID_SCOPES:
        raise ValueError("scope_type deve ser 'source_product' ou 'identity_key'")

    override_kind = str(payload.get("override_kind") or "").strip()
    if override_kind not in VALID_KINDS:
        raise ValueError("override_kind deve ser 'sku' ou 'concept'")

    source_product_id: int | None = None
    source_identity_key: str | None = None
    if scope_type == "source_product":
        raw_spid = payload.get("source_product_id")
        try:
            source_product_id = int(raw_spid)
            if source_product_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("informe um source_product_id válido") from None
    else:
        source_identity_key = str(payload.get("source_identity_key") or "").strip()
        if not source_identity_key:
            raise ValueError("informe source_identity_key")

    target_name = str(payload.get("target_name") or "").strip()[:240]
    raw_target_key = str(payload.get("target_key") or "").strip()[:240]
    if override_kind == "concept":
        target_key = slugify_key(raw_target_key or target_name)
    else:
        target_key = raw_target_key or (
            f"sku:{slugify_key(target_name)}" if target_name else ""
        )
    if not target_key:
        raise ValueError("informe target_key ou target_name")
    if not target_name:
        target_name = target_key

    target_department_raw = str(payload.get("target_department") or "").strip()
    target_department: str | None = None
    if target_department_raw:
        if target_department_raw not in CANONICAL_DEPARTMENTS:
            raise ValueError(f"departamento inválido: {target_department_raw}")
        target_department = target_department_raw

    unit_raw = str(payload.get("comparison_unit") or "").strip().lower()
    comparison_unit: str | None = None
    if unit_raw:
        if unit_raw in ("kg",):
            unit_raw = "g"
        elif unit_raw in ("l", "lt"):
            unit_raw = "ml"
        if unit_raw not in VALID_UNITS:
            raise ValueError("comparison_unit deve ser g, ml ou un")
        comparison_unit = unit_raw

    qty_raw = payload.get("comparison_quantity")
    comparison_quantity: Decimal | None = None
    if qty_raw is not None and str(qty_raw).strip() != "":
        try:
            comparison_quantity = Decimal(str(qty_raw).strip().replace(",", "."))
            if comparison_quantity <= 0:
                raise ValueError
        except (InvalidOperation, ValueError):
            raise ValueError("comparison_quantity deve ser um número positivo") from None

    locked = bool(payload.get("locked", True))
    note = str(payload.get("note") or "").strip()[:500] or None
    updated_by = str(payload.get("updated_by") or "manual").strip()[:120] or "manual"

    return {
        "scope_type": scope_type,
        "source_product_id": source_product_id,
        "source_identity_key": source_identity_key,
        "override_kind": override_kind,
        "target_key": target_key,
        "target_name": target_name,
        "target_department": target_department,
        "comparison_unit": comparison_unit,
        "comparison_quantity": comparison_quantity,
        "locked": locked,
        "note": note,
        "updated_by": updated_by,
    }


def _affected_product_ids(
    db: Session,
    *,
    scope_type: str,
    source_product_id: int | None,
    source_identity_key: str | None,
    target_key: str | None = None,
) -> list[int]:
    if scope_type == "source_product" and source_product_id:
        return [int(source_product_id)]
    if scope_type == "identity_key" and source_identity_key:
        keys = [source_identity_key]
        if target_key and target_key != source_identity_key:
            keys.append(target_key)
        rows = db.execute(
            text(
                """
                SELECT DISTINCT sl.source_product_id
                  FROM store_listings sl
                  LEFT JOIN source_products sp ON sp.id = sl.source_product_id
                  LEFT JOIN normalized_product_versions n
                    ON n.source_product_version_id = sp.current_version_id
                 WHERE sl.active
                   AND (
                        sl.identity_key = ANY(:keys)
                        OR n.match_key = :k
                   )
                """
            ),
            {"k": source_identity_key, "keys": keys},
        ).scalars().all()
        return [int(v) for v in rows]
    return []


def upsert_override(
    db: Session, payload: dict[str, Any], *, reproject: bool = True
) -> dict[str, Any]:
    """Create or update an active manual override and immediately re-project affected items."""
    data = validate_override_payload(payload)
    if data["scope_type"] == "source_product":
        exists = db.get(SourceProduct, data["source_product_id"])
        if exists is None:
            raise ValueError(f"source_product_id {data['source_product_id']} não encontrado")
        existing = db.scalar(
            select(CanonicalOverride).where(
                CanonicalOverride.active,
                CanonicalOverride.scope_type == "source_product",
                CanonicalOverride.source_product_id == data["source_product_id"],
                CanonicalOverride.override_kind == data["override_kind"],
            )
        )
    else:
        existing = db.scalar(
            select(CanonicalOverride).where(
                CanonicalOverride.active,
                CanonicalOverride.scope_type == "identity_key",
                CanonicalOverride.source_identity_key == data["source_identity_key"],
                CanonicalOverride.override_kind == data["override_kind"],
            )
        )

    now = datetime.now(UTC)
    if existing is None:
        record = CanonicalOverride(
            **data,
            active=True,
            created_at=now,
            updated_at=now,
        )
        db.add(record)
        db.flush()
    else:
        for field_name, value in data.items():
            setattr(existing, field_name, value)
        existing.updated_at = now
        record = existing
        db.flush()

    db.commit()

    projected = 0
    if reproject:
        from app.canonical.project import project_products

        product_ids = _affected_product_ids(
            db,
            scope_type=record.scope_type,
            source_product_id=record.source_product_id,
            source_identity_key=record.source_identity_key,
            target_key=record.target_key,
        )
        if product_ids:
            projected = project_products(db, product_ids)

    return _serialize(record) | {"projected_listings": projected}


def upsert_overrides_batch(
    db: Session, payloads: list[dict[str, Any]], *, reproject: bool = True
) -> dict[str, Any]:
    """Create or update multiple manual overrides in one commit and one re-projection."""
    if not isinstance(payloads, list) or not payloads:
        raise ValueError("informe ao menos um vínculo")
    if len(payloads) > 100:
        raise ValueError("máximo de 100 vínculos por vez")

    saved: list[dict[str, Any]] = []
    affected: set[int] = set()
    for payload in payloads:
        result = upsert_override(db, payload, reproject=False)
        saved.append(result)
        pids = _affected_product_ids(
            db,
            scope_type=result["scope_type"],
            source_product_id=result["source_product_id"],
            source_identity_key=result["source_identity_key"],
            target_key=result["target_key"],
        )
        affected.update(pids)

    projected = 0
    if reproject and affected:
        from app.canonical.project import project_products

        projected = project_products(db, sorted(affected))

    return {
        "saved": len(saved),
        "ids": [item["id"] for item in saved],
        "overrides": saved,
        "projected_listings": projected,
    }


def link_isolated_pair(
    db: Session,
    *,
    orphan_source_product_id: int,
    target_source_product_id: int,
    target_name: str | None = None,
    target_department: str | None = None,
    note: str | None = None,
    reproject: bool = True,
) -> dict[str, Any]:
    """Link an orphan product exclusively to ONE specific product from another retailer.

    Used when a candidate group has 2+ products and only one of them actually matches
    the orphan: both products receive locked overrides pointing to a clean shared
    ``manual:...`` key, leaving all other members of the candidate group untouched.
    """
    try:
        sp_a = int(orphan_source_product_id)
        sp_b = int(target_source_product_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("source_product_id inválido") from exc
    if sp_a <= 0 or sp_b <= 0 or sp_a == sp_b:
        raise ValueError("selecione dois produtos distintos para vincular")

    meta_rows = db.execute(
        text(
            """
            SELECT DISTINCT ON (sl.source_product_id)
                   sl.source_product_id,
                   sl.product_name,
                   sl.canonical_name,
                   sl.retailer_name,
                   sl.department
              FROM store_listings sl
             WHERE sl.active
               AND sl.source_product_id = ANY(:ids)
             ORDER BY sl.source_product_id, sl.effective_price_cents ASC NULLS LAST
            """
        ),
        {"ids": [sp_a, sp_b]},
    ).mappings().all()
    by_id = {int(r["source_product_id"]): r for r in meta_rows}
    if sp_a not in by_id or sp_b not in by_id:
        raise ValueError("um dos produtos selecionados não está ativo no catálogo")

    chosen_name = (
        (target_name or "").strip()
        or (by_id[sp_b]["product_name"] or "").strip()
        or (by_id[sp_a]["product_name"] or "").strip()
    )
    slug = slugify_key(chosen_name)[:60] or "produto"
    lo, hi = (sp_a, sp_b) if sp_a < sp_b else (sp_b, sp_a)
    target_key = f"manual:{slug}-{lo}-{hi}"

    ret_a = by_id[sp_a]["retailer_name"] or f"sp#{sp_a}"
    ret_b = by_id[sp_b]["retailer_name"] or f"sp#{sp_b}"
    final_note = (note or "").strip() or f"vínculo isolado {ret_a} + {ret_b}"

    payloads = [
        {
            "scope_type": "source_product",
            "source_product_id": sp_a,
            "override_kind": "sku",
            "target_key": target_key,
            "target_name": chosen_name,
            "target_department": target_department,
            "note": final_note,
            "locked": True,
        },
        {
            "scope_type": "source_product",
            "source_product_id": sp_b,
            "override_kind": "sku",
            "target_key": target_key,
            "target_name": chosen_name,
            "target_department": target_department,
            "note": final_note,
            "locked": True,
        },
    ]
    result = upsert_overrides_batch(db, payloads, reproject=reproject)
    return result | {
        "target_key": target_key,
        "target_name": chosen_name,
        "retailers": [ret_a, ret_b],
    }


def revoke_override(
    db: Session, override_id: int, *, reproject: bool = True
) -> dict[str, Any] | None:
    """Soft-disable an override (preserves audit trail) and re-project affected items."""
    record = db.get(CanonicalOverride, override_id)
    if record is None:
        return None
    product_ids = _affected_product_ids(
        db,
        scope_type=record.scope_type,
        source_product_id=record.source_product_id,
        source_identity_key=record.source_identity_key,
        target_key=record.target_key,
    )
    record.active = False
    record.updated_at = datetime.now(UTC)
    db.commit()

    projected = 0
    if reproject and product_ids:
        from app.canonical.project import project_products

        projected = project_products(db, product_ids)

    return _serialize(record) | {"projected_listings": projected}


def search_source_products(
    db: Session,
    *,
    query: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    limit: int = 15,
) -> list[dict[str, Any]]:
    """Search individual retailer products by name/brand/EAN for the visual override picker."""
    from app.catalog.v2.canonical_read import _unit_label, search_tokens

    tokens = search_tokens(query)
    if not tokens and not retailer:
        return []

    accent_from = "áàâãäåéèêëíìîïóòôõöúùûüçñ"
    accent_to = "aaaaaaeeeeiiiiooooouuuucn"
    where_parts = [
        "sl.active",
        "sl.effective_price_cents IS NOT NULL",
        "(sl.store_region_bucket IS NULL OR sl.store_region_bucket <> 'fora')",
    ]
    params: dict[str, Any] = {"lim": min(max(limit, 1), 40)}
    if retailer:
        where_parts.append("sl.retailer_slug = :retailer")
        params["retailer"] = retailer
    if department:
        where_parts.append("sl.department = :department")
        params["department"] = department
    for idx, tok in enumerate(tokens):
        pkey = f"tok_{idx}"
        params[pkey] = f"%{tok}%"
        where_parts.append(
            f"(translate(lower(COALESCE(sl.product_name, '') || ' ' || "
            f"COALESCE(sl.canonical_name, '') || ' ' || "
            f"COALESCE(sl.product_brand, '') || ' ' || "
            f"COALESCE(sl.product_gtin, '')), '{accent_from}', '{accent_to}') LIKE :{pkey})"
        )

    where_clause = " AND ".join(where_parts)
    rows = db.execute(
        text(
            f"""
            WITH dedup AS (
                SELECT DISTINCT ON (sl.source_product_id)
                       sl.source_product_id,
                       sl.product_external_id,
                       sl.product_name,
                       sl.canonical_name,
                       sl.product_brand,
                       sl.product_gtin,
                       sl.department,
                       sl.retailer_slug,
                       sl.retailer_name,
                       sl.store_name,
                       sl.effective_price_cents,
                       sl.comparison_quantity,
                       sl.comparison_unit,
                       sl.unit_price_micros,
                       sl.identity_key,
                       sl.identity_locked,
                       COALESCE(cp.retailers, 1)::int AS retailers
                  FROM store_listings sl
                  LEFT JOIN canonical_products cp ON cp.identity_key = sl.identity_key
                 WHERE {where_clause}
                 ORDER BY sl.source_product_id, sl.effective_price_cents ASC
            )
            SELECT *
              FROM dedup
             ORDER BY retailers ASC, product_name ASC
             LIMIT :lim
            """
        ),
        params,
    ).mappings().all()

    results = []
    identity_keys = sorted({row["identity_key"] for row in rows if row["identity_key"]})
    members_map = _group_retailer_members(db, identity_keys, kind="sku")

    for row in rows:
        unit_name, unit_val = _unit_label(row["unit_price_micros"], row["comparison_unit"])
        ik = row["identity_key"] or ""
        members = members_map.get(ik, [])
        results.append(
            {
                "source_product_id": int(row["source_product_id"]),
                "external_id": row["product_external_id"] or "",
                "product_name": row["product_name"] or "",
                "canonical_name": row["canonical_name"] or row["product_name"] or "",
                "brand": row["product_brand"] or "",
                "gtin": row["product_gtin"] or "",
                "department": row["department"] or "Outros",
                "retailer_slug": row["retailer_slug"] or "",
                "retailer": row["retailer_name"] or row["retailer_slug"] or "",
                "store": row["store_name"] or "",
                "price": float(Decimal(row["effective_price_cents"]) / 100)
                if row["effective_price_cents"] is not None
                else None,
                "unit": unit_name,
                "unit_price": unit_val,
                "comparison_quantity": float(row["comparison_quantity"])
                if row["comparison_quantity"] is not None
                else None,
                "base_unit": row["comparison_unit"],
                "identity_key": ik,
                "is_gtin": ik.startswith("gtin:"),
                "identity_locked": bool(row["identity_locked"]),
                "retailers": max(int(row["retailers"]), len(members)),
                "group_retailers": members,
            }
        )
    return results


def _group_retailer_members(
    db: Session,
    keys: list[str],
    *,
    kind: str = "sku",
) -> dict[str, list[dict[str, Any]]]:
    """Return active distinct retailers (with best price/unit price) per SKU or concept key."""
    if not keys:
        return {}
    from app.catalog.v2.canonical_read import _unit_label

    col = "sl.concept_key" if kind == "concept" else "sl.identity_key"
    rows = db.execute(
        text(
            f"""
            SELECT {col} AS grp_key,
                   sl.retailer_slug,
                   sl.retailer_name,
                   min(sl.effective_price_cents) AS min_price_cents,
                   min(sl.unit_price_micros) AS min_unit_price_micros,
                   max(sl.comparison_unit) AS comparison_unit
              FROM store_listings sl
             WHERE sl.active
               AND sl.effective_price_cents IS NOT NULL
               AND (sl.store_region_bucket IS NULL OR sl.store_region_bucket <> 'fora')
               AND {col} = ANY(:keys)
             GROUP BY {col}, sl.retailer_slug, sl.retailer_name
             ORDER BY {col}, min(sl.unit_price_micros) ASC NULLS LAST, sl.retailer_name ASC
            """
        ),
        {"keys": keys},
    ).mappings().all()

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        gk = row["grp_key"]
        if not gk:
            continue
        unit_name, unit_val = _unit_label(row["min_unit_price_micros"], row["comparison_unit"])
        grouped.setdefault(gk, []).append(
            {
                "retailer_slug": row["retailer_slug"] or "",
                "retailer": row["retailer_name"] or row["retailer_slug"] or "",
                "min_price": float(Decimal(row["min_price_cents"]) / 100)
                if row["min_price_cents"] is not None
                else None,
                "min_unit_price": unit_val,
                "unit": unit_name,
            }
        )
    return grouped


def list_overrides(
    db: Session,
    *,
    override_kind: str | None = None,
    query: str | None = None,
    include_inactive: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    stmt = select(CanonicalOverride).order_by(
        CanonicalOverride.active.desc(), CanonicalOverride.updated_at.desc()
    )
    if not include_inactive:
        stmt = stmt.where(CanonicalOverride.active)
    if override_kind in VALID_KINDS:
        stmt = stmt.where(CanonicalOverride.override_kind == override_kind)
    rows = db.scalars(stmt.limit(max(limit, 1) * 2)).all()

    # Enrich source_product overrides with friendly retailer + product name.
    sp_ids = sorted({int(r.source_product_id) for r in rows if r.source_product_id is not None})
    sp_meta: dict[int, dict[str, str]] = {}
    if sp_ids:
        meta_rows = db.execute(
            text(
                """
                SELECT sp.id,
                       sp.external_id,
                       spv.raw_name,
                       r.name AS retailer_name
                  FROM source_products sp
                  LEFT JOIN source_product_versions spv ON spv.id = sp.current_version_id
                  LEFT JOIN catalog_sources cs ON cs.id = sp.source_id
                  LEFT JOIN retailers r ON r.id = cs.retailer_id
                 WHERE sp.id = ANY(:ids)
                """
            ),
            {"ids": sp_ids},
        ).mappings().all()
        for mr in meta_rows:
            sp_meta[int(mr["id"])] = {
                "source_retailer": mr["retailer_name"] or "",
                "source_product_name": mr["raw_name"] or "",
                "source_external_id": mr["external_id"] or "",
            }

    sku_keys = sorted({r.target_key for r in rows if r.override_kind == "sku" and r.target_key})
    concept_keys = sorted(
        {r.target_key for r in rows if r.override_kind == "concept" and r.target_key}
    )
    sku_members = _group_retailer_members(db, sku_keys, kind="sku")
    concept_members = _group_retailer_members(db, concept_keys, kind="concept")

    q = (query or "").strip().casefold()
    results = []
    for row in rows:
        item = _serialize(row)
        if row.source_product_id is not None and int(row.source_product_id) in sp_meta:
            item.update(sp_meta[int(row.source_product_id)])
        else:
            item.setdefault("source_retailer", "")
            item.setdefault("source_product_name", "")
            item.setdefault("source_external_id", "")
        members = (
            concept_members.get(row.target_key, [])
            if row.override_kind == "concept"
            else sku_members.get(row.target_key, [])
        )
        item["target_retailers"] = members
        if q:
            hay = " ".join(
                str(v or "")
                for v in (
                    item["target_key"],
                    item["target_name"],
                    item["source_identity_key"],
                    item["source_product_id"],
                    item["source_product_name"],
                    item["source_retailer"],
                    item["note"],
                    " ".join(m["retailer"] for m in members),
                )
            ).casefold()
            if q not in hay:
                continue
        results.append(item)
        if len(results) >= limit:
            break
    return results


def _serialize(row: CanonicalOverride) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "scope_type": row.scope_type,
        "source_product_id": int(row.source_product_id)
        if row.source_product_id is not None
        else None,
        "source_identity_key": row.source_identity_key,
        "override_kind": row.override_kind,
        "target_key": row.target_key,
        "target_name": row.target_name,
        "target_department": row.target_department,
        "comparison_unit": row.comparison_unit,
        "comparison_quantity": float(row.comparison_quantity)
        if row.comparison_quantity is not None
        else None,
        "locked": bool(row.locked),
        "active": bool(row.active),
        "note": row.note,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
