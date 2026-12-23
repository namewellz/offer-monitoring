"""Shopping-builder catalog: pickable price lines across all departments.

Combines:
- Açougue lines from the butcher comparison (sale-forms: Peça/Kg, Cubos, ...);
- every other department from a single per-unit pass (R$/kg, R$/L or R$/un).

Each line: {department, category, form (sale-form or unit), label, unit,
sources: {slug: {price, store, sample}}}. The builder search/add works over all
lines so a shopping list can include any classified product.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select

from app.catalog.v2.read import current_listings, is_price_fresh
from app.stores import CURRENT_FILTER
from app.db.models_v2 import LlmCategoryLabel, LlmClassification
from app.enrichment.butcher import butcher_comparison
from app.enrichment.canonical_name import _fold, canonical_name
from app.enrichment.produce import normalize_produce
from app.enrichment.units import (
    PACKAGE_CATEGORIES,
    WHOLE_EMBALAGEM_DEPARTMENTS,
    parse_package_quantity,
    parse_quantity,
)

_IDX = {"cents": 2, "confirmed": 5, "pid": 7, "raw": 9, "brand": 10, "raw_categories": 12, "retailer": 14, "store": 15}
_FAMILY_BASE = {
    "mass": "kg",
    "vol": "L",
    "units": "un",
    "package": "pacote",
    "embalagem": "embalagem",
}

log = logging.getLogger(__name__)

# Cache por chave de filtro de loja (um ``?rede=`` não despeja o padrão). Cada
# entrada: {"ts", "lines", "index", "index_json"}.
_CACHE: dict[str, dict[str, Any]] = {}
_MAX_ENTRIES = 16
_TTL = 300
# Single-flight: só um recálculo por vez; os demais servem o dado antigo (ou
# esperam, se ainda não existe nada para o filtro) em vez de recalcular junto.
_LOCK = threading.Lock()
_REFRESHING: set[str] = set()
_STATE_LOCK = threading.Lock()

Rows = Sequence[tuple[Any, ...]]


def _iso(value: Any) -> str | None:
    """Data da coleta em ISO (o índice é serializado em JSON para o browser)."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    try:
        return value.isoformat()
    except AttributeError:
        return None


def _identity_from(canonical: Any, raw: str, fallback: str) -> tuple[str, bool, bool]:
    is_package = (
        canonical.generic in PACKAGE_CATEGORIES or canonical.specific in PACKAGE_CATEGORIES
    )
    if canonical.class_name is None:
        return (fallback or canonical.specific or raw).strip(), is_package, False
    if canonical.brand_relevant and not canonical.brand:
        # marca não reconhecida: não inventar; mantém a classe (+ tamanho).
        if canonical.size:
            return f"{canonical.generic} {canonical.size}", is_package, True
        return canonical.generic, is_package, True
    return (canonical.specific or canonical.generic).strip(), is_package, True


def _generic_identity(
    raw: str,
    dept: str,
    fallback: str,
    brand: str | None = None,
    categories: list[str] | None = None,
) -> tuple[str, bool, bool]:
    """Deterministic canonical identity for one generic-department product.

    Returns ``(identity, is_package, canonical)`` where ``canonical`` is True
    when the deterministic normalizer produced the identity (vs the LLM
    fallback). ``identity`` is the specific canonical (brand + size when the
    class is brand-relevant, e.g. "Cerveja Heineken 350ml", "Pão de Forma
    Pullman 500g") so the same branded item is compared across retailers. The
    product's own brand (when the source provides it) is always used; when the
    raw name/categories don't carry the class, the LLM canonical line is tried
    as a second source of class+brand before giving up.
    """
    canonical = canonical_name(raw, brand=brand, department=dept, categories=categories)
    identity, is_package, deterministic = _identity_from(canonical, raw, fallback)
    if not deterministic and fallback:
        second = canonical_name(fallback, brand=brand, department=dept, categories=categories)
        if second.class_name is not None:
            identity2, package2, det2 = _identity_from(second, raw, fallback)
            if det2:
                return identity2, package2 or is_package, True
    return identity, is_package, deterministic


def _as_dict_sources(group: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for slug, info in (group.get("sources") or {}).items():
        price = info.get("price_kg") if isinstance(info, dict) else info
        if price is None:
            continue
        out[slug] = {
            "price": float(price),
            "store": info.get("store") if isinstance(info, dict) else None,
            "sample": info.get("sample") if isinstance(info, dict) else None,
            "confirmed": _iso(info.get("confirmed")) if isinstance(info, dict) else None,
        }
    return out


def _butcher_lines(db: Any, rows: Rows | None = None) -> list[dict[str, Any]]:
    lines = []
    payload = butcher_comparison(
        db, limit=4000, use_llm=True, rows=rows, release=rows is not None
    )
    for group in payload["groups"]:
        sources = _as_dict_sources(group)
        if not sources:
            continue
        form = group["form"]
        lines.append(
            {
                "department": "Açougue",
                "category": group["category"],
                "form": form,
                "label": group.get("label") or form,
                "unit": "kg",
                "sources": sources,
            }
        )
    return lines


def _generic_lines(
    db: Any,
    rows: Rows | None = None,
    *,
    exclude_butcher: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Per-unit price lines for every department (plus Açougue items skipped by meat parser)."""
    excluded_depts = ("Hortifruti",) if exclude_butcher is not None else ("Açougue", "Hortifruti")
    accepts = db.execute(
        select(
            LlmClassification.source_product_id,
            LlmClassification.department,
            LlmClassification.line_key,
        ).where(
            LlmClassification.decision == "accept",
            LlmClassification.department.notin_(excluded_depts),
        )
    ).all()
    overrides = {
        (dept, label): canonical
        for dept, label, canonical in db.execute(
            select(
                LlmCategoryLabel.department,
                LlmCategoryLabel.label,
                LlmCategoryLabel.canonical,
            )
        ).all()
    }
    pid_info: dict[int, tuple[str, str]] = {}
    for pid, dept, label in accepts:
        canon = overrides.get((dept, label), label)
        if dept == "Açougue" and exclude_butcher and _fold(canon) in exclude_butcher:
            continue
        pid_info[int(pid)] = (dept, canon)
    pids = set(pid_info)
    if rows is not None:
        db.rollback()  # sessão própria do refresh: não segura transação no laço
    if not pids:
        return []

    listings: dict[int, list[tuple[Any, ...]]] = defaultdict(list)
    for row in (rows if rows is not None else current_listings(db, release=True)):
        pid = row[_IDX["pid"]]
        if pid not in pids:
            continue
        cents = row[_IDX["cents"]]
        if cents is None or cents <= 0:
            continue
        if not is_price_fresh(row[_IDX["confirmed"]]):
            continue
        listings[pid].append(
            (
                row[_IDX["retailer"]],
                row[_IDX["store"]],
                cents / 100.0,
                row[_IDX["raw"]] or "",
                row[_IDX["brand"]] or None,
                row[_IDX["raw_categories"]] or [],
                row[_IDX["confirmed"]],
            )
        )

    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    displays: dict[tuple[str, str, str], tuple[str, bool]] = {}
    for pid, listing_list in listings.items():
        dept, llm_canonical = pid_info[pid]
        brand_rep = listing_list[0][4]
        categories_rep = listing_list[0][5]
        identity, is_package, deterministic = _generic_identity(
            listing_list[0][3], dept, llm_canonical, brand_rep, categories_rep
        )
        per_retailer: dict[tuple[str, str], dict[str, Any]] = {}
        whole = dept in WHOLE_EMBALAGEM_DEPARTMENTS
        for retailer, store, price, raw, _brand, _categories, confirmed in listing_list:
            if whole:
                # convenção: preço da embalagem anunciada (nunca R$/kg ou R$/L)
                key = (retailer, "embalagem")
                per = price
            else:
                unit = (
                    parse_package_quantity(raw)
                    if is_package
                    else parse_quantity(raw)
                )
                if unit is None or unit.amount_base <= 0:
                    continue
                key = (retailer, unit.family)
                per = price / unit.amount_base
            current = per_retailer.get(key)
            if current is None or per < current["price"]:
                per_retailer[key] = {
                    "price": per,
                    "store": store,
                    "sample": raw,
                    "confirmed": confirmed,
                }
        for (retailer, family), info in per_retailer.items():
            fkey = (dept, _fold(identity), family)
            group = groups.setdefault(
                fkey,
                {
                    "products": set(),
                    "sources": {},
                },
            )
            group["products"].add(pid)
            previous = displays.get(fkey)
            if previous is None:
                displays[fkey] = (identity, deterministic)
            elif deterministic and not previous[1]:
                # prefere a identidade determinística (caixa/acentos limpos)
                displays[fkey] = (identity, deterministic)
            acc = group["sources"].setdefault(
                retailer, {"price": None, "store": None, "sample": None, "confirmed": None}
            )
            if acc["price"] is None or info["price"] < acc["price"]:
                acc["price"] = info["price"]
                acc["store"] = info["store"]
                acc["sample"] = info["sample"]
                acc["confirmed"] = info.get("confirmed")

    lines = []
    for (dept, _folded, family), group in groups.items():
        display = displays.get((dept, _folded, family), (None, False))[0] or _folded
        sources = {
            slug: info for slug, info in group["sources"].items() if info["price"] is not None
        }
        if not sources:
            continue
        unit = _FAMILY_BASE[family]
        lines.append(
            {
                "department": dept,
                "category": display,
                "form": unit,  # form = unit for generic departments
                "label": unit,
                "unit": unit,
                "sources": sources,
            }
        )
    return lines


def _group_produce(
    entries: list[tuple[int, float, str, str, str, Any]],
    canonical: dict[int, str],
) -> list[dict[str, Any]]:
    """Group Hortifrúti listings into pickable lines (pure, DB-free).

    Each listing entry is (pid, price, raw, retailer, store). Product rows are
    keyed by the canonical produce identity ("Maçã Fuji") when the raw name is
    recognized by the produce normalizer; unrecognized products fall back to
    the classification canonical category (ex.: "Ovo de Granja"). Lines keep
    the sale-unit family (kg / L / un) as the ``form`` so the same product can
    be offered both per kg and per unidade.
    """
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for pid, price, raw, retailer, store, confirmed in entries:
        prod = normalize_produce(raw)
        name = prod.product if prod is not None else canonical.get(pid)
        if not name:
            continue
        if name in PACKAGE_CATEGORIES:
            # vendido por pacote/bandeja: compara-se o preço do pacote inteiro
            unit = parse_package_quantity(raw)
        else:
            unit = parse_quantity(raw)
        if unit is None or unit.amount_base <= 0:
            continue
        per = price / unit.amount_base
        gkey = (name, unit.family)
        group = groups.setdefault(gkey, {"products": set(), "sources": {}})
        group["products"].add(pid)
        acc = group["sources"].setdefault(
            retailer, {"price": None, "store": None, "sample": None, "confirmed": None}
        )
        if acc["price"] is None or per < acc["price"]:
            acc["price"] = per
            acc["store"] = store
            acc["sample"] = raw
            acc["confirmed"] = confirmed

    order = {"mass": 0, "vol": 1, "units": 2, "package": 3}
    lines = []
    for (name, family), group in groups.items():
        sources = {
            slug: info for slug, info in group["sources"].items() if info["price"] is not None
        }
        if not sources:
            continue
        unit = _FAMILY_BASE[family]
        lines.append(
            {
                "department": "Hortifruti",
                "category": name,
                "form": unit,  # form = sale-unit family (kg / L / un)
                "label": unit,
                "unit": unit,
                "sources": sources,
                "products": len(group["products"]),
            }
        )
    lines.sort(key=lambda line: (line["category"].lower(), order.get(line["form"], 99)))
    return lines


def _produce_lines(db: Any, rows: Rows | None = None) -> list[dict[str, Any]]:
    """Pickable Hortifrúti lines: produce identity products per sale unit."""
    accepts = db.execute(
        select(
            LlmClassification.source_product_id,
            LlmClassification.line_key,
        ).where(
            LlmClassification.decision == "accept",
            LlmClassification.department == "Hortifruti",
        )
    ).all()
    overrides = {
        (dept, label): canonical
        for dept, label, canonical in db.execute(
            select(
                LlmCategoryLabel.department,
                LlmCategoryLabel.label,
                LlmCategoryLabel.canonical,
            )
        ).all()
    }
    pid_canon: dict[int, str] = {}
    for pid, label in accepts:
        pid_canon[int(pid)] = overrides.get(("Hortifruti", label), label)
    pids = set(pid_canon)
    if rows is not None:
        db.rollback()  # sessão própria do refresh: não segura transação no laço
    if not pids:
        return []

    entries: list[tuple[int, float, str, str, str, Any]] = []
    for row in (rows if rows is not None else current_listings(db, release=True)):
        pid = row[_IDX["pid"]]
        if pid not in pids:
            continue
        cents = row[_IDX["cents"]]
        if cents is None or cents <= 0:
            continue
        if not is_price_fresh(row[_IDX["confirmed"]]):
            continue
        entries.append(
            (
                pid,
                cents / 100.0,
                row[_IDX["raw"]] or "",
                row[_IDX["retailer"]],
                row[_IDX["store"]] or "",
                row[_IDX["confirmed"]],
            )
        )
    return _group_produce(entries, pid_canon)


def _build_search_index(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Client-ready index keyed 'department|category|form' with search terms.

    Computed once per cache period (not per page request) so rendering the list
    page never re-runs ``canonical_name`` over the whole catalog.
    """
    index: dict[str, dict[str, Any]] = {}
    for row in rows:
        department = row.get("department") or "Açougue"
        unit = row.get("unit") or "kg"
        sources = []
        for slug, info in (row.get("sources") or {}).items():
            price = info.get("price") if isinstance(info, dict) else None
            if price is None:
                continue
            sources.append(
                {
                    "slug": slug,
                    "price": float(price),
                    "store": info.get("store") if isinstance(info, dict) else None,
                    "sample": info.get("sample") if isinstance(info, dict) else None,
                    "confirmed": _iso(info.get("confirmed")) if isinstance(info, dict) else None,
                }
            )
        if not sources:
            continue
        sources.sort(key=lambda s: s["price"])
        # termos de busca: nome canônico genérico + específico + marca (+amostras)
        search_parts = [row.get("label") or row["form"], row["category"], department]
        for source in sources:
            sample = source.get("sample")
            if sample:
                canonical = canonical_name(sample, department=department)
                search_parts += [
                    canonical.generic, canonical.specific,
                    canonical.brand or "", canonical.size or "",
                ]
            search_parts.append(source.get("store") or "")
        seen_terms: set[str] = set()
        terms: list[str] = []
        for part in search_parts:
            if not part:
                continue
            folded = _fold(part)
            if folded not in seen_terms:
                seen_terms.add(folded)
                terms.append(part)
        key = f"{department}|{row['category']}|{row['form']}"
        index[key] = {
            "department": department,
            "unit": unit,
            "label": row.get("label") or row["form"],
            "category": row["category"],
            "form": row["form"],
            "terms": " ".join(terms),
            "sources": sources,
        }
    return index


def _shared_rows(db: Any) -> list[tuple[Any, ...]]:
    """One catalog read shared by the butcher, produce and generic passes.

    Every pass already drops rows whose price is stale (``is_price_fresh``) and
    rows of products without an LLM ``accept`` (butcher: any department; produce:
    Hortifruti; generic: the rest), so those filters move to SQL. Row order is
    kept (``ORDER BY raw_name``) because first-seen order drives tie-breaks and
    the order of the lines. The transaction is released right after the fetch.
    """
    return current_listings(db, fresh_only=True, accepted_only=True, release=True)


def _compute_lines(db: Any) -> list[dict[str, Any]]:
    rows = _shared_rows(db)
    butcher = _butcher_lines(db, rows)
    butcher_cats = {_fold(line["category"]) for line in butcher}
    return (
        butcher
        + _produce_lines(db, rows)
        + _generic_lines(db, rows, exclude_butcher=butcher_cats)
    )


def _is_fresh(entry: dict[str, Any] | None) -> bool:
    return entry is not None and time.time() - entry["ts"] <= _TTL


def _store(key: str, lines: list[dict[str, Any]]) -> dict[str, Any]:
    entry = {
        "ts": time.time(),
        "lines": lines,
        "index": _build_search_index(lines),
        "index_json": None,
    }
    _CACHE[key] = entry
    while len(_CACHE) > _MAX_ENTRIES:
        oldest = min(_CACHE, key=lambda k: _CACHE[k]["ts"])
        _CACHE.pop(oldest, None)
    return entry


def _refresh(force: bool = False) -> dict[str, Any]:
    """Recompute the entry of the current store filter (single-flight).

    Always uses a private session, so the request's session is never held open
    by the catalog pass. If another thread finished the same refresh while we
    waited for the lock, that result is reused.
    """
    from app.db.session import SessionLocal

    key = CURRENT_FILTER.get().key
    with _LOCK:
        entry = _CACHE.get(key)
        if not force and _is_fresh(entry):
            return entry
        started = time.monotonic()
        with SessionLocal() as db:
            lines = _compute_lines(db)
        entry = _store(key, lines)
        log.info(
            "shop catalog refreshed filter=%r lines=%d in %.1fs",
            key,
            len(lines),
            time.monotonic() - started,
        )
        return entry


def _refresh_in_background() -> None:
    flt = CURRENT_FILTER.get()
    with _STATE_LOCK:
        if flt.key in _REFRESHING:
            return
        _REFRESHING.add(flt.key)

    def run() -> None:
        token = CURRENT_FILTER.set(flt)
        try:
            _refresh()
        except Exception:  # noqa: BLE001 - nunca derruba a thread de fundo
            log.exception("shop catalog background refresh failed")
        finally:
            CURRENT_FILTER.reset(token)
            with _STATE_LOCK:
                _REFRESHING.discard(flt.key)

    threading.Thread(target=run, daemon=True, name="shop-catalog-refresh").start()


def _entry(block: bool = True) -> dict[str, Any] | None:
    """Stale-while-revalidate access to the current filter's entry.

    fresh -> returned; stale -> returned now and refreshed once in background;
    missing -> computed now when ``block`` (one at a time), otherwise a
    background refresh is started and ``None`` returned.
    """
    entry = _CACHE.get(CURRENT_FILTER.get().key)
    if _is_fresh(entry):
        return entry
    if entry is not None or not block:
        _refresh_in_background()
        return entry
    return _refresh()


def catalog_rows(db: Any = None) -> list[dict[str, Any]]:
    """All pickable lines for the shopping builder (cached)."""
    return _entry(block=True)["lines"]


def catalog_search_index(db: Any = None, *, block: bool = True) -> dict[str, dict[str, Any]] | None:
    """Client-ready search index (cached, computed once per TTL).

    ``block=False`` never waits for a cold cache: it returns ``None`` (and
    starts a background refresh) when nothing is cached yet for the filter.
    """
    entry = _entry(block=block)
    return entry["index"] if entry is not None else None


def catalog_search_index_json(db: Any = None) -> str:
    """Client-ready search index serialized to JSON (string cached per TTL)."""
    entry = _entry(block=True)
    if entry["index_json"] is None:
        entry["index_json"] = json.dumps(entry["index"], ensure_ascii=False)
    return entry["index_json"]


def warm_shop_catalog() -> None:
    """Recalcula se vencido (threads de warm-up; filtro padrão)."""
    _refresh()
