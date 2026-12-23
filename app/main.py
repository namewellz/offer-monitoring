from contextlib import asynccontextmanager
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from redis import Redis
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.annotation.routes import router as annotation_router
from app.canonical.dictionary import apply_brand_action, approve_selected, dictionary_page
from app.canonical.review_queue import queue_snapshot
from app.canonical.stats import coverage_snapshot
from app.catalog.dashboard import (
    RETAILERS,
    catalog_csv_header,
    catalog_csv_rows,
    render_catalog_dashboard,
)
from app.home import render_home
from app.catalog.taxonomy import CANONICAL_DEPARTMENTS
from app.catalog.update_dashboard import render_update_dashboard
from app.canonical.coverage import (
    ORPHAN_REASONS,
    coverage_scoreboard as canonical_coverage_scoreboard,
    orphan_products as canonical_orphan_products,
    search_link_targets as canonical_search_link_targets,
)
from app.canonical.overrides import (
    link_isolated_pair as canonical_link_isolated_pair,
    list_overrides as canonical_list_overrides,
    revoke_override as canonical_revoke_override,
    search_source_products as canonical_search_source_products,
    upsert_override as canonical_upsert_override,
    upsert_overrides_batch as canonical_upsert_overrides_batch,
)
from app.canonical.pages import (
    render_canonical_detail,
    render_canonical_list,
    render_concept_detail,
    render_concepts_list,
    render_coverage_page,
    render_overrides_page,
)
from app.catalog.v2.canonical_read import (
    canonical_concept_offers as v2_canonical_concept_offers,
)
from app.catalog.v2.canonical_read import (
    canonical_concepts as v2_canonical_concepts,
)
from app.catalog.v2.canonical_read import (
    canonical_concepts_stats as v2_canonical_concepts_stats,
)
from app.catalog.v2.canonical_read import (
    canonical_offers as v2_canonical_offers,
)
from app.catalog.v2.canonical_read import (
    canonical_products as v2_canonical_products,
)
from app.catalog.v2.canonical_read import (
    canonical_stats as v2_canonical_stats,
)
from app.core.timezone import to_local
from app.catalog.v2.read import (
    department_counts as v2_department_counts,
)
from app.catalog.v2.read import (
    latest_runs as v2_latest_runs,
)
from app.catalog.v2.read import (
    price_history_results as v2_price_history_results,
)
from app.catalog.v2.read import (
    price_page as v2_price_page,
)
from app.catalog.v2.read import (
    price_result_count as v2_price_result_count,
)
from app.catalog.v2.read import (
    price_results as v2_price_results,
)
from app.classification.canonical import (
    category_counts,
    department_seed,
    distinct_canonicals,
    normalize_all,
    seed_categories,
    set_canonicals,
)
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.models import (
    CatalogPriceObservation,
    CatalogProduct,
    CatalogRun,
    DiscoveryRun,
    ExtractionRun,
    Flyer,
    FlyerPage,
    FlyerSource,
    OfferPackage,
    OfferPrice,
    ProductOffer,
    Retailer,
    RunStatus,
    Store,
)
from app.db.session import get_db
from app.enrichment.brands_dashboard import render_brands_page
from app.enrichment.butcher import butcher_comparison
from app.enrichment.categories_dashboard import render_categories_page
from app.enrichment.dashboard import render_butcher_dashboard
from app.enrichment.department_review import department_review
from app.enrichment.department_review_dashboard import render_department_review_page
from app.enrichment.dept_prices import dept_price_rows
from app.enrichment.dept_prices_dashboard import render_dept_prices_page
from app.enrichment.produce_prices import produce_price_rows
from app.enrichment.produce_prices_dashboard import render_produce_prices_page
from app.enrichment.review import butcher_review
from app.enrichment.review_dashboard import render_butcher_review
from app.enrichment.shop_catalog import catalog_search_index, catalog_search_index_json
from app.extraction.ollama_client import OllamaVisionClient
from app.jobs.queue import (
    catalog_collection_job,
    enqueue_catalog_collection,
    enqueue_discovery,
    get_queue,
    recent_catalog_collection_jobs,
)
from app.jobs.tasks import CATALOG_COLLECTORS
from app.shopping import store as shopping_store
from app.shopping.pages import render_builder, render_index

configure_logging()


def _butcher_warm_loop() -> None:
    """Mantém o cache do comparativo de Açougue quente (cálculo ~13s).

    O primeiro warm é síncrono no startup (antes de servir requisições); este
    daemon apenas re-aquece periodicamente para o TTL nunca expirar com o
    usuário esperando. Falhas (ex.: banco indisponível) são engolidas.
    """
    import time as _time

    while True:
        _time.sleep(180)
        try:
            from app.enrichment.butcher import warm_butcher_cache

            warm_butcher_cache()
        except Exception:
            pass
        try:
            from app.enrichment.dept_prices import warm_department_prices

            warm_department_prices("Mercearia")
        except Exception:
            pass
        try:
            from app.enrichment.produce_prices import warm_produce_prices

            warm_produce_prices("Hortifruti")
        except Exception:
            pass
        try:
            from app.enrichment.shop_catalog import warm_shop_catalog

            warm_shop_catalog()
        except Exception:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    import threading

    # Aquece antes de aceitar tráfego: o primeiro GET nunca fica 13s frio.
    try:
        from app.enrichment.butcher import warm_butcher_cache

        warm_butcher_cache()
    except Exception:
        pass
    try:
        from app.enrichment.produce_prices import warm_produce_prices

        warm_produce_prices("Hortifruti")
    except Exception:
        pass
    threading.Thread(target=_butcher_warm_loop, daemon=True, name="butcher-warm").start()
    threading.Thread(target=_views_refresh_loop, daemon=True, name="views-refresh").start()
    yield


app = FastAPI(title="Offer Monitoring", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def store_filter_middleware(request: Request, call_next):
    """Filtros de loja (rede/cidade/bairro/tipo/region) via query string + rotulo curto no mobile."""
    from app.stores import CURRENT_FILTER, StoreFilter, label_assets

    token = CURRENT_FILTER.set(StoreFilter.from_params(request.query_params))
    try:
        response = await call_next(request)
        path = request.url.path
        if (
            path.startswith(("/catalog", "/shopping-lists"))
            and response.headers.get("content-type", "").startswith("text/html")
        ):
            body = b"".join([chunk async for chunk in response.body_iterator])
            try:
                from app.db.session import SessionLocal

                with SessionLocal() as db:
                    assets = label_assets(db).encode("utf-8")
                marker = b"</body>"
                body = body.replace(marker, assets + marker, 1) if marker in body else body + assets
            except Exception:  # noqa: BLE001 - rotulo curto e opcional
                pass
            headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
            return Response(content=body, status_code=response.status_code, headers=headers,
                            media_type=response.media_type)
        return response
    finally:
        CURRENT_FILTER.reset(token)


@app.get("/api/stores")
def api_stores(
    rede: str | None = None,
    cidade: str | None = None,
    bairro: str | None = None,
    tipo: str | None = None,
    region: str | None = None,
    db: Session = Depends(get_db),
):
    """Lojas com rotulos de exibicao e filtros (padrao oculta region=fora; region=all mostra tudo).

    Nunca expoe CEP.
    """
    from app.stores import StoreFilter, list_stores

    flt = StoreFilter.from_params(
        {"rede": rede, "cidade": cidade, "bairro": bairro, "tipo": tipo, "region": region}
    )
    stores = list_stores(db, flt)
    facets = {
        name: sorted({s[key] for s in stores if s[key]})
        for name, key in (("rede", "rede"), ("cidade", "cidade"), ("bairro", "bairro"),
                          ("tipo", "tipo"), ("region", "region"))
    }
    return {"count": len(stores), "stores": stores, "facets": facets}
app.include_router(annotation_router)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")


import threading as _threading
import time as _time

_VIEWS_CACHE = {}
_VIEWS_LOCK = _threading.Lock()
_VIEWS_FP = {"fp": None}
_VIEWS_LAST_PRIME = {"ts": 0.0}


def _fingerprint(db) -> str:
    """Geração dos dados: muda quando há nova coleta ou classificação."""
    from hashlib import sha256

    from app.db.models_v2 import CollectionRun, LlmClassification

    runs = db.execute(
        select(func.max(CollectionRun.finished_at), func.count()).select_from(CollectionRun)
    ).first()
    cls = db.execute(
        select(func.max(LlmClassification.updated_at), func.count()).select_from(LlmClassification)
    ).first()
    payload = f"{runs[0]}|{runs[1]}|{cls[0]}|{cls[1]}"
    return sha256(payload.encode("utf-8")).hexdigest()[:24]


def _views_get(key: str, build, db):
    """Cache por geração: recalcula apenas quando os dados (coletas/LLM) mudam."""
    fp = _fingerprint(db)
    with _VIEWS_LOCK:
        entry = _VIEWS_CACHE.get(key)
        if entry is not None and entry[0] == fp:
            return entry[1]
    value = build()
    with _VIEWS_LOCK:
        _VIEWS_CACHE[key] = (fp, value)
        if len(_VIEWS_CACHE) > 300:
            _VIEWS_CACHE.pop(next(iter(_VIEWS_CACHE)), None)
    return value


def _views_prime(db) -> None:
    """Pré-calcula as visões pesadas da geração atual (e reaquece caches legados)."""
    fp = _fingerprint(db)
    with _VIEWS_LOCK:
        done = _VIEWS_FP.get("fp") == fp and bool(_VIEWS_CACHE)
    _VIEWS_FP["fp"] = fp
    if done:
        return

    def store(key, build):
        try:
            value = build()
        except Exception:
            return
        with _VIEWS_LOCK:
            _VIEWS_CACHE[key] = (fp, value)

    store("review:Açougue", lambda: butcher_review(db))
    store("review:Mercearia", lambda: department_review(db, "Mercearia"))
    store("canonical_stats", lambda: v2_canonical_stats(db))
    # caches internos (butcher/produce/lista) também refletem a nova geração
    try:
        from app.enrichment.produce_prices import warm_produce_prices

        warm_produce_prices("Hortifruti")
    except Exception:
        pass
    try:
        from app.enrichment.butcher import warm_butcher_cache

        warm_butcher_cache()
    except Exception:
        pass
    try:
        from app.enrichment.shop_catalog import warm_shop_catalog

        warm_shop_catalog()
    except Exception:
        pass


def _views_refresh_loop() -> None:
    """Watcher: ao detectar nova coleta/classificação invalida e pré-calcula."""
    _time.sleep(1)

    def prime_thread():
        try:
            from app.db.session import SessionLocal

            with SessionLocal() as db:
                _views_prime(db)
        except Exception:
            pass

    prime_thread()
    while True:
        _time.sleep(6)
        try:
            from app.db.session import SessionLocal

            with SessionLocal() as db:
                fp = _fingerprint(db)
            if fp != _VIEWS_FP.get("fp"):
                _VIEWS_FP["fp"] = fp
                with _VIEWS_LOCK:
                    stale = [k for k, (generation, _v) in _VIEWS_CACHE.items() if generation != fp]
                    for key in stale:
                        _VIEWS_CACHE.pop(key, None)
                now = _time.monotonic()
                if now - _VIEWS_LAST_PRIME["ts"] > 60:
                    _VIEWS_LAST_PRIME["ts"] = now
                    _threading.Thread(target=prime_thread, daemon=True).start()
        except Exception:
            pass


def latest_catalog_run_ids():
    ranked = (
        select(
            CatalogRun.id.label("run_id"),
            func.row_number()
            .over(
                partition_by=(CatalogRun.retailer_id, CatalogRun.store_id),
                order_by=CatalogRun.collected_at.desc(),
            )
            .label("position"),
        )
        .where(CatalogRun.status == RunStatus.SUCCESS)
        .subquery()
    )
    return select(ranked.c.run_id).where(ranked.c.position == 1)


def catalog_price_condition(tier_prices: list | None) -> tuple[str, str]:
    wholesale_tiers = [
        tier
        for tier in (tier_prices or [])
        if tier.get("condition") == "wholesale" and tier.get("price") is not None
    ]
    club_tiers = [
        tier
        for tier in (tier_prices or [])
        if tier.get("condition") == "club" and tier.get("price") is not None
    ]
    app_tiers = [
        tier
        for tier in (tier_prices or [])
        if tier.get("condition") == "app" and tier.get("price") is not None
    ]
    quantity_tiers = sorted(
        (
            tier
            for tier in (tier_prices or [])
            if tier.get("minimum_quantity") is not None
            and int(tier["minimum_quantity"]) > 1
            and tier.get("condition", "quantity") == "quantity"
        ),
        key=lambda tier: (int(tier["minimum_quantity"]), float(tier.get("price") or 0)),
    )
    if not wholesale_tiers and not club_tiers and not app_tiers and not quantity_tiers:
        return "Preço final", "final"
    descriptions = [
        f"Clube/Connect: R$ {format(float(tier['price']), '.2f').replace('.', ',')}"
        for tier in club_tiers
    ]
    descriptions[0:0] = [
        f"Atacado: R$ {format(float(tier['price']), '.2f').replace('.', ',')}"
        for tier in wholesale_tiers
    ]
    descriptions.extend(
        f"App a partir de {int(tier.get('minimum_quantity') or 1)} un.: "
        f"R$ {format(float(tier['price']), '.2f').replace('.', ',')}"
        for tier in app_tiers
    )
    descriptions.extend(
        f"A partir de {int(tier['minimum_quantity'])} un.: "
        f"R$ {format(float(tier['price']), '.2f').replace('.', ',')}"
        for tier in quantity_tiers
        if tier.get("price") is not None
    )
    condition_types = [
        name
        for name, values in (
            ("wholesale", wholesale_tiers),
            ("club", club_tiers),
            ("app", app_tiers),
            ("quantity", quantity_tiers),
        )
        if values
    ]
    if len(condition_types) > 1:
        return ("Preço condicionado — " + " · ".join(descriptions), "+".join(condition_types))
    if wholesale_tiers:
        return ("Preço atacado — " + " · ".join(descriptions), "wholesale")
    if club_tiers:
        return ("Preço Clube/Connect — " + " · ".join(descriptions), "club")
    if app_tiers:
        return ("Preço exclusivo no App — " + " · ".join(descriptions), "app")
    return ("Por quantidade — " + " · ".join(descriptions), "quantity")


def catalog_price_query(
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    direction: str = "all",
    minimum_percent: float = 0,
    include_unchanged: bool = False,
    offers_only: bool = False,
):
    query = (
        select(
            CatalogPriceObservation,
            CatalogProduct,
            CatalogRun,
            Retailer,
            Store,
        )
        .join(CatalogProduct, CatalogPriceObservation.product_id == CatalogProduct.id)
        .join(CatalogRun, CatalogPriceObservation.run_id == CatalogRun.id)
        .join(Retailer, CatalogRun.retailer_id == Retailer.id)
        .outerjoin(Store, CatalogPriceObservation.store_id == Store.id)
        .where(CatalogPriceObservation.run_id.in_(latest_catalog_run_ids()))
    )
    if not include_unchanged:
        query = query.where(
            CatalogPriceObservation.price_change_percent.is_not(None),
            CatalogPriceObservation.price_change_percent != 0,
            func.abs(CatalogPriceObservation.price_change_percent) >= minimum_percent,
        )
    elif minimum_percent > 0:
        query = query.where(
            CatalogPriceObservation.price_change_percent.is_not(None),
            func.abs(CatalogPriceObservation.price_change_percent) >= minimum_percent,
        )
    if offers_only:
        query = query.where(
            CatalogPriceObservation.available.is_(True),
            CatalogPriceObservation.sales_price.is_not(None),
            or_(
                CatalogPriceObservation.regular_price > CatalogPriceObservation.sales_price,
                CatalogPriceObservation.discount > 0,
                func.jsonb_array_length(CatalogPriceObservation.tier_prices) > 0,
                CatalogPriceObservation.offer_tags.contains(["promotion"]),
                CatalogPriceObservation.offer_tags.contains(["weekly-offers"]),
            ),
        )
    if product:
        query = query.where(CatalogProduct.name.ilike(f"%{product}%"))
    if retailer:
        query = query.where(Retailer.slug == retailer)
    if department:
        if department not in CANONICAL_DEPARTMENTS:
            raise HTTPException(400, "unknown department")
        query = query.where(CatalogProduct.department == department)
    if direction == "up":
        query = query.where(CatalogPriceObservation.price_change_percent > 0)
    elif direction == "down":
        query = query.where(CatalogPriceObservation.price_change_percent < 0)
    elif direction != "all":
        raise HTTPException(400, "direction must be all, up or down")
    return query


def catalog_price_result_count(
    db: Session,
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    direction: str = "all",
    minimum_percent: float = 0,
    include_unchanged: bool = False,
    offers_only: bool = False,
) -> int:
    query = catalog_price_query(
        product=product,
        retailer=retailer,
        department=department,
        direction=direction,
        minimum_percent=minimum_percent,
        include_unchanged=include_unchanged,
        offers_only=offers_only,
    )
    return int(db.scalar(select(func.count()).select_from(query.subquery())) or 0)


def catalog_price_change_results(
    db: Session,
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    direction: str = "all",
    minimum_percent: float = 0,
    limit: int = 200,
    offset: int = 0,
    include_unchanged: bool = False,
    offers_only: bool = False,
) -> list[dict]:
    query = catalog_price_query(
        product=product,
        retailer=retailer,
        department=department,
        direction=direction,
        minimum_percent=minimum_percent,
        include_unchanged=include_unchanged,
        offers_only=offers_only,
    )
    ordering = (
        (
            CatalogPriceObservation.discount.desc().nulls_last(),
            CatalogProduct.name,
        )
        if offers_only
        else (
            func.abs(CatalogPriceObservation.price_change_percent).desc().nulls_last(),
            CatalogProduct.name,
        )
    )
    rows = db.execute(
        query.order_by(*ordering).offset(max(offset, 0)).limit(min(max(limit, 1), 1000))
    ).all()
    results = []
    for observation, catalog_product, run, catalog_retailer, catalog_store in rows:
        percent = observation.price_change_percent
        trend = (
            "sem referência anterior"
            if percent is None
            else "mais caro"
            if percent > 0
            else "mais barato"
            if percent < 0
            else "sem alteração"
        )
        results.append(
            {
                "product_id": catalog_product.id,
                "external_id": catalog_product.external_id,
                "ean": catalog_product.ean,
                "product": catalog_product.name,
                "brand": catalog_product.brand,
                "department": catalog_product.department,
                "source_categories": catalog_product.categories,
                "retailer": catalog_retailer.name,
                "retailer_slug": catalog_retailer.slug,
                "store": (catalog_store.display_name or catalog_store.name) if catalog_store else None,
                "observed_at": observation.observed_at,
                "previous_price": observation.previous_sales_price,
                "regular_price": observation.regular_price,
                "current_price": observation.sales_price,
                "discount": observation.discount,
                "change_amount": observation.price_change_amount,
                "change_percent": percent,
                "offer_tags": observation.offer_tags,
                "tier_prices": observation.tier_prices,
                "price_condition": catalog_price_condition(observation.tier_prices)[0],
                "price_condition_type": catalog_price_condition(observation.tier_prices)[1],
                "trend": trend,
                "summary": (
                    f"{catalog_product.name}: {abs(percent):.2f}% {trend}"
                    if percent is not None
                    else f"{catalog_product.name}: {trend}"
                ),
                "run_id": run.id,
            }
        )
    return results


def catalog_price_history_results(
    db: Session,
    product_id: str | None = None,
    ean: str | None = None,
    retailer: str | None = None,
    limit: int = 500,
) -> list[dict]:
    if not product_id and not ean:
        raise HTTPException(400, "product_id or ean is required")
    query = (
        select(
            CatalogPriceObservation,
            CatalogProduct,
            CatalogRun,
            Retailer,
            Store,
        )
        .join(CatalogProduct, CatalogPriceObservation.product_id == CatalogProduct.id)
        .join(CatalogRun, CatalogPriceObservation.run_id == CatalogRun.id)
        .join(Retailer, CatalogRun.retailer_id == Retailer.id)
        .outerjoin(Store, CatalogPriceObservation.store_id == Store.id)
    )
    if product_id:
        query = query.where(CatalogProduct.id == product_id)
    if ean:
        query = query.where(CatalogProduct.ean == ean)
    if retailer:
        query = query.where(Retailer.slug == retailer)
    rows = db.execute(
        query.order_by(CatalogPriceObservation.observed_at.desc()).limit(min(max(limit, 1), 5000))
    ).all()
    return [
        {
            "product_id": catalog_product.id,
            "external_id": catalog_product.external_id,
            "ean": catalog_product.ean,
            "product": catalog_product.name,
            "department": catalog_product.department,
            "source_categories": catalog_product.categories,
            "retailer": catalog_retailer.name,
            "retailer_slug": catalog_retailer.slug,
            "store": (catalog_store.display_name or catalog_store.name) if catalog_store else None,
            "run_id": run.id,
            "run_status": run.status,
            "observed_at": observation.observed_at,
            "available": observation.available,
            "regular_price": observation.regular_price,
            "sales_price": observation.sales_price,
            "previous_price": observation.previous_sales_price,
            "change_amount": observation.price_change_amount,
            "change_percent": observation.price_change_percent,
            "offer_tags": observation.offer_tags,
        }
        for observation, catalog_product, run, catalog_retailer, catalog_store in rows
    ]


def item_or_404(item, name: str):
    if item is None:
        raise HTTPException(404, f"{name} not found")
    return item


def offer_results(
    db: Session,
    product: str | None = None,
    flyer_id: str | None = None,
    brand: str | None = None,
    department: str | None = None,
) -> list[dict]:
    query = (
        select(ProductOffer, Flyer, FlyerPage, Store, Retailer)
        .join(Flyer, ProductOffer.flyer_id == Flyer.id)
        .join(FlyerPage, ProductOffer.page_id == FlyerPage.id)
        .join(Store, Flyer.store_id == Store.id)
        .join(Retailer, Store.retailer_id == Retailer.id)
        .join(ExtractionRun, ProductOffer.extraction_run_id == ExtractionRun.id)
        .where(ExtractionRun.preferred.is_(True))
    )
    if product:
        query = query.where(ProductOffer.raw_name.ilike(f"%{product}%"))
    if flyer_id:
        query = query.where(ProductOffer.flyer_id == flyer_id)
    if brand:
        query = query.where(ProductOffer.brand.ilike(f"%{brand}%"))
    if department:
        if department not in CANONICAL_DEPARTMENTS:
            raise HTTPException(400, "unknown department")
        query = query.where(ProductOffer.category == department)
    rows = db.execute(query.order_by(ProductOffer.created_at.desc()).limit(500)).all()
    results = []
    for item, flyer, page, store, retailer in rows:
        prices = db.scalars(select(OfferPrice).where(OfferPrice.offer_id == item.id)).all()
        unit_price = next((price for price in prices if price.type == "UNIT_PRICE"), None)
        conditional = next(
            (
                price
                for price in prices
                if price.type == "MIN_QUANTITY"
                and price.minimum_quantity
                and not (
                    unit_price
                    and price.price == unit_price.price
                    and not (price.description or "").strip()
                )
            ),
            None,
        )
        from_to = next((price for price in prices if price.type == "FROM_TO"), None)
        fallback = next((price for price in prices if price.price is not None), None)
        if conditional:
            normal_price = unit_price.price if unit_price else conditional.previous_price
            offer_price = conditional.price
        elif from_to and from_to.previous_price is not None:
            normal_price = from_to.previous_price
            offer_price = from_to.price
        else:
            normal_price = (unit_price or fallback).price if (unit_price or fallback) else None
            offer_price = None
        results.append(
            {
                "id": item.id,
                "product": item.normalized_name or item.raw_name,
                "department": item.category or "Outros",
                "price": normal_price,
                "offer_price": offer_price,
                "minimum_quantity": conditional.minimum_quantity if conditional else None,
                "supermarket": retailer.name,
                "store": store.display_name or store.name,
                "city": store.city,
                "valid_from": flyer.valid_from,
                "valid_until": flyer.valid_until,
                "source_image": f"/pages/{page.id}/image",
                "original_image_url": page.source_url,
            }
        )
    return results


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(db: Session = Depends(get_db)):
    return render_home(db)


@app.get("/ofertas", response_class=HTMLResponse, include_in_schema=False)
def offers_dashboard(product: str | None = None, db: Session = Depends(get_db)):
    results = offer_results(db, product)
    rows = []
    for result in results:
        price = result["price"]
        offer_price = result["offer_price"]
        if offer_price is not None:
            regular = f"R$ {price:.2f}".replace(".", ",") if price is not None else ""
            offer = f"R$ {offer_price:.2f}".replace(".", ",")
            price_text = f"{regular} → {offer}" if regular else offer
        else:
            price_text = f"R$ {price:.2f}".replace(".", ",") if price is not None else "—"
        if result["minimum_quantity"]:
            price_text += f" (mín. {result['minimum_quantity']} un.)"
        validity = " — ".join(
            value.strftime("%d/%m/%Y") if value else "?"
            for value in (result["valid_from"], result["valid_until"])
        )
        rows.append(
            "<tr>"
            f'<td><a href="{result["source_image"]}" target="_blank">{escape(result["product"])}</a></td>'
            f"<td>{escape(price_text)}</td>"
            f"<td>{escape(result['supermarket'])}</td>"
            f"<td>{escape(result['store'])} — {escape(result['city'])}</td>"
            f"<td>{validity}</td>"
            "</tr>"
        )
    empty = '<tr><td colspan="5">Nenhuma oferta extraída ainda.</td></tr>'
    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Ofertas monitoradas</title><style>
body{{font-family:system-ui,sans-serif;margin:0;background:#f5f6f8;color:#17202a}}
main{{max-width:1200px;margin:40px auto;padding:0 20px}}h1{{margin-bottom:8px}}
form{{display:flex;gap:8px;margin:24px 0}}input{{flex:1;padding:12px;border:1px solid #ccd1d7;border-radius:8px}}
button{{padding:12px 18px;border:0;border-radius:8px;background:#176b47;color:white;cursor:pointer}}
.table{{overflow:auto;background:white;border-radius:12px;box-shadow:0 2px 12px #0000000d}}
table{{width:100%;border-collapse:collapse}}th,td{{padding:14px;text-align:left;border-bottom:1px solid #edf0f2}}
th{{background:#eef7f2;white-space:nowrap}}small{{color:#607080}}
</style></head><body><main><h1>Ofertas monitoradas</h1>
<small>{len(results)} oferta(s) da extração mais recente de cada encarte · <a href="/annotation">Revisar marcações</a> · <a href="/catalog">Variações de preço</a></small>
<form><input name="product" value="{escape(product or "")}" placeholder="Buscar produto"><button>Buscar</button></form>
<div class="table"><table><thead><tr><th>Produto</th><th>Preço</th><th>Supermercado</th><th>Loja</th><th>Validade</th></tr></thead>
<tbody>{"".join(rows) or empty}</tbody></table></div></main></body></html>"""


@app.get("/offer-results")
def offer_results_api(
    product: str | None = None,
    department: str | None = None,
    db: Session = Depends(get_db),
):
    return offer_results(db, product, department=department)


@app.get("/catalog/price-changes")
def catalog_price_changes(
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    direction: str = "all",
    minimum_percent: float = 0,
    limit: int = 200,
    db: Session = Depends(get_db),
):
    return catalog_price_change_results(
        db,
        product=product,
        retailer=retailer,
        department=department,
        direction=direction,
        minimum_percent=minimum_percent,
        limit=limit,
    )


@app.get("/catalog/departments")
def catalog_departments(db: Session = Depends(get_db)):
    counts = dict(
        db.execute(
            select(CatalogProduct.department, func.count(func.distinct(CatalogProduct.id)))
            .join(
                CatalogPriceObservation,
                CatalogPriceObservation.product_id == CatalogProduct.id,
            )
            .where(CatalogPriceObservation.run_id.in_(latest_catalog_run_ids()))
            .group_by(CatalogProduct.department)
        ).all()
    )
    return [
        {"name": department, "product_count": counts.get(department, 0)}
        for department in CANONICAL_DEPARTMENTS
    ]


@app.get("/catalog/prices")
def catalog_prices(
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    direction: str = "all",
    minimum_percent: float = 0,
    limit: int = 500,
    db: Session = Depends(get_db),
):
    return catalog_price_change_results(
        db,
        product=product,
        retailer=retailer,
        department=department,
        direction=direction,
        minimum_percent=minimum_percent,
        limit=limit,
        include_unchanged=True,
    )


@app.get("/catalog/offers")
def catalog_offers(
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    limit: int = 500,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    return catalog_price_change_results(
        db,
        product=product,
        retailer=retailer,
        department=department,
        limit=limit,
        offset=offset,
        include_unchanged=True,
        offers_only=True,
    )


@app.get("/catalog/price-history")
def catalog_price_history(
    product_id: str | None = None,
    ean: str | None = None,
    retailer: str | None = None,
    limit: int = 500,
    db: Session = Depends(get_db),
):
    return catalog_price_history_results(
        db,
        product_id=product_id,
        ean=ean,
        retailer=retailer,
        limit=limit,
    )


@app.get("/catalog/v2/price-changes")
def v2_catalog_price_changes(
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    direction: str = "all",
    minimum_percent: float = 0,
    limit: int = 200,
    db: Session = Depends(get_db),
):
    try:
        return v2_price_results(
            db,
            product=product,
            retailer=retailer,
            department=department,
            direction=direction,
            minimum_percent=minimum_percent,
            view="changes",
            limit=min(max(limit, 1), 1000),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/catalog/v2/prices")
def v2_catalog_prices(
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    direction: str = "all",
    minimum_percent: float = 0,
    limit: int = 500,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    try:
        return v2_price_results(
            db,
            product=product,
            retailer=retailer,
            department=department,
            direction=direction,
            minimum_percent=minimum_percent,
            view="all",
            limit=min(max(limit, 1), 1000),
            offset=max(offset, 0),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/catalog/v2/offers")
def v2_catalog_offers(
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    limit: int = 500,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    results = v2_price_results(
        db,
        product=product,
        retailer=retailer,
        department=department,
        view="offers",
        limit=min(max(limit, 1), 1000),
        offset=max(offset, 0),
    )
    return results


@app.get("/catalog/v2/price-history")
def v2_catalog_price_history(
    product_id: int | None = None,
    ean: str | None = None,
    retailer: str | None = None,
    limit: int = 500,
    db: Session = Depends(get_db),
):
    try:
        return v2_price_history_results(
            db,
            product_id=product_id,
            ean=ean,
            retailer=retailer,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/catalog/v2/departments")
def v2_catalog_departments(db: Session = Depends(get_db)):
    counts = v2_department_counts(db)
    return [
        {"name": department, "product_count": counts.get(department, 0)}
        for department in CANONICAL_DEPARTMENTS
    ]


@app.get("/catalog/cuts", response_class=HTMLResponse, include_in_schema=False)
def butcher_dashboard(limit: int = 300, all: int = 0, db: Session = Depends(get_db)):
    return render_butcher_dashboard(
        butcher_comparison(db, limit=min(max(limit, 1), 2000), use_llm=all == 0)
    )


@app.get("/catalog/cuts.json")
def butcher_json(limit: int = 300, all: int = 0, db: Session = Depends(get_db)):
    result = butcher_comparison(db, limit=min(max(limit, 1), 2000), use_llm=all == 0)
    groups = []
    for group in result["groups"]:
        groups.append(
            {
                "category": group.get("llm_category"),
                "form": group.get("form"),
                "label": group.get("label"),
                "conservation": group.get("conservation"),
                "sources": {
                    slug: {
                        "price_kg": float(info["price_kg"])
                        if info.get("price_kg") is not None
                        else None,
                        "sample": info.get("sample"),
                        "store": info.get("store"),
                    }
                    for slug, info in group["sources"].items()
                },
            }
        )
    return {
        "total_items": result["total_items"],
        "total_groups": result["total_groups"],
        "llm": result.get("llm"),
        "groups": groups,
    }


@app.get("/catalog/butcher-review", response_class=HTMLResponse, include_in_schema=False)
def butcher_review_page(
    db: Session = Depends(get_db),
    department: str = "Açougue",
    fila: str | None = None,
):
    """Revisão de classificação por departamento.

    Açougue usa a revisão determinística (parser de cortes + overlay LLM); os
    demais departamentos usam a revisão genérica da classificação LLM
    (categorias canônicas + amostras + rejeitados). Troque com o seletor.
    """
    queue = queue_snapshot(db, department, fila, base="/catalog/butcher-review")
    if department == "Açougue":
        rows = _views_get("review:Açougue", lambda: butcher_review(db), db)
        return render_butcher_review(rows, queue)
    rows = _views_get(
        f"review:{department}", lambda: department_review(db, department), db
    )
    return render_department_review_page(rows, queue)


@app.get("/catalog/butcher-review.json")
def butcher_review_json(db: Session = Depends(get_db)):
    """JSON payload behind the review screen (same shape as the exported file)."""
    return _views_get("review:Açougue", lambda: butcher_review(db), db)


@app.get("/catalog/dept-prices", response_class=HTMLResponse, include_in_schema=False)
def dept_prices_page(db: Session = Depends(get_db), department: str = "Mercearia"):
    """Comparativo de preços por unidade de um departamento (LLM-accepted)."""
    return render_dept_prices_page(dept_price_rows(db, department))


@app.get("/catalog/dept-prices.json")
def dept_prices_json(db: Session = Depends(get_db), department: str = "Mercearia"):
    return dept_price_rows(db, department)


@app.get("/catalog/produce-prices", response_class=HTMLResponse, include_in_schema=False)
def produce_prices_page(db: Session = Depends(get_db)):
    """Onde comprar cada produto de hortifrúti mais barato (R$/kg)."""
    return render_produce_prices_page(produce_price_rows(db, "Hortifruti"))


@app.get("/catalog/produce-prices.json")
def produce_prices_json(db: Session = Depends(get_db)):
    return produce_price_rows(db, "Hortifruti")


@app.get("/catalog/department-review", response_class=HTMLResponse, include_in_schema=False)
def department_review_page(
    db: Session = Depends(get_db),
    department: str = "Mercearia",
    fila: str | None = None,
):
    """Revisão da classificação de um departamento (não só Açougue)."""
    rows = _views_get(
        f"review:{department}", lambda: department_review(db, department), db
    )
    queue = queue_snapshot(db, department, fila, base="/catalog/department-review")
    return render_department_review_page(rows, queue)


@app.get("/catalog/department-review.json")
def department_review_json(db: Session = Depends(get_db), department: str = "Mercearia"):
    return _views_get(
        f"review:{department}", lambda: department_review(db, department), db
    )


@app.get("/catalog/categories", response_class=HTMLResponse, include_in_schema=False)
def categories_page(db: Session = Depends(get_db), department: str = "Açougue"):
    """Painel de edição das categorias canônicas de um departamento."""
    seed_categories(db, department=department)
    return render_categories_page(
        category_counts(db, department=department),
        department_seed(department),
        distinct_canonicals(db, department=department),
        department=department,
    )


@app.get("/catalog/categories.json")
def categories_json(db: Session = Depends(get_db), department: str = "Açougue"):
    seed_categories(db, department=department)
    return {
        "department": department,
        "base": list(department_seed(department)),
        "canonicals": distinct_canonicals(db, department=department),
        "labels": category_counts(db, department=department),
    }


@app.post("/catalog/categories")
def categories_update(updates: dict, db: Session = Depends(get_db), department: str = "Açougue"):
    """Salva os nomes canônicos de um departamento (updates: [{label, canonical}])."""
    seed_categories(db, department=department)
    payload = updates.get("updates") or []
    return set_canonicals(db, payload, department=department)


@app.get("/catalog/brands", response_class=HTMLResponse, include_in_schema=False)
def brands_page(db: Session = Depends(get_db), q: str = ""):
    """Dicionário de marcas: aprovar, bloquear ou criar apelido."""
    return render_brands_page(dictionary_page(db, q))


@app.post("/catalog/brands")
def brands_update(payload: dict, db: Session = Depends(get_db)):
    """Grava uma decisão ou aprova as marcas marcadas. Não refaz as versões canônicas."""
    try:
        if payload.get("action") == "approve_selected":
            return approve_selected(db, payload)
        return apply_brand_action(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/catalog/categories/normalize")
def categories_normalize(db: Session = Depends(get_db), department: str = "Açougue"):
    """Aplica a normalização automática dos nomes canônicos de um departamento."""
    seed_categories(db, department=department)
    result = normalize_all(db, department=department, commit=True)
    return {
        "labels": result["labels"],
        "changed": result["changed"],
        "canonicals_after": len(distinct_canonicals(db, department=department)),
    }


# --- Lista de compras ---------------------------------------------------------


@app.get("/api/shopping/catalog", include_in_schema=False)
def shopping_catalog(db: Session = Depends(get_db)):
    """Catálogo de produtos adicionáveis (JSON, cache por TTL).

    Buscado pelo navegador apenas quando o usuário usa a caixa "Adicionar
    itens"; nunca é embutido na página da lista.
    """
    return Response(catalog_search_index_json(db), media_type="application/json")


@app.get("/shopping-lists", response_class=HTMLResponse, include_in_schema=False)
def shopping_index(db: Session = Depends(get_db)):
    return render_index(shopping_store.list_lists(db))


@app.post("/shopping-lists", include_in_schema=False)
async def shopping_create(request: Request, db: Session = Depends(get_db)):
    import urllib.parse

    raw = (await request.body()).decode()
    form = urllib.parse.parse_qs(raw)
    name = (form.get("name") or ["Nova lista"])[0].strip()
    obj = shopping_store.create_list(db, name)
    return RedirectResponse(url=f"/shopping-lists/{obj.id}", status_code=303)


@app.post("/shopping-lists/{list_id}/delete", include_in_schema=False)
def shopping_delete(list_id: int, db: Session = Depends(get_db)):
    shopping_store.delete_list(db, list_id)
    return RedirectResponse(url="/shopping-lists", status_code=303)


@app.get("/shopping-lists/{list_id}", response_class=HTMLResponse, include_in_schema=False)
def shopping_builder(list_id: int, db: Session = Depends(get_db)):
    obj = shopping_store.get_list(db, list_id)
    if obj is None:
        raise HTTPException(404, "Lista não encontrada")
    items = shopping_store.items(db, obj.id)
    # Nunca recalcula o catálogo dentro da requisição: lista vazia não precisa
    # dele (a busca usa /api/shopping/catalog via fetch) e, com itens, usa o que
    # houver em cache (cache frio => página sai sem preços e o JS os completa
    # pelo mesmo endpoint da busca).
    catalog = catalog_search_index(db, block=False) if items else None
    return render_builder(
        obj.name,
        obj.id,
        catalog or {},
        items,
        catalog_pending=bool(items) and catalog is None,
    )


@app.post("/shopping-lists/{list_id}/items")
def shopping_add_item(list_id: int, payload: dict, db: Session = Depends(get_db)):
    obj = shopping_store.get_list(db, list_id)
    if obj is None:
        raise HTTPException(404, "Lista não encontrada")
    return shopping_store.add_item(
        db,
        list_id,
        department=str(payload.get("department") or "Açougue"),
        category=str(payload.get("category") or ""),
        form=str(payload.get("form") or ""),
        retailer=payload.get("retailer"),
        qty=payload.get("qty", 1),
    )


@app.post("/shopping-lists/items/{item_id}")
def shopping_update_item(item_id: int, payload: dict, db: Session = Depends(get_db)):
    updated = shopping_store.update_item(
        db,
        item_id,
        retailer=payload.get("retailer"),
        qty=payload.get("qty"),
        note=payload.get("note"),
    )
    if updated is None:
        raise HTTPException(404, "Item não encontrado")
    return updated


@app.post("/shopping-lists/items/{item_id}/unit")
def shopping_set_unit(item_id: int, payload: dict, db: Session = Depends(get_db)):
    """Troca a unidade de venda ('tipo': kg/unidade/…) de um item já na lista."""
    updated = shopping_store.switch_unit(
        db, item_id, str(payload.get("form") or "")
    )
    if updated is None:
        raise HTTPException(404, "Item não encontrado")
    return updated


@app.post("/shopping-lists/items/{item_id}/delete")
def shopping_remove_item(item_id: int, db: Session = Depends(get_db)):
    shopping_store.remove_item(db, item_id)
    return {"ok": True}


@app.post("/catalog/collections", status_code=202)
def request_all_catalog_collections():
    jobs = [
        {
            "job_id": enqueue_catalog_collection(retailer_slug),
            "retailer": retailer_slug,
        }
        for retailer_slug in CATALOG_COLLECTORS
    ]
    return {"jobs": jobs, "total": len(jobs)}


@app.post("/catalog/collections/{retailer_slug}", status_code=202)
def request_catalog_collection(retailer_slug: str):
    if retailer_slug not in CATALOG_COLLECTORS:
        raise HTTPException(404, "Supermercado não configurado para coleta")
    return {"job_id": enqueue_catalog_collection(retailer_slug), "retailer": retailer_slug}


@app.get("/catalog/collections/jobs/{job_id}")
def catalog_collection_status(job_id: str):
    job = catalog_collection_job(job_id)
    if job is None:
        raise HTTPException(404, "Atualização não encontrada")
    return job


@app.get("/catalog/collections/jobs")
def catalog_collection_history(limit: int = 20):
    return {"jobs": recent_catalog_collection_jobs(limit)}


def catalog_update_log_results(db: Session, executions_per_source: int = 10) -> list[dict]:
    rows = db.execute(
        select(CatalogRun, Retailer)
        .join(Retailer, Retailer.id == CatalogRun.retailer_id)
        .order_by(CatalogRun.collected_at.desc())
        .limit(300)
    ).all()
    runs_by_id = {str(run.id): run for run, _ in rows}
    groups = {
        slug: {
            "slug": slug,
            "name": name,
            "latest_product_count": 0,
            "latest_priced_product_count": 0,
            "latest_collected_at": None,
            "executions": [],
        }
        for slug, name in RETAILERS
    }
    represented_runs: set[str] = set()
    for job in recent_catalog_collection_jobs(100):
        slug = job.get("retailer")
        if slug not in groups:
            continue
        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        run_id = result.get("run_id")
        run = runs_by_id.get(run_id)
        if run_id:
            represented_runs.add(run_id)
        errors = list(job.get("warnings") or [])
        if job.get("error"):
            errors.append({"scope": "coleta", "error": job["error"]})
        groups[slug]["executions"].append(
            {
                "status": job.get("outcome") or str(job.get("status") or "").upper(),
                "occurred_at": job.get("ended_at")
                or job.get("started_at")
                or job.get("enqueued_at"),
                "product_count": run.product_count if run else None,
                "priced_product_count": run.priced_product_count if run else None,
                "errors": errors,
            }
        )

    for run, retailer in rows:
        group = groups.get(retailer.slug)
        if group is None:
            continue
        if group["latest_collected_at"] is None:
            group["latest_product_count"] = run.product_count
            group["latest_priced_product_count"] = run.priced_product_count
            group["latest_collected_at"] = run.collected_at
        if str(run.id) in represented_runs:
            continue
        context = run.source_context or {}
        group["executions"].append(
            {
                "status": run.status.value,
                "occurred_at": run.collected_at,
                "product_count": run.product_count,
                "priced_product_count": run.priced_product_count,
                "errors": context.get("collection_errors") or [],
            }
        )

    for group in groups.values():
        for execution in group["executions"]:
            occurred_at = execution["occurred_at"]
            if isinstance(occurred_at, str):
                execution["occurred_at"] = datetime.fromisoformat(occurred_at)
        group["executions"].sort(
            key=lambda execution: execution["occurred_at"] or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )
        group["executions"] = group["executions"][:executions_per_source]
    return list(groups.values())


@app.get("/catalog/updates", response_class=HTMLResponse, include_in_schema=False)
def catalog_update_dashboard(db: Session = Depends(get_db)):
    return render_update_dashboard(catalog_update_log_results(db), coverage_snapshot(db))


def _iter_catalog_csv(
    *, product: str | None, retailer: str | None, department: str | None,
    direction: str, minimum_percent: float, view: str, fresh_hours: int = 0,
):
    """Yield the filtered price rows in batches, straight from the read model."""
    from app.db.session import SessionLocal

    with SessionLocal() as db:
        yield "\ufeff"
        yield catalog_csv_header(view)
        offset = 0
        batch = 2000
        while True:
            _, page_rows = v2_price_page(
                db,
                product=product,
                retailer=retailer,
                department=department,
                direction=direction,
                minimum_percent=minimum_percent,
                view=view,
                fresh_hours=fresh_hours or None,
                limit=batch,
                offset=offset,
                with_total=False,
            )
            if not page_rows:
                break
            yield catalog_csv_rows(page_rows, view)
            offset += batch
            if len(page_rows) < batch:
                break


@app.get("/catalog/export.csv", include_in_schema=False)
def catalog_export_csv(
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    direction: str = "all",
    minimum_percent: float = 0,
    view: str = "all",
    fresh: int = 0,
):
    if view not in {"all", "offers", "changes"}:
        raise HTTPException(400, "view must be all, offers or changes")
    filename = {
        "all": "precos.csv",
        "offers": "precos-ofertas.csv",
        "changes": "precos-variacoes.csv",
    }[view]
    return StreamingResponse(
        _iter_catalog_csv(
            product=product,
            retailer=retailer,
            department=department,
            direction=direction,
            minimum_percent=minimum_percent,
            view=view,
            fresh_hours=fresh,
        ),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/catalog", response_class=HTMLResponse, include_in_schema=False)
def catalog_dashboard(
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    direction: str = "all",
    minimum_percent: float = 0,
    view: str = "all",
    fresh: int = 24,
    page: int = 1,
    db: Session = Depends(get_db),
):
    if view not in {"all", "offers", "changes"}:
        raise HTTPException(400, "view must be all, offers or changes")
    if fresh not in {0, 12, 24, 48, 72, 168}:
        fresh = 24
    page_size = 100
    # Leitura = uma tabela indexada (read model). Filtro, contagem, ordenação e
    # paginação acontecem no Postgres; Python formata apenas a página visível.
    total_results = v2_price_result_count(
        db,
        product=product,
        retailer=retailer,
        department=department,
        direction=direction,
        minimum_percent=minimum_percent,
        view=view,
        fresh_hours=fresh or None,
    )
    total_pages = max(1, (total_results + page_size - 1) // page_size)
    page = min(max(page, 1), total_pages)
    _, page_results = v2_price_page(
        db,
        product=product,
        retailer=retailer,
        department=department,
        direction=direction,
        minimum_percent=minimum_percent,
        view=view,
        fresh_hours=fresh or None,
        limit=page_size,
        offset=(page - 1) * page_size,
        with_total=False,
    )
    # latest_runs muda só a cada coleta: memoriza por geração em vez de refazer
    # a janela sobre collection_runs em toda requisição (80-700 ms na VM).
    latest_runs = _views_get("v2latest_runs", lambda: v2_latest_runs(db), db)
    return render_catalog_dashboard(
        results=page_results,
        product=product,
        retailer=retailer,
        department=department,
        direction=direction,
        minimum_percent=minimum_percent,
        view=view,
        fresh_hours=fresh,
        total_results=total_results,
        page=page,
        page_size=page_size,
        latest_runs=latest_runs,
    )


@app.get("/canonical", response_class=HTMLResponse, include_in_schema=False)
def canonical_list(
    product: str | None = None,
    department: str | None = None,
    covered: int = 0,
    min_retailers: int = 1,
    page: int = 1,
    size: int = 50,
    db: Session = Depends(get_db),
):
    page_size = min(max(size, 10), 200)
    min_ret = max(min_retailers, 1)
    total, results = v2_canonical_products(
        db,
        product=product,
        department=department,
        only_covered=covered == 1,
        min_retailers=min_ret,
        limit=page_size,
        offset=(max(page, 1) - 1) * page_size,
    )
    stats = _views_get("canonical_stats", lambda: v2_canonical_stats(db), db)
    total_pages = max(1, ((total or 0) + page_size - 1) // page_size)
    return render_canonical_list(
        stats=stats,
        results=results,
        total_results=total or 0,
        page=min(max(page, 1), total_pages),
        page_size=page_size,
        product=product,
        department=department,
        only_covered=covered == 1,
        min_retailers=min_ret,
    )


@app.get("/canonical/coverage", response_class=HTMLResponse, include_in_schema=False)
def canonical_coverage_page(
    retailer: str | None = None,
    department: str | None = None,
    reason: str = "all",
    q: str | None = None,
    page: int = 1,
    size: int = 25,
    db: Session = Depends(get_db),
):
    valid_reasons = {code for code, _ in ORPHAN_REASONS}
    chosen_reason = reason if reason in valid_reasons else "all"
    page_size = min(max(size, 10), 60)
    scoreboard = _views_get(
        "coverage_scoreboard", lambda: canonical_coverage_scoreboard(db), db
    )
    orphans = canonical_orphan_products(
        db,
        retailer=retailer or None,
        department=department or None,
        reason=chosen_reason,
        query=q or None,
        page=max(page, 1),
        page_size=page_size,
    )
    return render_coverage_page(
        scoreboard=scoreboard,
        orphans=orphans,
        retailer=retailer or None,
        department=department or None,
        reason=chosen_reason,
        query=q or None,
        reasons=ORPHAN_REASONS,
    )


@app.get("/canonical/api/coverage")
def canonical_api_coverage(
    retailer: str | None = None,
    department: str | None = None,
    reason: str = "all",
    q: str | None = None,
    page: int = 1,
    size: int = 25,
    db: Session = Depends(get_db),
):
    scoreboard = _views_get(
        "coverage_scoreboard", lambda: canonical_coverage_scoreboard(db), db
    )
    orphans = canonical_orphan_products(
        db,
        retailer=retailer or None,
        department=department or None,
        reason=reason,
        query=q or None,
        page=max(page, 1),
        page_size=min(max(size, 1), 60),
    )
    return {"scoreboard": scoreboard, "orphans": orphans}


@app.get("/canonical/api/coverage/targets")
def canonical_api_coverage_targets(
    q: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    exclude_identity_key: str | None = None,
    limit: int = 15,
    db: Session = Depends(get_db),
):
    return {
        "targets": canonical_search_link_targets(
            db,
            query=q or None,
            retailer=retailer or None,
            department=department or None,
            exclude_identity_key=exclude_identity_key or None,
            limit=min(max(limit, 1), 50),
        )
    }


@app.get("/canonical/api/products/pick")
def canonical_api_pick_source_products(
    q: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    limit: int = 15,
    db: Session = Depends(get_db),
):
    return {
        "products": canonical_search_source_products(
            db,
            query=q or None,
            retailer=retailer or None,
            department=department or None,
            limit=min(max(limit, 1), 40),
        )
    }


@app.get("/canonical/overrides", response_class=HTMLResponse, include_in_schema=False)
def canonical_overrides_page(
    kind: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
):
    rows = canonical_list_overrides(db, override_kind=kind, query=q)
    return render_overrides_page(rows, kind_filter=kind, query=q, retailers=RETAILERS)


@app.get("/canonical/api/overrides")
def canonical_api_list_overrides(
    kind: str | None = None,
    q: str | None = None,
    include_inactive: int = 0,
    limit: int = 200,
    db: Session = Depends(get_db),
):
    return {
        "overrides": canonical_list_overrides(
            db,
            override_kind=kind,
            query=q,
            include_inactive=include_inactive == 1,
            limit=min(max(limit, 1), 500),
        )
    }


@app.post("/canonical/api/overrides")
def canonical_api_upsert_override(payload: dict, db: Session = Depends(get_db)):
    try:
        result = canonical_upsert_override(db, payload)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    with _VIEWS_LOCK:
        _VIEWS_CACHE.pop("canonical_stats", None)
        _VIEWS_CACHE.pop("coverage_scoreboard", None)
    return result


@app.post("/canonical/api/overrides/batch")
def canonical_api_upsert_overrides_batch(payload: dict, db: Session = Depends(get_db)):
    items = payload.get("items")
    try:
        result = canonical_upsert_overrides_batch(db, items if isinstance(items, list) else [])
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    with _VIEWS_LOCK:
        _VIEWS_CACHE.pop("canonical_stats", None)
        _VIEWS_CACHE.pop("coverage_scoreboard", None)
    return result


@app.post("/canonical/api/overrides/pair")
def canonical_api_link_isolated_pair(payload: dict, db: Session = Depends(get_db)):
    try:
        result = canonical_link_isolated_pair(
            db,
            orphan_source_product_id=payload.get("orphan_source_product_id"),
            target_source_product_id=payload.get("target_source_product_id"),
            target_name=payload.get("target_name"),
            target_department=payload.get("target_department"),
            note=payload.get("note"),
        )
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    with _VIEWS_LOCK:
        _VIEWS_CACHE.pop("canonical_stats", None)
        _VIEWS_CACHE.pop("coverage_scoreboard", None)
    return result


@app.delete("/canonical/api/overrides/{override_id}")
def canonical_api_revoke_override(override_id: int, db: Session = Depends(get_db)):
    result = canonical_revoke_override(db, override_id)
    if result is None:
        raise HTTPException(404, detail="override não encontrado")
    with _VIEWS_LOCK:
        _VIEWS_CACHE.pop("canonical_stats", None)
        _VIEWS_CACHE.pop("coverage_scoreboard", None)
    return result


@app.get("/canonical/api/products")
def canonical_api_products(
    product: str | None = None,
    department: str | None = None,
    covered: int = 0,
    min_retailers: int = 1,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    total, results = v2_canonical_products(
        db,
        product=product,
        department=department,
        only_covered=covered == 1,
        min_retailers=max(min_retailers, 1),
        limit=min(max(limit, 1), 500),
        offset=max(offset, 0),
    )
    return {"total": total, "results": results}


@app.get("/canonical/api/product/{identity_key}")
def canonical_api_product(identity_key: str, db: Session = Depends(get_db)):
    return v2_canonical_offers(db, identity_key)


@app.get("/canonical/api/stats")
def canonical_stats_api(db: Session = Depends(get_db)):
    return v2_canonical_stats(db)


@app.get("/canonical/{identity_key}", response_class=HTMLResponse, include_in_schema=False)
def canonical_detail(
    identity_key: str,
    all_stores: int = 0,
    db: Session = Depends(get_db),
):
    data = v2_canonical_offers(db, identity_key)
    if not data["offers"]:
        raise HTTPException(404, "canonical product not found")
    return render_canonical_detail(data, show_all_stores=all_stores == 1)


@app.get("/concepts", response_class=HTMLResponse, include_in_schema=False)
def concepts_list_page(
    q: str | None = None,
    department: str | None = None,
    unit: str | None = None,
    min_retailers: int = 1,
    page: int = 1,
    size: int = 50,
    db: Session = Depends(get_db),
):
    page_size = min(max(size, 10), 200)
    min_ret = max(min_retailers, 1)
    total, results = v2_canonical_concepts(
        db,
        query=q,
        department=department,
        unit=unit or None,
        min_retailers=min_ret,
        limit=page_size,
        offset=(max(page, 1) - 1) * page_size,
    )
    stats = v2_canonical_concepts_stats(db)
    total_pages = max(1, ((total or 0) + page_size - 1) // page_size)
    return render_concepts_list(
        stats=stats,
        results=results,
        total_results=total or 0,
        page=min(max(page, 1), total_pages),
        page_size=page_size,
        query=q,
        department=department,
        unit=unit or None,
        min_retailers=min_ret,
    )


@app.get("/concepts/api/list")
def concepts_api_list(
    q: str | None = None,
    department: str | None = None,
    unit: str | None = None,
    min_retailers: int = 1,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    total, results = v2_canonical_concepts(
        db,
        query=q,
        department=department,
        unit=unit or None,
        min_retailers=max(min_retailers, 1),
        limit=min(max(limit, 1), 500),
        offset=max(offset, 0),
    )
    return {"total": total, "results": results}


@app.get("/concepts/api/{concept_key}")
def concepts_api_detail(
    concept_key: str,
    unit: str | None = None,
    limit: int = 200,
    db: Session = Depends(get_db),
):
    return v2_canonical_concept_offers(
        db, concept_key, unit=unit or None, limit=min(max(limit, 1), 500)
    )


@app.get("/concepts/{concept_key}", response_class=HTMLResponse, include_in_schema=False)
def concept_detail_page(
    concept_key: str,
    unit: str | None = None,
    all_stores: int = 0,
    db: Session = Depends(get_db),
):
    data = v2_canonical_concept_offers(db, concept_key, unit=unit or None)
    if not data["offers"]:
        raise HTTPException(404, "concept not found")
    return render_concept_detail(data, show_all_stores=all_stores == 1)


@app.get("/catalog/legacy", response_class=HTMLResponse, include_in_schema=False)
def legacy_catalog_dashboard(
    product: str | None = None,
    retailer: str | None = None,
    department: str | None = None,
    direction: str = "all",
    minimum_percent: float = 0,
    db: Session = Depends(get_db),
):
    results = catalog_price_change_results(
        db,
        product=product,
        retailer=retailer,
        department=department,
        direction=direction,
        minimum_percent=minimum_percent,
        limit=500,
    )
    rows = []
    for result in results:
        percent = result["change_percent"]
        css_class = "up" if percent > 0 else "down" if percent < 0 else "same"
        arrow = "▲" if percent > 0 else "▼" if percent < 0 else "—"
        store_name = result["store"] or "Todas as lojas"
        condition = result["price_condition"]
        condition_type = result["price_condition_type"]
        rows.append(
            f'<tr data-product="{escape(result["product"].casefold())}" '
            f'data-retailer="{escape(result["retailer"].casefold())}" '
            f'data-department="{escape(result["department"].casefold())}" '
            f'data-store="{escape(store_name.casefold())}" '
            f'data-previous="{result["previous_price"]}" '
            f'data-current="{result["current_price"]}" '
            f'data-change="{percent}" data-condition="{condition_type}" '
            f'data-observed="{result["observed_at"].isoformat()}">'
            f"<td>{escape(result['product'])}</td>"
            f"<td>{escape(result['department'])}</td>"
            f"<td>{escape(result['retailer'])}</td>"
            f"<td>{escape(store_name)}</td>"
            f"<td>R$ {result['previous_price']:.2f}</td>"
            f"<td>R$ {result['current_price']:.2f}</td>"
            f"<td>{escape(condition)}</td>"
            f'<td class="{css_class}">{arrow} {percent:+.2f}%</td>'
            f"<td>{to_local(result['observed_at']).strftime('%d/%m/%Y %H:%M')}</td>"
            "</tr>"
        )
    empty = '<tr><td colspan="9">Nenhuma alteração de preço na coleta mais recente.</td></tr>'
    department_options = "".join(
        f'<option value="{escape(value)}" {"selected" if department == value else ""}>{escape(value)}</option>'
        for value in CANONICAL_DEPARTMENTS
    )
    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Variações de preço</title><style>
body{{font-family:system-ui,sans-serif;margin:0;background:#f5f6f8;color:#17202a}}
main{{max-width:1400px;margin:40px auto;padding:0 20px}}h1{{margin-bottom:8px}}
form{{display:flex;gap:8px;flex-wrap:wrap;margin:24px 0}}input,select{{padding:12px;border:1px solid #ccd1d7;border-radius:8px}}
input[name=product]{{flex:1;min-width:240px}}button{{padding:12px 18px;border:0;border-radius:8px;background:#176b47;color:white;cursor:pointer}}
.table{{overflow:auto;background:white;border-radius:12px;box-shadow:0 2px 12px #0000000d}}
table{{width:100%;border-collapse:collapse}}th,td{{padding:14px;text-align:left;border-bottom:1px solid #edf0f2}}
th{{background:#eef7f2;white-space:nowrap}}th.sortable{{cursor:pointer;user-select:none}}th.sortable:hover{{background:#dcefe5}}
.sort-indicator{{font-size:12px;color:#176b47;margin-left:5px}}.condition{{min-width:190px}}
.up{{color:#b42318;font-weight:700}}.down{{color:#067647;font-weight:700}}small{{color:#607080}}
</style></head><body><main><h1>Variações de preço</h1>
<small>Comparação entre a coleta atual e a imediatamente anterior do mesmo produto e da mesma loja. Todo o histórico permanece armazenado.</small>
<form><input name="product" value="{escape(product or "")}" placeholder="Buscar produto">
<select name="department"><option value="">Todos os departamentos</option>{department_options}</select>
<select name="retailer"><option value="">Todos os supermercados</option>
<option value="arena-atacado" {"selected" if retailer == "arena-atacado" else ""}>Arena Atacado</option>
<option value="goodbom" {"selected" if retailer == "goodbom" else ""}>GoodBom</option>
<option value="atacadao" {"selected" if retailer == "atacadao" else ""}>Atacadão</option>
<option value="savegnago" {"selected" if retailer == "savegnago" else ""}>Savegnago</option>
<option value="davitta" {"selected" if retailer == "davitta" else ""}>Davitta</option>
<option value="assai" {"selected" if retailer == "assai" else ""}>Assaí</option>
<option value="tenda" {"selected" if retailer == "tenda" else ""}>Tenda Atacado</option>
<option value="sao-vicente" {"selected" if retailer == "sao-vicente" else ""}>São Vicente</option>
<option value="max-atacadista" {"selected" if retailer == "max-atacadista" else ""}>Max Atacadista</option></select>
<select name="direction"><option value="all">Todas as variações</option>
<option value="up" {"selected" if direction == "up" else ""}>Aumentos</option>
<option value="down" {"selected" if direction == "down" else ""}>Reduções</option></select>
<input name="minimum_percent" type="number" min="0" step="0.1" value="{minimum_percent}" title="Variação mínima em %">
<button>Filtrar</button></form>
<small>Clique nos títulos para ordenar. Novos cliques em outras colunas acumulam prioridades.</small>
<div class="table"><table id="catalog-table"><thead><tr>
<th class="sortable" data-key="product">Produto</th><th class="sortable" data-key="department">Departamento</th><th class="sortable" data-key="retailer">Supermercado</th>
<th class="sortable" data-key="store">Loja</th><th class="sortable" data-key="previous">Anterior</th>
<th class="sortable" data-key="current">Atual</th><th class="sortable condition" data-key="condition">Condição do preço</th>
<th class="sortable" data-key="change">Variação</th><th class="sortable" data-key="observed">Coleta</th></tr></thead>
<tbody>{"".join(rows) or empty}</tbody></table></div>
<script>
const table = document.getElementById('catalog-table');
const sorting = [];
const numeric = new Set(['previous', 'current', 'change']);
for (const header of table.querySelectorAll('th.sortable')) {{
  header.addEventListener('click', () => {{
    const key = header.dataset.key;
    const existing = sorting.find(item => item.key === key);
    if (!existing) sorting.push({{key, direction: 'asc'}});
    else if (existing.direction === 'asc') existing.direction = 'desc';
    else sorting.splice(sorting.indexOf(existing), 1);
    const rows = [...table.tBodies[0].querySelectorAll('tr[data-product]')];
    rows.sort((left, right) => {{
      for (const item of sorting) {{
        let a = left.dataset[item.key] || '';
        let b = right.dataset[item.key] || '';
        if (numeric.has(item.key)) {{ a = Number(a); b = Number(b); }}
        const comparison = typeof a === 'number' ? a - b : a.localeCompare(b, 'pt-BR');
        if (comparison) return item.direction === 'asc' ? comparison : -comparison;
      }}
      return 0;
    }});
    rows.forEach(row => table.tBodies[0].appendChild(row));
    table.querySelectorAll('th.sortable').forEach(item => {{
      const sort = sorting.find(value => value.key === item.dataset.key);
      const old = item.querySelector('.sort-indicator');
      if (old) old.remove();
      item.removeAttribute('aria-sort');
      if (sort) {{
        item.setAttribute('aria-sort', sort.direction === 'asc' ? 'ascending' : 'descending');
        const marker = document.createElement('span');
        marker.className = 'sort-indicator';
        marker.textContent = `${{sorting.indexOf(sort) + 1}}${{sort.direction === 'asc' ? '▲' : '▼'}}`;
        item.appendChild(marker);
      }}
    }});
  }});
}}
</script></main></body></html>"""


@app.get("/pages/{page_id}/image", include_in_schema=False)
def page_image(page_id: str, db: Session = Depends(get_db)):
    page = item_or_404(db.get(FlyerPage, page_id), "Page")
    path = Path(page.local_path).resolve()
    storage = get_settings().flyer_storage_path.resolve()
    if not path.is_relative_to(storage) or not path.is_file():
        raise HTTPException(404, "Page image not found")
    return FileResponse(path, media_type=page.mime_type, filename=path.name)


@app.get("/health")
async def health(db: Session = Depends(get_db)):
    database = redis = False
    try:
        db.execute(text("SELECT 1"))
        database = True
    except Exception:
        pass
    try:
        redis = Redis.from_url(get_settings().redis_url).ping()
    except Exception:
        pass
    ollama = await OllamaVisionClient().health()
    return {"application": True, "database": database, "redis": redis, "ollama": ollama}


@app.get("/retailers")
def retailers(db: Session = Depends(get_db)):
    return db.scalars(select(Retailer).order_by(Retailer.name)).all()


@app.get("/stores")
def stores(city: str | None = None, db: Session = Depends(get_db)):
    query = select(Store)
    if city:
        query = query.where(Store.city.ilike(f"%{city}%"))
    return db.scalars(query.order_by(Store.name)).all()


@app.get("/stores/{store_id}")
def store(store_id: str, db: Session = Depends(get_db)):
    return item_or_404(db.get(Store, store_id), "Store")


@app.get("/flyers")
def flyers(
    store: str | None = None,
    status: str | None = None,
    valid_at: str | None = None,
    db: Session = Depends(get_db),
):
    query = select(Flyer)
    if store:
        query = query.where(Flyer.store_id == store)
    if status:
        query = query.where(Flyer.status == status)
    if valid_at:
        query = query.where(Flyer.valid_until >= valid_at)
    return db.scalars(query.order_by(Flyer.created_at.desc())).all()


@app.get("/flyers/{flyer_id}")
def flyer(flyer_id: str, db: Session = Depends(get_db)):
    return item_or_404(db.get(Flyer, flyer_id), "Flyer")


@app.get("/offers")
def offers(
    flyer_id: str | None = None,
    product: str | None = None,
    brand: str | None = None,
    department: str | None = None,
    db: Session = Depends(get_db),
):
    return offer_results(
        db,
        product=product,
        flyer_id=flyer_id,
        brand=brand,
        department=department,
    )


@app.get("/offers/{offer_id}")
def offer(offer_id: str, db: Session = Depends(get_db)):
    item = item_or_404(db.get(ProductOffer, offer_id), "Offer")
    packages = db.scalars(select(OfferPackage).where(OfferPackage.offer_id == item.id)).all()
    prices = db.scalars(select(OfferPrice).where(OfferPrice.offer_id == item.id)).all()
    return {
        "offer": item,
        "packages": packages,
        "prices": prices,
    }


@app.get("/runs/discovery")
def discovery_runs(db: Session = Depends(get_db)):
    return db.scalars(select(DiscoveryRun).order_by(DiscoveryRun.started_at.desc())).all()


@app.get("/runs/extraction")
def extraction_runs(db: Session = Depends(get_db)):
    return db.scalars(select(ExtractionRun).order_by(ExtractionRun.started_at.desc())).all()


@app.post("/sources/{source_id}/discover", status_code=202)
def discover(source_id: str, db: Session = Depends(get_db)):
    item_or_404(db.get(FlyerSource, source_id), "Source")
    return {"job_id": enqueue_discovery(source_id)}


@app.post("/flyers/{flyer_id}/extract", status_code=202)
def extract(flyer_id: str, db: Session = Depends(get_db)):
    item_or_404(db.get(Flyer, flyer_id), "Flyer")
    return {
        "job_id": get_queue()
        .enqueue("app.jobs.tasks.run_extraction", flyer_id, job_timeout="15m")
        .id
    }


@app.post("/flyers/{flyer_id}/reprocess", status_code=202)
def reprocess(flyer_id: str, strategy: str | None = None, db: Session = Depends(get_db)):
    item_or_404(db.get(Flyer, flyer_id), "Flyer")
    return {
        "job_id": get_queue()
        .enqueue("app.jobs.tasks.run_extraction", flyer_id, True, strategy, job_timeout="15m")
        .id
    }
