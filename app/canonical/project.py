"""Projeta identidade canônica (SKU), conceito comparável e locks manuais no read model.

Fluxo em etapas (tudo na escrita, nunca na leitura):
1. Projeção determinística em passe único sobre ``store_listings`` (``canon-3.1``):
   - Unifica ``identity_key`` por GTIN válido (``gtin:<ean>``) fora do grupo ``R``;
   - Faz ponte (``gtin_bridge``) de redes sem EAN (ex.: GoodBom, São Vicente, Arena)
     quando ``match_key`` mapeia sem ambiguidade para exatamente 1 GTIN válido;
   - Aproveita ``canonical_refinements`` quando houver âncora A1 sem GTIN;
   - Popula ``concept_key`` / ``concept_name`` a partir de classificações LLM aceitas
     (``llm_classifications`` + ``llm_category_labels``) ou fallback sem marca.
2. Aplicação de overrides manuais bloqueados (``canonical_overrides``):
   - ``scope_type = 'identity_key'`` e depois ``scope_type = 'source_product'``
     (produto específico sempre vence);
   - Suporta ``override_kind = 'sku'`` e ``override_kind = 'concept'``;
   - Preserva o lock em todo ``canonical-backfill``, ``normalize_retailer`` e ``project_*``.
3. Rebuild dos agregados ``canonical_products`` (SKU) e ``canonical_concepts``
   (Conceito por unidade base), calculados em tabela temporária antes do swap
   para reduzir a janela de lock em leituras concorrentes.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.canonical.normalize import NORMALIZER_VERSION, PIPELINE_VERSION

# Slug ASCII em SQL compatível com ``app.canonical.overrides.slugify_key``.
_SQL_SLUG = (
    "trim(both '-' from regexp_replace("
    "lower(translate({expr}, "
    "'ÁÀÂÃÄÅáàâãäåÉÈÊËéèêëÍÌÎÏíìîïÓÒÔÕÖóòôõöÚÙÛÜúùûüÇçÑñ', "
    "'aaaaaaAAAAAAeeeeEEEEiiiiIIIIoooooOOOOOuuuuUUUUccnn')), "
    "'[^a-z0-9]+', '-', 'g'))"
)

# 1. Projeção determinística combinada (SKU + GTIN bridge + refinamentos + Conceito).
_PROJECT_COMBINED_BODY = f"""
WITH gtin_bridge AS MATERIALIZED (
    SELECT n.match_key,
           min(n.validated_gtin) AS bridged_gtin
      FROM source_products sp
      JOIN normalized_product_versions n
        ON n.source_product_version_id = sp.current_version_id
       AND n.normalizer_version = :version
       AND n.pipeline_version = :pipeline
     WHERE sp.active
       AND n.validated_gtin IS NOT NULL
       AND n.coverage_group IN ('A1', 'A2')
       AND n.match_key IS NOT NULL
       AND n.match_key NOT LIKE '|%'
     GROUP BY n.match_key
    HAVING count(DISTINCT n.validated_gtin) = 1
),
latest_refinement AS MATERIALIZED (
    SELECT DISTINCT ON (cr.normalized_product_version_id)
           cr.normalized_product_version_id,
           cr.anchor_match_key
      FROM canonical_refinements cr
     ORDER BY cr.normalized_product_version_id, cr.id DESC
),
llm_latest AS MATERIALIZED (
    SELECT DISTINCT ON (lc.source_product_id)
           lc.source_product_id,
           COALESCE(NULLIF(trim(lbl.canonical), ''), NULLIF(trim(lc.line_key), '')) AS label
      FROM llm_classifications lc
      LEFT JOIN llm_category_labels lbl
        ON lbl.department = lc.department
       AND lbl.label = lc.line_key
     WHERE lc.decision = 'accept'
     {{llm_product_filter}}
     ORDER BY lc.source_product_id, lc.updated_at DESC, lc.id DESC
),
resolved AS (
    SELECT sp.id AS source_product_id,
           CASE
               WHEN n.validated_gtin IS NOT NULL AND COALESCE(n.coverage_group, '') <> 'R'
                   THEN 'gtin:' || n.validated_gtin
               WHEN gb.bridged_gtin IS NOT NULL
                   THEN 'gtin:' || gb.bridged_gtin
               WHEN lr.anchor_match_key IS NOT NULL
                   THEN COALESCE('gtin:' || agb.bridged_gtin, lr.anchor_match_key)
               ELSE n.match_key
           END AS identity_key,
           n.normalized_name AS canonical_name,
           n.coverage_group,
           q.quantity AS comparison_quantity,
           q.unit AS comparison_unit,
           NULLIF(
               CASE
                   WHEN ll.label IS NOT NULL THEN {_SQL_SLUG.format(expr="ll.label")}
                   WHEN n.brand_origin = 'no_brand_ok'
                    AND n.department IN ('Hortifruti', 'Açougue', 'Peixaria', 'Padaria')
                    AND NULLIF(trim(n.core_key), '') IS NOT NULL
                       THEN {_SQL_SLUG.format(expr="n.core_key")}
                   ELSE NULL
               END,
               ''
           ) AS concept_key,
           CASE
               WHEN ll.label IS NOT NULL THEN ll.label
               WHEN n.brand_origin = 'no_brand_ok'
                AND n.department IN ('Hortifruti', 'Açougue', 'Peixaria', 'Padaria')
                AND NULLIF(trim(n.canonical_name_no_brand), '') IS NOT NULL
                   THEN n.canonical_name_no_brand
               ELSE NULL
           END AS concept_name,
           CASE
               WHEN ll.label IS NOT NULL THEN 'llm'
               WHEN n.brand_origin = 'no_brand_ok'
                AND n.department IN ('Hortifruti', 'Açougue', 'Peixaria', 'Padaria')
                AND NULLIF(trim(n.core_key), '') IS NOT NULL
                   THEN 'rule'
               ELSE NULL
           END AS concept_source
      FROM source_products sp
      JOIN normalized_product_versions n
        ON n.source_product_version_id = sp.current_version_id
       AND n.normalizer_version = :version
       AND n.pipeline_version = :pipeline
      LEFT JOIN gtin_bridge gb
        ON n.validated_gtin IS NULL
       AND gb.match_key = n.match_key
      LEFT JOIN latest_refinement lr
        ON n.validated_gtin IS NULL
       AND gb.bridged_gtin IS NULL
       AND lr.normalized_product_version_id = n.id
      LEFT JOIN gtin_bridge agb
        ON lr.anchor_match_key IS NOT NULL
       AND agb.match_key = lr.anchor_match_key
      LEFT JOIN llm_latest ll
        ON ll.source_product_id = sp.id
     CROSS JOIN LATERAL (
         SELECT
             CASE n.size_unit
                 WHEN 'g' THEN n.size_value
                 WHEN 'kg' THEN n.size_value * 1000
                 WHEN 'mg' THEN n.size_value / 1000
                 WHEN 'ml' THEN n.size_value
                 WHEN 'l' THEN n.size_value * 1000
                 WHEN 'lt' THEN n.size_value * 1000
                 WHEN 'cl' THEN n.size_value * 10
                 WHEN 'un' THEN n.size_value
                 WHEN 'dz' THEN n.size_value * 12
                 WHEN 'peca' THEN n.size_value
                 WHEN 'capsula' THEN n.size_value
                 WHEN 'tablete' THEN n.size_value
                 WHEN 'folha' THEN n.size_value
                 WHEN 'sache' THEN n.size_value
                 WHEN 'rolo' THEN n.size_value
                 WHEN 'saco' THEN n.size_value
             END * COALESCE(n.pack_qty, 1) AS quantity,
             CASE n.size_unit
                 WHEN 'g' THEN 'g'
                 WHEN 'kg' THEN 'g'
                 WHEN 'mg' THEN 'g'
                 WHEN 'ml' THEN 'ml'
                 WHEN 'l' THEN 'ml'
                 WHEN 'lt' THEN 'ml'
                 WHEN 'cl' THEN 'ml'
                 WHEN 'un' THEN 'un'
                 WHEN 'dz' THEN 'un'
                 WHEN 'peca' THEN 'un'
                 WHEN 'capsula' THEN 'un'
                 WHEN 'tablete' THEN 'un'
                 WHEN 'folha' THEN 'un'
                 WHEN 'sache' THEN 'un'
                 WHEN 'rolo' THEN 'un'
                 WHEN 'saco' THEN 'un'
             END AS unit
     ) q
     WHERE sp.active
     {{product_filter}}
)
UPDATE store_listings sl
   SET identity_key = r.identity_key,
       canonical_name = r.canonical_name,
       coverage_group = r.coverage_group,
       comparison_quantity = r.comparison_quantity,
       comparison_unit = r.comparison_unit,
       unit_price_micros = CASE
           WHEN r.comparison_quantity IS NOT NULL AND r.comparison_quantity > 0
            AND sl.effective_price_cents IS NOT NULL
           THEN round(sl.effective_price_cents * 10000.0 / r.comparison_quantity)
       END,
       concept_key = r.concept_key,
       concept_name = CASE WHEN r.concept_key IS NOT NULL THEN r.concept_name END,
       concept_source = CASE WHEN r.concept_key IS NOT NULL THEN r.concept_source END,
       identity_locked = false,
       concept_locked = false
  FROM resolved r
 WHERE sl.source_product_id = r.source_product_id
   AND sl.active
   AND (
       sl.identity_key IS DISTINCT FROM r.identity_key
       OR sl.canonical_name IS DISTINCT FROM r.canonical_name
       OR sl.coverage_group IS DISTINCT FROM r.coverage_group
       OR sl.comparison_quantity IS DISTINCT FROM r.comparison_quantity
       OR sl.comparison_unit IS DISTINCT FROM r.comparison_unit
       OR sl.concept_key IS DISTINCT FROM r.concept_key
       OR sl.concept_name IS DISTINCT FROM r.concept_name
       OR sl.concept_source IS DISTINCT FROM r.concept_source
       OR sl.identity_locked
       OR sl.concept_locked
   )
"""

# 2a. Overrides manuais bloqueados por identity_key (SKU).
_APPLY_SKU_OVERRIDE_BY_KEY = """
WITH matched AS (
    SELECT sl2.id AS listing_id,
           co.target_key,
           co.target_name,
           co.target_department,
           co.comparison_quantity,
           co.comparison_unit
      FROM store_listings sl2
      JOIN source_products sp ON sp.id = sl2.source_product_id
      LEFT JOIN normalized_product_versions n
        ON n.source_product_version_id = sp.current_version_id
       AND n.normalizer_version = :version
       AND n.pipeline_version = :pipeline
      JOIN canonical_overrides co
        ON co.active
       AND co.locked
       AND co.scope_type = 'identity_key'
       AND co.override_kind = 'sku'
       AND (sl2.identity_key = co.source_identity_key OR n.match_key = co.source_identity_key)
     WHERE sl2.active
       {listing_filter_sl2}
)
UPDATE store_listings sl
   SET identity_key = m.target_key,
       canonical_name = m.target_name,
       coverage_group = 'A1',
       department = COALESCE(m.target_department, sl.department),
       comparison_quantity = COALESCE(m.comparison_quantity, sl.comparison_quantity),
       comparison_unit = COALESCE(m.comparison_unit, sl.comparison_unit),
       unit_price_micros = CASE
           WHEN COALESCE(m.comparison_quantity, sl.comparison_quantity) IS NOT NULL
            AND COALESCE(m.comparison_quantity, sl.comparison_quantity) > 0
            AND sl.effective_price_cents IS NOT NULL
           THEN round(
               sl.effective_price_cents * 10000.0
               / COALESCE(m.comparison_quantity, sl.comparison_quantity)
           )
           ELSE sl.unit_price_micros
       END,
       identity_locked = true
  FROM matched m
 WHERE sl.id = m.listing_id
"""

# 2b. Overrides manuais bloqueados por source_product_id (SKU — maior prioridade).
_APPLY_SKU_OVERRIDE_BY_PRODUCT = """
UPDATE store_listings sl
   SET identity_key = co.target_key,
       canonical_name = co.target_name,
       coverage_group = 'A1',
       department = COALESCE(co.target_department, sl.department),
       comparison_quantity = COALESCE(co.comparison_quantity, sl.comparison_quantity),
       comparison_unit = COALESCE(co.comparison_unit, sl.comparison_unit),
       unit_price_micros = CASE
           WHEN COALESCE(co.comparison_quantity, sl.comparison_quantity) IS NOT NULL
            AND COALESCE(co.comparison_quantity, sl.comparison_quantity) > 0
            AND sl.effective_price_cents IS NOT NULL
           THEN round(
               sl.effective_price_cents * 10000.0
               / COALESCE(co.comparison_quantity, sl.comparison_quantity)
           )
           ELSE sl.unit_price_micros
       END,
       identity_locked = true
  FROM canonical_overrides co
 WHERE sl.active
   AND co.active
   AND co.locked
   AND co.scope_type = 'source_product'
   AND co.override_kind = 'sku'
   AND sl.source_product_id = co.source_product_id
   {listing_filter}
"""

# 2c. Overrides manuais bloqueados por identity_key (Conceito).
_APPLY_CONCEPT_OVERRIDE_BY_KEY = """
WITH matched AS (
    SELECT sl2.id AS listing_id,
           co.target_key,
           co.target_name,
           co.target_department,
           co.comparison_quantity,
           co.comparison_unit
      FROM store_listings sl2
      JOIN source_products sp ON sp.id = sl2.source_product_id
      LEFT JOIN normalized_product_versions n
        ON n.source_product_version_id = sp.current_version_id
       AND n.normalizer_version = :version
       AND n.pipeline_version = :pipeline
      JOIN canonical_overrides co
        ON co.active
       AND co.locked
       AND co.scope_type = 'identity_key'
       AND co.override_kind = 'concept'
       AND (sl2.identity_key = co.source_identity_key OR n.match_key = co.source_identity_key)
     WHERE sl2.active
       {listing_filter_sl2}
)
UPDATE store_listings sl
   SET concept_key = m.target_key,
       concept_name = m.target_name,
       concept_source = 'manual',
       department = COALESCE(m.target_department, sl.department),
       comparison_quantity = COALESCE(m.comparison_quantity, sl.comparison_quantity),
       comparison_unit = COALESCE(m.comparison_unit, sl.comparison_unit),
       unit_price_micros = CASE
           WHEN COALESCE(m.comparison_quantity, sl.comparison_quantity) IS NOT NULL
            AND COALESCE(m.comparison_quantity, sl.comparison_quantity) > 0
            AND sl.effective_price_cents IS NOT NULL
           THEN round(
               sl.effective_price_cents * 10000.0
               / COALESCE(m.comparison_quantity, sl.comparison_quantity)
           )
           ELSE sl.unit_price_micros
       END,
       concept_locked = true
  FROM matched m
 WHERE sl.id = m.listing_id
"""

# 2d. Overrides manuais bloqueados por source_product_id (Conceito — maior prioridade).
_APPLY_CONCEPT_OVERRIDE_BY_PRODUCT = """
UPDATE store_listings sl
   SET concept_key = co.target_key,
       concept_name = co.target_name,
       concept_source = 'manual',
       department = COALESCE(co.target_department, sl.department),
       comparison_quantity = COALESCE(co.comparison_quantity, sl.comparison_quantity),
       comparison_unit = COALESCE(co.comparison_unit, sl.comparison_unit),
       unit_price_micros = CASE
           WHEN COALESCE(co.comparison_quantity, sl.comparison_quantity) IS NOT NULL
            AND COALESCE(co.comparison_quantity, sl.comparison_quantity) > 0
            AND sl.effective_price_cents IS NOT NULL
           THEN round(
               sl.effective_price_cents * 10000.0
               / COALESCE(co.comparison_quantity, sl.comparison_quantity)
           )
           ELSE sl.unit_price_micros
       END,
       concept_locked = true
  FROM canonical_overrides co
 WHERE sl.active
   AND co.active
   AND co.locked
   AND co.scope_type = 'source_product'
   AND co.override_kind = 'concept'
   AND sl.source_product_id = co.source_product_id
   {listing_filter}
"""

# Agregado da lista canônica (SKU): calculado em temp table para lock mínimo.
_REFRESH_PRODUCTS_STAGE_SQL = """
CREATE TEMP TABLE tmp_canonical_products ON COMMIT DROP AS
SELECT sl.identity_key,
       mode() WITHIN GROUP (ORDER BY sl.canonical_name) AS canonical_name,
       mode() WITHIN GROUP (ORDER BY sl.department) AS department,
       min(sl.coverage_group) AS coverage_group,
       min(sl.comparison_unit) AS comparison_unit,
       count(DISTINCT ROW(sl.retailer_slug, sl.store_name, sl.product_name))::int AS offers,
       count(DISTINCT sl.retailer_slug)::int AS retailers,
       min(sl.unit_price_micros) AS min_unit_price_micros,
       max(sl.unit_price_micros) AS max_unit_price_micros,
       now() AS refreshed_at
  FROM store_listings sl
 WHERE sl.active
   AND sl.identity_key IS NOT NULL
   AND sl.effective_price_cents IS NOT NULL
   AND (sl.store_region_bucket IS NULL OR sl.store_region_bucket <> 'fora')
 GROUP BY sl.identity_key
"""

_REFRESH_PRODUCTS_SWAP_SQL = """
INSERT INTO canonical_products (
    identity_key, canonical_name, department, coverage_group, comparison_unit,
    offers, retailers, min_unit_price_micros, max_unit_price_micros, refreshed_at
)
SELECT identity_key, canonical_name, department, coverage_group, comparison_unit,
       offers, retailers, min_unit_price_micros, max_unit_price_micros, refreshed_at
  FROM tmp_canonical_products
"""

# Agregado da visão por conceito (1 linha por conceito + unidade base).
_REFRESH_CONCEPTS_STAGE_SQL = """
CREATE TEMP TABLE tmp_canonical_concepts ON COMMIT DROP AS
WITH base AS (
    SELECT sl.concept_key,
           sl.comparison_unit,
           sl.concept_name,
           sl.department,
           sl.concept_source,
           sl.identity_key,
           sl.retailer_slug,
           sl.retailer_name,
           sl.store_name,
           sl.store_region_bucket,
           sl.store_city,
           sl.product_name,
           sl.unit_price_micros,
           sl.effective_price_cents
      FROM store_listings sl
     WHERE sl.active
       AND sl.concept_key IS NOT NULL
       AND sl.comparison_unit IS NOT NULL
       AND sl.unit_price_micros IS NOT NULL
       AND sl.effective_price_cents IS NOT NULL
       AND (sl.store_region_bucket IS NULL OR sl.store_region_bucket <> 'fora')
),
agg AS (
    SELECT concept_key,
           comparison_unit,
           mode() WITHIN GROUP (ORDER BY concept_name) AS concept_name,
           mode() WITHIN GROUP (ORDER BY department) AS department,
           CASE
               WHEN bool_or(concept_source = 'manual') THEN 'manual'
               WHEN bool_or(concept_source = 'llm') THEN 'llm'
               ELSE 'rule'
           END AS concept_source,
           count(DISTINCT ROW(retailer_slug, store_name, product_name))::int AS offers,
           count(DISTINCT retailer_slug)::int AS retailers,
           count(DISTINCT COALESCE(identity_key, product_name))::int AS sku_count,
           min(unit_price_micros) AS min_unit_price_micros,
           max(unit_price_micros) AS max_unit_price_micros
      FROM base
     GROUP BY concept_key, comparison_unit
),
best AS (
    SELECT DISTINCT ON (concept_key, comparison_unit)
           concept_key,
           comparison_unit,
           retailer_name AS cheapest_retailer,
           store_name AS cheapest_store,
           COALESCE(NULLIF(store_city, ''), store_region_bucket) AS cheapest_store_region,
           product_name AS cheapest_product_name
      FROM base
     ORDER BY concept_key, comparison_unit, unit_price_micros ASC, effective_price_cents ASC
)
SELECT a.concept_key,
       a.comparison_unit,
       a.concept_name,
       a.department,
       a.concept_source,
       a.offers,
       a.retailers,
       a.sku_count,
       a.min_unit_price_micros,
       a.max_unit_price_micros,
       b.cheapest_retailer,
       b.cheapest_store,
       b.cheapest_store_region,
       b.cheapest_product_name,
       now() AS refreshed_at
  FROM agg a
  JOIN best b
    ON b.concept_key = a.concept_key
   AND b.comparison_unit = a.comparison_unit
"""

_REFRESH_CONCEPTS_SWAP_SQL = """
INSERT INTO canonical_concepts (
    concept_key, comparison_unit, concept_name, department, concept_source,
    offers, retailers, sku_count, min_unit_price_micros, max_unit_price_micros,
    cheapest_retailer, cheapest_store, cheapest_store_region,
    cheapest_product_name, refreshed_at
)
SELECT concept_key, comparison_unit, concept_name, department, concept_source,
       offers, retailers, sku_count, min_unit_price_micros, max_unit_price_micros,
       cheapest_retailer, cheapest_store, cheapest_store_region,
       cheapest_product_name, refreshed_at
  FROM tmp_canonical_concepts
"""


def refresh_canonical_products(db: Session) -> int:
    """Reconstrói ``canonical_products`` usando staging temporário para lock mínimo."""
    db.execute(text("DROP TABLE IF EXISTS tmp_canonical_products"))
    db.execute(text(_REFRESH_PRODUCTS_STAGE_SQL))
    db.execute(text("TRUNCATE canonical_products"))
    db.execute(text(_REFRESH_PRODUCTS_SWAP_SQL))
    db.commit()
    db.execute(text("ANALYZE canonical_products"))
    db.commit()
    return int(db.scalar(text("SELECT count(*) FROM canonical_products")) or 0)


def refresh_canonical_concepts(db: Session) -> int:
    """Reconstrói ``canonical_concepts`` usando staging temporário para lock mínimo."""
    db.execute(text("DROP TABLE IF EXISTS tmp_canonical_concepts"))
    db.execute(text(_REFRESH_CONCEPTS_STAGE_SQL))
    db.execute(text("TRUNCATE canonical_concepts"))
    db.execute(text(_REFRESH_CONCEPTS_SWAP_SQL))
    db.commit()
    db.execute(text("ANALYZE canonical_concepts"))
    db.commit()
    return int(db.scalar(text("SELECT count(*) FROM canonical_concepts")) or 0)


def _apply_locked_overrides(
    db: Session,
    *,
    params: dict,
    listing_filter: str = "",
) -> int:
    has_active = db.scalar(
        text("SELECT 1 FROM canonical_overrides WHERE active AND locked LIMIT 1")
    )
    if not has_active:
        return 0
    listing_filter_sl2 = listing_filter.replace("sl.", "sl2.")
    touched = 0
    touched += int(
        db.execute(
            text(_APPLY_SKU_OVERRIDE_BY_KEY.format(listing_filter_sl2=listing_filter_sl2)),
            params,
        ).rowcount
        or 0
    )
    touched += int(
        db.execute(
            text(_APPLY_SKU_OVERRIDE_BY_PRODUCT.format(listing_filter=listing_filter)),
            params,
        ).rowcount
        or 0
    )
    touched += int(
        db.execute(
            text(_APPLY_CONCEPT_OVERRIDE_BY_KEY.format(listing_filter_sl2=listing_filter_sl2)),
            params,
        ).rowcount
        or 0
    )
    touched += int(
        db.execute(
            text(_APPLY_CONCEPT_OVERRIDE_BY_PRODUCT.format(listing_filter=listing_filter)),
            params,
        ).rowcount
        or 0
    )
    return touched


def project_all(db: Session) -> int:
    """Projeta identidade canônica (SKU), conceito e overrides em todos os listings ativos."""
    params = {"version": NORMALIZER_VERSION, "pipeline": PIPELINE_VERSION}
    result = db.execute(
        text(
            _PROJECT_COMBINED_BODY.format(
                llm_product_filter="",
                product_filter="",
            )
        ),
        params,
    )
    overridden = _apply_locked_overrides(db, params=params, listing_filter="")
    db.commit()
    refresh_canonical_products(db)
    refresh_canonical_concepts(db)
    return max(int(result.rowcount or 0), overridden)


def project_products(db: Session, product_ids: list[int]) -> int:
    """Projeta só os produtos informados (job incremental ou edição de override)."""
    if not product_ids:
        return 0
    params = {
        "version": NORMALIZER_VERSION,
        "pipeline": PIPELINE_VERSION,
        "product_ids": product_ids,
    }
    result = db.execute(
        text(
            _PROJECT_COMBINED_BODY.format(
                llm_product_filter="AND lc.source_product_id = ANY(:product_ids)",
                product_filter="AND sp.id = ANY(:product_ids)",
            )
        ),
        params,
    )
    overridden = _apply_locked_overrides(
        db,
        params=params,
        listing_filter="AND sl.source_product_id = ANY(:product_ids)",
    )
    db.commit()
    refresh_canonical_products(db)
    refresh_canonical_concepts(db)
    return max(int(result.rowcount or 0), overridden)


def project_retailer(db: Session, retailer_slug: str) -> int:
    """Projeta todos os produtos ativos de uma rede (após o normalize da coleta)."""
    rows = db.execute(
        text(
            """
            SELECT sp.id
              FROM source_products sp
              JOIN catalog_sources cs ON cs.id = sp.source_id
              JOIN retailers r ON r.id = cs.retailer_id
             WHERE sp.active AND r.slug = :slug
            """
        ),
        {"slug": retailer_slug},
    ).scalars().all()
    return project_products(db, [int(value) for value in rows])
