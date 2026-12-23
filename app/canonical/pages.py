"""Telas da lista canônica (SKU), visão por Conceito (R$/kg, R$/L, R$/un) e overrides manuais.

Quatro telas server-rendered, lendo diretamente do read model v3:
- ``/canonical``            — comparação por SKU exato (GTIN / A1+A2 / overrides de SKU)
- ``/canonical/{key}``      — ofertas de um SKU (melhor por rede + todas as lojas + lock manual)
- ``/concepts``             — comparação por Conceito (ex.: Peito de Frango por R$/kg)
- ``/concepts/{key}``       — todas as marcas/SKUs de um conceito ordenadas por preço unitário
- ``/canonical/overrides``  — tabelona manual de vínculos bloqueados (SKU e Conceito)
"""

from __future__ import annotations

from html import escape
from typing import Any
from urllib.parse import quote

from app.catalog.taxonomy import CANONICAL_DEPARTMENTS

_GROUPS = {
    "A1": "A1 · mesma chave ou GTIN em 2+ redes",
    "A2": "A2 · identidade completa (incl. marca aprovada)",
    "B1": "B1 · marca inferida não aprovada",
    "B2": "B2 · tamanho ambíguo ou kit",
    "B3": "B3 · sem tamanho",
    "B4": "B4 · sem marca",
    "C": "C · sem identidade",
    "R": "R · revisão (GTIN com 1 un implícita)",
}

_UNIT_OPTIONS = (
    ("", "Todas as unidades"),
    ("g", "Peso (R$/kg)"),
    ("ml", "Volume (R$/L)"),
    ("un", "Unidade (R$/un)"),
)

_CANON_CSS = """
.cn-tabs{display:flex;gap:8px;margin:-8px 0 20px;padding:5px;width:max-content;max-width:100%;
 overflow-x:auto;border:1px solid var(--line);border-radius:14px;background:#fff;box-shadow:0 5px 20px rgba(20,50,38,.035)}
.cn-tabs a{flex:none;padding:9px 14px;border-radius:10px;color:var(--muted);font-size:13px;font-weight:750;text-decoration:none}
.cn-tabs a:hover{color:var(--green);background:#f4f8f6}
.cn-tabs a.active{color:#fff;background:var(--green);box-shadow:0 4px 10px rgba(20,92,66,.18)}
.cn-tools{display:flex;flex-wrap:wrap;gap:10px;align-items:center;background:#fff;border:1px solid var(--line);
 border-radius:16px;padding:12px 14px;margin-bottom:16px;box-shadow:0 4px 16px rgba(20,50,38,.04)}
.cn-tools .cn-search{flex:1 1 240px;min-width:200px}
.cn-tools select{width:auto;min-width:170px;height:42px}
.cn-tools input[type=search],.cn-tools input[type=text],.cn-tools input[type=number]{height:42px}
.cn-check{display:inline-flex;align-items:center;gap:8px;padding:0 12px;height:42px;border:1px solid #cfd9d4;
 border-radius:11px;background:#fff;font-size:13px;font-weight:650;color:var(--ink);cursor:pointer;white-space:nowrap}
.cn-check input[type=checkbox]{width:16px;height:16px;margin:0;accent-color:var(--green);flex:none}
.cn-btn{height:42px;padding:0 18px;border:0;border-radius:11px;background:var(--green);color:#fff;font-weight:750;cursor:pointer;white-space:nowrap}
.cn-btn:hover{background:#0f4e37}
.cn-btn-sec{height:36px;padding:0 12px;border:1px solid #cfd9d4;border-radius:10px;background:#fff;color:var(--ink);font-size:12px;font-weight:700;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;gap:6px}
.cn-btn-sec:hover{border-color:var(--green);color:var(--green)}
.cn-btn-danger{height:32px;padding:0 10px;border:1px solid #f4c7c3;border-radius:8px;background:#fff0ee;color:var(--red);font-size:12px;font-weight:700;cursor:pointer}
.cn-card{background:#fff;border:1px solid var(--line);border-radius:18px;box-shadow:var(--shadow);overflow:hidden;margin-bottom:18px}
.cn-card-head{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:16px 20px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.cn-card-head h2{margin:0;font-size:17px}
.cn-details{background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px 16px;margin-bottom:16px}
.cn-details summary{cursor:pointer;font-size:13px}
.cn-group-list{list-style:none;padding:0;margin:10px 0 0;display:grid;grid-template-columns:repeat(auto-fill,minmax(290px,1fr));gap:6px 18px;font-size:13px}
.cn-group-list li{display:flex;justify-content:space-between;gap:10px;padding:4px 0;border-bottom:1px dashed #edf1ef}
.cn-badge{display:inline-flex;align-items:center;padding:2px 8px;border-radius:99px;font-size:11px;font-weight:750;white-space:nowrap}
.metrics .cn-badge{display:inline-flex;width:auto;margin:0;font-size:11px}
.cn-badge.gtin{background:#eaf2ff;color:#175cd3}
.cn-badge.lock{background:#fef3c7;color:#92400e}
.cn-badge.ref{background:#f3e8ff;color:#6b21a8}
.cn-badge.src{background:#f1f5f3;color:#51615a}
.cn-pager{display:flex;gap:6px;flex-wrap:wrap;align-items:center;justify-content:center;padding:18px 0}
.cn-pager a{display:inline-flex;align-items:center;justify-content:center;min-width:38px;height:38px;padding:0 10px;
 border-radius:10px;border:1px solid var(--line);background:#fff;color:var(--ink);font-size:13px;font-weight:700;text-decoration:none}
.cn-pager a.active{background:var(--green);color:#fff;border-color:var(--green)}
.cn-override-box{background:#fff;border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin-top:18px}
.cn-override-box summary{cursor:pointer;font-weight:750;font-size:14px;color:var(--green)}
.cn-form-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:10px;margin-top:12px;align-items:end}
.cn-form-grid label{display:block;font-size:12px;font-weight:700;color:#4d5b54}
.cn-form-grid input,.cn-form-grid select{margin-top:4px;height:38px}
.cn-msg{display:none;padding:10px 14px;border-radius:10px;margin-top:10px;font-size:13px;background:#eaf9f1;color:#067647}
.cn-msg.err{background:#fff0ee;color:var(--red)}
.price{white-space:nowrap;font-variant-numeric:tabular-nums}
.cn-sub{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:4px}
.cov-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(205px,1fr));gap:10px;margin-bottom:18px}
.cov-ret{display:block;background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px 14px;
 text-decoration:none;color:inherit;transition:border-color .12s,box-shadow .12s}
.cov-ret:hover{border-color:var(--green-2);box-shadow:0 4px 14px rgba(20,50,38,.08)}
.cov-ret.active{border:2px solid var(--green);background:#f0faf4}
.cov-ret-top{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:6px}
.cov-ret-top strong{font-size:13.5px}
.cov-ret-pct{font-size:15px;font-weight:800;color:var(--green)}
.cov-ret-pct.low{color:var(--red)}
.cov-ret-pct.mid{color:#9a6a00}
.cov-bar{height:6px;border-radius:99px;background:#edf1ef;overflow:hidden;margin-bottom:6px}
.cov-bar i{display:block;height:100%;background:var(--green);border-radius:99px}
.cov-bar i.low{background:var(--red)}
.cov-bar i.mid{background:#d97706}
.cov-ret-meta{font-size:11.5px;color:var(--muted);display:flex;justify-content:space-between;gap:6px}
.cov-item{background:#fff;border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin-bottom:12px;
 display:grid;grid-template-columns:minmax(260px,1fr) minmax(320px,1.35fr);gap:18px;align-items:start;
 box-shadow:0 3px 12px rgba(20,50,38,.035)}
.cov-item.linked{background:#f0faf4;border-color:#9bd5b6}
.cov-orphan-title{font-size:15px;font-weight:750;margin:6px 0 4px;line-height:1.35}
.cov-sugg-list{display:flex;flex-direction:column;gap:8px}
.cov-sugg{display:flex;flex-direction:column;gap:8px;padding:10px 12px;
 border:1px solid #e6ede9;border-radius:12px;background:#fafcfb}
.cov-sugg-head{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.cov-sugg-main{min-width:0;flex:1}
.cov-sugg-name{font-size:13.5px;font-weight:750;line-height:1.3}
.cov-sugg-name a{color:var(--ink);text-decoration:none}
.cov-sugg-name a:hover{color:var(--green);text-decoration:underline}
.cov-members{display:flex;flex-direction:column;gap:5px;padding-top:6px;border-top:1px dashed #e1e9e4}
.cov-member-row{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 8px;
 border-radius:9px;background:#fff;border:1px solid #e8efeb}
.cov-member-info{min-width:0;flex:1;font-size:12px;line-height:1.35}
.cov-member-title{font-weight:700;color:var(--ink)}
.cov-member-meta{display:flex;flex-wrap:wrap;gap:5px;align-items:center;margin-top:2px;color:var(--muted);font-size:11.5px}
.cov-solo-btn{flex:none;height:28px;padding:0 9px;border:1px solid #a7dfbf;border-radius:8px;
 background:#f0faf4;color:#0f5c41;font-size:11.5px;font-weight:750;cursor:pointer;white-space:nowrap}
.cov-solo-btn:hover{background:var(--green);color:#fff;border-color:var(--green)}
.cov-solo-btn:disabled{opacity:.55;cursor:wait}
.cov-dept-diff{background:#fef3c7;color:#92400e;padding:1px 6px;border-radius:99px;font-size:10.5px;font-weight:750}
.cov-score{display:inline-flex;padding:2px 7px;border-radius:99px;font-size:11px;font-weight:800}
.cov-score.hi{background:#eaf9f1;color:#067647}
.cov-score.mid{background:#fef3c7;color:#92400e}
.cov-score.lo{background:#f1f3f2;color:var(--muted)}
.cov-link-btn{flex:none;height:34px;padding:0 12px;border:0;border-radius:9px;background:var(--green);
 color:#fff;font-size:12px;font-weight:750;cursor:pointer;white-space:nowrap}
.cov-link-btn:hover{background:#0f4e37}
.cov-link-btn:disabled{opacity:.55;cursor:wait}
.cov-picker{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px;padding-top:10px;border-top:1px dashed var(--line)}
.cov-picker select{width:auto;min-width:140px;height:36px;font-size:12.5px}
.cov-picker input{flex:1 1 160px;height:36px;font-size:12.5px}
.cov-picker-res{margin-top:8px;display:flex;flex-direction:column;gap:6px}
.cov-done{display:none;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;
 border-radius:10px;background:#eaf9f1;color:#067647;font-size:13px;font-weight:650;margin-top:8px}
.ov-ab{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:14px}
.ov-pane{background:#fafcfb;border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.ov-pane h3{margin:0 0 8px;font-size:14px;color:var(--green)}
.ov-pane-tools{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px}
.ov-pane-tools select{width:auto;min-width:145px;height:38px;font-size:13px}
.ov-pane-tools input{flex:1 1 170px;height:38px;font-size:13px}
.ov-results{display:flex;flex-direction:column;gap:6px;max-height:280px;overflow:auto}
.ov-opt{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:8px 10px;
 border:1px solid #e4ece8;border-radius:10px;background:#fff;cursor:pointer;text-align:left;width:100%}
.ov-opt:hover{border-color:var(--green-2);background:#f4fbf7}
.ov-opt.selected{border:2px solid var(--green);background:#eaf9f1}
.ov-chosen{margin-top:10px;padding:10px 12px;border-radius:10px;background:#eaf9f1;border:1px solid #a7dfbf;
 font-size:13px;display:none}
.ov-chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.ov-chip{display:inline-flex;align-items:center;gap:6px;padding:5px 9px;border-radius:99px;
 background:#fff;border:1px solid #9bd5b6;font-size:12px;color:var(--ink)}
.ov-chip button{border:0;background:transparent;color:var(--red);font-weight:900;cursor:pointer;padding:0 2px;line-height:1}
.ov-summary{margin-top:14px;padding:14px 16px;border-radius:14px;background:#fff;border:1px solid var(--line);
 display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between}
.ov-kind-tabs{display:inline-flex;gap:4px;padding:3px;border:1px solid var(--line);border-radius:10px;background:#fff;margin-bottom:10px}
.ov-kind-tabs button{border:0;background:transparent;padding:6px 12px;border-radius:7px;font-size:12px;font-weight:750;color:var(--muted);cursor:pointer}
.ov-kind-tabs button.active{background:var(--green);color:#fff}
.ov-ret-pills{display:flex;flex-wrap:wrap;gap:4px;margin-top:5px}
.ov-ret-pill{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:99px;
 background:#f0f7f3;border:1px solid #d5e6dc;font-size:11px;font-weight:700;color:#145c42;white-space:nowrap}
.ov-ret-pill small{font-weight:500;color:#486358}
.ov-tip{margin-top:10px;padding:10px 12px;border-radius:11px;background:#f4f9f6;border:1px solid #d9ebe0;
 font-size:12.5px;color:#27463a;line-height:1.45}
.ov-warn{margin-top:6px;padding:8px 10px;border-radius:9px;background:#fef3c7;border:1px solid #f5d08a;
 color:#854d0e;font-size:12px;font-weight:650}
@media(max-width:920px){.cov-item,.ov-ab{grid-template-columns:1fr}}
"""


def _br_int(value: int | None) -> str:
    if value is None:
        return "0"
    return f"{int(value):,}".replace(",", ".")


def _br_pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.1f}%".replace(".", ",")


def _brl(value: float | None) -> str:
    if value is None:
        return "—"
    return f"R$ {value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _unit_price(value: float | None, unit: str) -> str:
    if value is None:
        return "—"
    return f"{_brl(value)}/{unit}" if unit and unit != "—" else _brl(value)


def _quantity(value: Any, base_unit: str | None) -> str:
    """200.000 + 'g' -> '200 g'; 1000.000 + 'g' -> '1 kg'; 1500.000 + 'ml' -> '1,5 L'."""
    if value is None:
        return "—"
    number = float(value)
    unit = base_unit or ""
    if unit == "g" and number >= 1000:
        number /= 1000.0
        unit = "kg"
    elif unit == "ml" and number >= 1000:
        number /= 1000.0
        unit = "L"
    if number == int(number):
        num_str = f"{int(number):,}".replace(",", ".")
    else:
        num_str = f"{number:,.2f}".replace(",", "_").replace(".", ",").replace("_", ",").rstrip("0").rstrip(",")
    return f"{num_str} {unit}".strip()


def _shell(title: str, active_tab: str, body: str) -> str:
    tabs = [
        ("sku", "/canonical", "Por SKU exato"),
        ("concept", "/concepts", "Por conceito (R$/kg · R$/L)"),
        ("coverage", "/canonical/coverage", "Cobertura (órfãos)"),
        ("overrides", "/canonical/overrides", "Vínculos manuais (lock)"),
        ("brands", "/catalog/brands", "Dicionário de marcas"),
    ]
    tabs_html = "".join(
        f'<a class="{"active" if key == active_tab else ""}" href="{href}">{label}</a>'
        for key, href, label in tabs
    )
    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#145c42"><title>{escape(title)}</title>
<link rel="stylesheet" href="/static/catalog.css?v=20261223-1">
<style>{_CANON_CSS}</style></head>
<body><header class="topbar"><div class="shell brandbar">
<a class="brand" href="/"><span class="brand-mark">OM</span><span>Offer Monitor</span></a>
<nav class="topnav"><a href="/">Início</a><a href="/catalog">Catálogo</a>
<a href="/canonical">SKUs</a><a href="/concepts">Conceitos</a>
<a href="/canonical/coverage">Cobertura</a>
<a href="/canonical/overrides">Overrides</a><a href="/shopping-lists">Lista de compras</a>
<a href="/catalog/updates">Atualizações</a></nav>
<span class="live"><i></i> Monitoramento ativo</span></div></header>
<main class="shell">
<nav class="cn-tabs" aria-label="Navegação canônica">{tabs_html}</nav>
{body}</main></body></html>"""


def _dept_options(selected: str | None) -> str:
    return "".join(
        f'<option value="{escape(value)}"{" selected" if value == selected else ""}>'
        f"{escape(value)}</option>"
        for value in CANONICAL_DEPARTMENTS
    )


def render_canonical_list(
    *,
    stats: dict[str, Any],
    results: list[dict[str, Any]],
    total_results: int,
    page: int,
    page_size: int,
    product: str | None,
    department: str | None,
    only_covered: bool,
    min_retailers: int = 1,
) -> str:
    rows = []
    for item in results:
        key = quote(item["identity_key"], safe="")
        spread = item["spread_percent"]
        spread_label = (
            f"{spread:+.1f}%".replace(".", ",") if spread is not None else "—"
        )
        badges = [f'<span class="cn-badge src">{escape(item["coverage_group"] or "—")}</span>']
        if item.get("is_gtin"):
            badges.append('<span class="cn-badge gtin">GTIN</span>')
        rows.append(
            f'<tr><td data-label="Produto"><a href="/canonical/{key}"><strong>{escape(item["canonical_name"])}</strong></a>'
            f'<div class="cn-sub">{"".join(badges)}</div></td>'
            f'<td data-label="Departamento"><span class="pill">{escape(item["department"])}</span></td>'
            f'<td data-label="Ofertas">{_br_int(item["offers"])}</td>'
            f'<td data-label="Redes"><strong>{_br_int(item["retailers"])}</strong></td>'
            f'<td data-label="Menor unitário" class="price">{_unit_price(item["min_unit_price"], item["unit"])}</td>'
            f'<td data-label="Maior unitário" class="price">{_unit_price(item["max_unit_price"], item["unit"])}</td>'
            f'<td data-label="Diferença"><span class="change {"decrease" if (spread or 0) > 0 else "stable"}">'
            f"{spread_label}</span></td></tr>"
        )
    empty = (
        '<tr class="empty"><td colspan="7"><div class="empty-state">'
        "<strong>Nenhum produto canônico com esses filtros</strong>"
        "<p>Experimente remover um filtro ou buscar na aba <strong>Por conceito</strong> "
        "para perguntas genéricas (ex.: peito de frango, banana).</p></div></td></tr>"
    )
    pages = max(1, (total_results + page_size - 1) // page_size)

    def page_url(target: int) -> str:
        params = [f"page={target}", f"size={page_size}"]
        if product:
            params.append(f"product={quote(product)}")
        if department:
            params.append(f"department={quote(department)}")
        if only_covered:
            params.append("covered=1")
        if min_retailers > 1:
            params.append(f"min_retailers={min_retailers}")
        return "/canonical?" + "&".join(params)

    pager_links = []
    if page > 1:
        pager_links.append(f'<a href="{page_url(page - 1)}">←</a>')
    for target in range(max(1, page - 2), min(pages, page + 2) + 1):
        pager_links.append(
            f'<a class="{"active" if target == page else ""}" href="{page_url(target)}">{target}</a>'
        )
    if page < pages:
        pager_links.append(f'<a href="{page_url(page + 1)}">→</a>')

    groups = "".join(
        f'<li><span>{escape(_GROUPS.get(group, group))}</span>'
        f"<strong>{_br_int(count)} / {_br_int(stats['priced_by_group'].get(group, 0))}</strong></li>"
        for group, count in sorted(stats["by_group"].items())
    )
    concept_hint = (
        f'<p style="margin-top:6px;font-size:13px">Buscando algo genérico como '
        f'<strong>{escape(product)}</strong> sem marca fixa? '
        f'<a href="/concepts?q={quote(product)}" style="color:var(--green);font-weight:750">'
        f"Comparar por conceito (R$/kg · R$/L) →</a></p>"
        if product
        else ""
    )
    body = f"""
<section class="hero"><div><span class="eyebrow">Identidade canônica · SKU exato</span>
<h1>Lista canônica (SKUs)</h1>
<p>Mesmo produto (GTIN válido, chave A1/A2 ou lock manual) comparado entre redes por preço unitário.
Para perguntas genéricas sem marca (ex.: peito de frango mais barato), use <a href="/concepts" style="color:var(--green);font-weight:750">Por conceito</a>.</p>{concept_hint}</div></section>
<section class="metrics" aria-label="Cobertura canônica">
<article><span>Produtos canônicos</span><strong>{_br_int(total_results)}</strong>
<small>com os filtros atuais</small></article>
<article><span>Comparáveis (A1+A2)</span>
<strong>{_br_int(stats["listings_comparable"])}</strong>
<small>listings em grupos confiáveis</small></article>
<article><span>Unificados por GTIN</span>
<strong>{_br_int(stats.get("listings_gtin_unified", 0))}</strong>
<small>EAN válido + ponte sem EAN</small></article>
<article><span>Com preço unitário</span>
<strong>{_br_int(stats["listings_with_unit_price"])}</strong>
<small>{_br_pct(stats["coverage_percent"])} dos preços ativos · {_br_int(stats.get("listings_identity_locked", 0))} com lock</small></article>
</section>
<details class="cn-details"><summary><strong>Cobertura por grupo</strong>
<small class="muted"> (listings ativos / com preço unitário)</small></summary>
<ul class="cn-group-list">{groups}</ul></details>
<form class="cn-tools" method="get" action="/canonical">
<input class="cn-search" type="search" name="product" placeholder="Buscar SKU (ex.: heineken, arroz, peito de frango)…" value="{escape(product or "")}">
<select name="department"><option value="">Todos os departamentos</option>{_dept_options(department)}</select>
<label class="cn-check"><input type="checkbox" name="covered" value="1"{" checked" if only_covered else ""}> Só A1/A2</label>
<label class="cn-check"><input type="checkbox" name="min_retailers" value="2"{" checked" if min_retailers >= 2 else ""}> Em 2+ redes</label>
<button class="cn-btn" type="submit">Filtrar</button></form>
<div class="cn-card"><div class="table-wrap"><table><thead><tr>
<th>Produto canônico (SKU)</th><th>Departamento</th><th>Ofertas</th><th>Redes</th>
<th>Menor unitário</th><th>Maior unitário</th><th>Diferença</th>
</tr></thead><tbody>{"".join(rows) or empty}</tbody></table></div></div>
<nav class="cn-pager" aria-label="Paginação">{"".join(pager_links)}</nav>
"""
    return _shell("Lista canônica (SKUs)", "sku", body)


def render_canonical_detail(data: dict[str, Any], *, show_all_stores: bool = False) -> str:
    all_offers = data["offers"]
    best_by_retailer = data.get("best_by_retailer") or all_offers
    visible_offers = all_offers if show_all_stores else best_by_retailer
    cheapest = next((offer for offer in visible_offers if offer["unit_price"] is not None), None)
    key_quoted = quote(data["identity_key"], safe="")

    rows = []
    for index, offer in enumerate(visible_offers):
        marker = ' style="background:#eef7f2"' if cheapest and offer is cheapest else ""
        ref_html = (
            f'<span class="cn-badge ref">{escape(offer["reference_store_badge"])}</span>'
            if offer.get("reference_store_badge")
            else ""
        )
        lock_html = (
            '<span class="cn-badge lock">lock</span>'
            if offer.get("identity_locked")
            else ""
        )
        gtin_html = (
            f'<small class="muted">EAN {escape(offer["gtin"])}</small>'
            if offer.get("gtin")
            else ""
        )
        rows.append(
            f"<tr{marker}>"
            f'<td data-label="#">{index + 1}º</td>'
            f'<td data-label="Rede / loja"><strong>{escape(offer["retailer"] or "")}</strong>'
            f'<small class="muted" style="display:block;font-size:11px">{escape(offer["store"] or "")}</small>'
            f'<div class="cn-sub">{ref_html}</div></td>'
            f'<td data-label="Nome no varejista">{escape(offer["product_name"] or "")}'
            f'<div class="cn-sub">{gtin_html}{lock_html}'
            f'<small class="muted">sp#{offer["source_product_id"]}</small></div></td>'
            f'<td data-label="Preço" class="price">{_brl(float(offer["price"]) if offer["price"] is not None else None)}</td>'
            f'<td data-label="Unitário" class="price"><strong>{_unit_price(offer["unit_price"], offer["unit"])}</strong></td>'
            f'<td data-label="Conteúdo">{escape(_quantity(offer["comparison_quantity"], offer["base_unit"]))}</td>'
            f'<td data-label="Grupo"><span class="cn-badge src">{escape(offer["coverage_group"] or "—")}</span></td>'
            f'<td data-label="Condição">{"oferta" if offer["is_offer"] else "preço final"}</td></tr>'
        )

    toggle_html = ""
    if len(all_offers) > len(best_by_retailer):
        if show_all_stores:
            toggle_html = (
                f'<a class="cn-btn-sec" href="/canonical/{key_quoted}">'
                f"Mostrar 1 melhor por rede ({len(best_by_retailer)})</a>"
            )
        else:
            toggle_html = (
                f'<a class="cn-btn-sec" href="/canonical/{key_quoted}?all_stores=1">'
                f"Ver todas as {len(all_offers)} filiais</a>"
            )

    concept_link = ""
    if data.get("concept_key"):
        ckey = quote(data["concept_key"], safe="")
        unit_q = f"?unit={quote(data['comparison_unit'])}" if data.get("comparison_unit") else ""
        concept_link = (
            f' · conceito: <a href="/concepts/{ckey}{unit_q}" '
            f'style="color:var(--green);font-weight:750">'
            f'{escape(data.get("concept_name") or data["concept_key"])} →</a>'
        )

    lock_badge = (
        ' <span class="cn-badge lock">🔒 override manual ativo</span>'
        if data.get("identity_locked")
        else ""
    )
    head = (
        f'<section class="hero"><div><span class="eyebrow">Produto canônico (SKU)</span>'
        f'<h1>{escape(data["canonical_name"])}</h1>'
        f'<p>{escape(data["department"] or "—")} · grupo '
        f'{escape(data["coverage_group"] or "—")} · '
        f'{_br_int(len(best_by_retailer))} rede(s) ({_br_int(len(all_offers))} filial/ofertas) · '
        f'chave <code>{escape(data["identity_key"])}</code>{concept_link}{lock_badge}</p></div></section>'
    )
    best_ref = (
        f' · <span class="cn-badge ref">{escape(cheapest["reference_store_badge"])}</span>'
        if cheapest and cheapest.get("reference_store_badge")
        else ""
    )
    best = (
        f'<section class="metrics"><article><span>Menor preço unitário</span>'
        f'<strong>{_unit_price(cheapest["unit_price"], cheapest["unit"])}</strong>'
        f'<small>{escape(cheapest["retailer"] or "")} · {escape(cheapest["store"] or "")}{best_ref}</small>'
        f"</article></section>"
        if cheapest
        else ""
    )
    table = (
        f'<div class="cn-card"><div class="cn-card-head"><h2>'
        f'{"Todas as filiais" if show_all_stores else "Melhor loja por rede"}'
        f' ({len(visible_offers)})</h2><div>{toggle_html}</div></div>'
        '<div class="table-wrap"><table><thead><tr><th>#</th><th>Rede / loja</th>'
        "<th>Nome no varejista</th><th>Preço</th><th>Preço unitário</th>"
        "<th>Conteúdo</th><th>Grupo</th><th>Condição</th></tr></thead>"
        f'<tbody>{"".join(rows)}</tbody></table></div></div>'
        if rows
        else '<div class="empty-state">Sem ofertas ativas para este produto.</div>'
    )

    override_form = f"""
<details class="cn-override-box"><summary>🔒 Fixar vínculo manual (override com lock) para esta chave</summary>
<p class="muted" style="font-size:13px;margin:8px 0 0">Cria um vínculo definitivo em <code>canonical_overrides</code> que sobrevive a todo <code>canonical-backfill</code> e coleta incremental.</p>
<form id="inline-override" class="cn-form-grid">
<input type="hidden" name="scope_type" value="identity_key">
<input type="hidden" name="source_identity_key" value="{escape(data['identity_key'])}">
<label>Tipo de vínculo
<select name="override_kind">
<option value="sku">Mesclar / renomear SKU exato</option>
<option value="concept">Vincular a Conceito (R$/kg · R$/L)</option>
</select></label>
<label>Chave de destino (opcional p/ conceito)
<input name="target_key" placeholder="ex.: gtin:789... ou peito-de-frango" value="{escape(data['identity_key'])}"></label>
<label>Nome canônico de destino
<input name="target_name" required value="{escape(data['canonical_name'])}"></label>
<label>Departamento (opcional)
<select name="target_department"><option value="">Manter atual</option>{_dept_options(data.get('department'))}</select></label>
<label>Nota (opcional)
<input name="note" placeholder="Motivo do vínculo"></label>
<button class="cn-btn" type="submit">Salvar com lock</button>
</form><div id="ov-msg" class="cn-msg"></div></details>
<script>
document.getElementById('inline-override').addEventListener('submit', async function(ev) {{
  ev.preventDefault();
  const fd = new FormData(this);
  const body = Object.fromEntries(fd.entries());
  const msg = document.getElementById('ov-msg');
  try {{
    const res = await fetch('/canonical/api/overrides', {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(body)
    }});
    const out = await res.json();
    msg.className = 'cn-msg' + (res.ok ? '' : ' err');
    msg.style.display = 'block';
    msg.textContent = res.ok
      ? `Vínculo salvo com lock (#${{out.id}}, ${{out.projected_listings}} listing(s) atualizados). Recarregando…`
      : (out.detail || 'Erro ao salvar');
    if (res.ok) setTimeout(() => location.reload(), 700);
  }} catch (e) {{
    msg.className = 'cn-msg err'; msg.style.display = 'block'; msg.textContent = 'Falha ao salvar';
  }}
}});
</script>
"""
    body = (
        f'{head}{best}{table}{override_form}'
        '<p class="muted" style="margin-top:16px"><a href="/canonical">← voltar para a lista canônica</a></p>'
    )
    return _shell(data["canonical_name"] or "Produto canônico", "sku", body)


def render_concepts_list(
    *,
    stats: dict[str, Any],
    results: list[dict[str, Any]],
    total_results: int,
    page: int,
    page_size: int,
    query: str | None,
    department: str | None,
    unit: str | None,
    min_retailers: int = 1,
) -> str:
    rows = []
    for item in results:
        key = quote(item["concept_key"], safe="")
        unit_q = f"?unit={quote(item['base_unit'])}" if item.get("base_unit") else ""
        spread = item["spread_percent"]
        spread_label = f"{spread:+.1f}%".replace(".", ",") if spread is not None else "—"
        src_badge = (
            '<span class="cn-badge lock">manual</span>'
            if item["concept_source"] == "manual"
            else f'<span class="cn-badge src">{escape(item["concept_source"])}</span>'
        )
        ref_html = (
            f' <span class="cn-badge ref">{escape(item["cheapest_reference_badge"])}</span>'
            if item.get("cheapest_reference_badge")
            else ""
        )
        cheapest_where = (
            f'<strong>{escape(item["cheapest_retailer"] or "")}</strong>'
            f'<small class="muted" style="display:block;font-size:11px">'
            f'{escape(item["cheapest_store"] or "")}</small>'
            f'<div class="cn-sub">{ref_html}</div>'
            if item.get("cheapest_retailer")
            else "—"
        )
        rows.append(
            f'<tr><td data-label="Conceito"><a href="/concepts/{key}{unit_q}">'
            f'<strong>{escape(item["concept_name"])}</strong></a>'
            f'<div class="cn-sub">{src_badge}'
            f'<small class="muted">{_br_int(item["sku_count"])} SKU(s)</small></div></td>'
            f'<td data-label="Departamento"><span class="pill">{escape(item["department"])}</span></td>'
            f'<td data-label="Redes"><strong>{_br_int(item["retailers"])}</strong>'
            f'<small class="muted" style="display:block;font-size:11px">'
            f'{_br_int(item["offers"])} {"oferta" if item["offers"] == 1 else "ofertas"}</small></td>'
            f'<td data-label="Mais barato" class="price"><strong>{_unit_price(item["min_unit_price"], item["unit"])}</strong></td>'
            f'<td data-label="Onde">{cheapest_where}</td>'
            f'<td data-label="Maior unitário" class="price">{_unit_price(item["max_unit_price"], item["unit"])}</td>'
            f'<td data-label="Diferença"><span class="change {"decrease" if (spread or 0) > 0 else "stable"}">'
            f"{spread_label}</span></td></tr>"
        )
    empty = (
        '<tr class="empty"><td colspan="7"><div class="empty-state">'
        "<strong>Nenhum conceito encontrado com esses filtros</strong>"
        "<p>Tente outro termo ou remova o filtro de unidade/departamento.</p></div></td></tr>"
    )
    pages = max(1, (total_results + page_size - 1) // page_size)

    def page_url(target: int) -> str:
        params = [f"page={target}", f"size={page_size}"]
        if query:
            params.append(f"q={quote(query)}")
        if department:
            params.append(f"department={quote(department)}")
        if unit:
            params.append(f"unit={quote(unit)}")
        if min_retailers > 1:
            params.append(f"min_retailers={min_retailers}")
        return "/concepts?" + "&".join(params)

    pager_links = []
    if page > 1:
        pager_links.append(f'<a href="{page_url(page - 1)}">←</a>')
    for target in range(max(1, page - 2), min(pages, page + 2) + 1):
        pager_links.append(
            f'<a class="{"active" if target == page else ""}" href="{page_url(target)}">{target}</a>'
        )
    if page < pages:
        pager_links.append(f'<a href="{page_url(page + 1)}">→</a>')

    unit_opts = "".join(
        f'<option value="{escape(val)}"{" selected" if val == (unit or "") else ""}>{escape(lbl)}</option>'
        for val, lbl in _UNIT_OPTIONS
    )
    body = f"""
<section class="hero"><div><span class="eyebrow">Comparação por conceito · R$/kg · R$/L · R$/un</span>
<h1>Comparar por Conceito</h1>
<p>Responde perguntas genéricas sem fixar marca (ex.: <em>peito de frango mais barato por kg</em>,
<em>banana prata</em>, <em>arroz</em>), sempre normalizado pela unidade base e indicando a loja de referência quando fora de Hortolândia/Monte Mor.</p></div></section>
<section class="metrics" aria-label="Resumo de conceitos">
<article><span>Conceitos comparáveis</span><strong>{_br_int(stats["concepts_total"])}</strong>
<small>{_br_int(total_results)} com os filtros atuais</small></article>
<article><span>Em 2+ redes</span><strong>{_br_int(stats["concepts_multi_retailer"])}</strong>
<small>cruzamento direto entre supermercados</small></article>
<article><span>Locks de SKU</span><strong>{_br_int(stats["overrides_sku"])}</strong>
<small>vínculos manuais definitivos</small></article>
<article><span>Locks de Conceito</span><strong>{_br_int(stats["overrides_concept"])}</strong>
<small>agrupamentos manuais definitivos</small></article>
</section>
<form class="cn-tools" method="get" action="/concepts">
<input class="cn-search" type="search" name="q" placeholder="Buscar conceito (ex.: peito de frango, banana, arroz, café)…" value="{escape(query or "")}">
<select name="department"><option value="">Todos os departamentos</option>{_dept_options(department)}</select>
<select name="unit">{unit_opts}</select>
<label class="cn-check"><input type="checkbox" name="min_retailers" value="2"{" checked" if min_retailers >= 2 else ""}> Em 2+ redes</label>
<button class="cn-btn" type="submit">Filtrar</button></form>
<div class="cn-card"><div class="table-wrap"><table><thead><tr>
<th>Conceito</th><th>Departamento</th><th>Redes</th>
<th>Menor unitário</th><th>Onde está mais barato</th><th>Maior unitário</th><th>Diferença</th>
</tr></thead><tbody>{"".join(rows) or empty}</tbody></table></div></div>
<nav class="cn-pager" aria-label="Paginação">{"".join(pager_links)}</nav>
"""
    return _shell("Comparar por Conceito", "concept", body)


def render_concept_detail(data: dict[str, Any], *, show_all_stores: bool = False) -> str:
    all_offers = data["offers"]
    best_by_retailer = data.get("best_by_retailer") or all_offers
    visible_offers = all_offers if show_all_stores else best_by_retailer
    cheapest = visible_offers[0] if visible_offers else None
    key_quoted = quote(data["concept_key"], safe="")
    unit_param = f"unit={quote(data['base_unit'])}" if data.get("base_unit") else ""

    rows = []
    for index, offer in enumerate(visible_offers):
        marker = ' style="background:#eef7f2"' if cheapest and offer is cheapest else ""
        ref_html = (
            f'<span class="cn-badge ref">{escape(offer["reference_store_badge"])}</span>'
            if offer.get("reference_store_badge")
            else ""
        )
        sku_link = ""
        if offer.get("identity_key"):
            sku_q = quote(offer["identity_key"], safe="")
            sku_link = (
                f'<a href="/canonical/{sku_q}" style="color:var(--green);font-size:11px;font-weight:700">'
                "ver SKU →</a>"
            )
        lock_html = '<span class="cn-badge lock">lock</span>' if offer.get("concept_locked") else ""
        rows.append(
            f"<tr{marker}>"
            f'<td data-label="#">{index + 1}º</td>'
            f'<td data-label="Rede / loja"><strong>{escape(offer["retailer"] or "")}</strong>'
            f'<small class="muted" style="display:block;font-size:11px">{escape(offer["store"] or "")}</small>'
            f'<div class="cn-sub">{ref_html}</div></td>'
            f'<td data-label="Produto">{escape(offer["product_name"] or "")}'
            f'<div class="cn-sub">{sku_link}{lock_html}'
            f'<small class="muted">sp#{offer["source_product_id"]}</small></div></td>'
            f'<td data-label="Preço" class="price">{_brl(float(offer["price"]) if offer["price"] is not None else None)}</td>'
            f'<td data-label="Unitário" class="price"><strong>{_unit_price(offer["unit_price"], offer["unit"])}</strong></td>'
            f'<td data-label="Conteúdo">{escape(_quantity(offer["comparison_quantity"], offer["base_unit"]))}</td>'
            f'<td data-label="Condição">{"oferta" if offer["is_offer"] else "preço final"}</td></tr>'
        )

    unit_switch = ""
    if len(data.get("available_units") or []) > 1:
        labels = {"g": "R$/kg", "ml": "R$/L", "un": "R$/un"}
        links = []
        for u in data["available_units"]:
            active_cls = ' style="background:var(--green);color:#fff;border-color:var(--green)"' if u == data["base_unit"] else ""
            links.append(
                f'<a class="cn-btn-sec"{active_cls} href="/concepts/{key_quoted}?unit={u}">{labels.get(u, u)}</a>'
            )
        unit_switch = " ".join(links)

    toggle_html = ""
    if len(all_offers) > len(best_by_retailer):
        sep = "&" if unit_param else ""
        if show_all_stores:
            toggle_html = (
                f'<a class="cn-btn-sec" href="/concepts/{key_quoted}{"?" + unit_param if unit_param else ""}">'
                f"1 melhor por rede ({len(best_by_retailer)})</a>"
            )
        else:
            toggle_html = (
                f'<a class="cn-btn-sec" href="/concepts/{key_quoted}?{unit_param}{sep}all_stores=1">'
                f"Ver todas as {len(all_offers)} ofertas</a>"
            )

    best_ref = (
        f' · <span class="cn-badge ref">{escape(cheapest["reference_store_badge"])}</span>'
        if cheapest and cheapest.get("reference_store_badge")
        else ""
    )
    best = (
        f'<section class="metrics"><article><span>Mais barato neste conceito</span>'
        f'<strong>{_unit_price(cheapest["unit_price"], cheapest["unit"])}</strong>'
        f'<small>{escape(cheapest["retailer"] or "")} · {escape(cheapest["store"] or "")}{best_ref}</small></article>'
        f'<article><span>Redes comparadas</span><strong>{_br_int(data["retailers_count"])}</strong>'
        f'<small>{_br_int(data["sku_count"])} SKU(s) · {_br_int(len(all_offers))} oferta(s)</small></article></section>'
        if cheapest
        else ""
    )
    body = f"""
<section class="hero"><div><span class="eyebrow">Conceito comparável · R$/{escape(data["unit"])}</span>
<h1>{escape(data["concept_name"])}</h1>
<p>{escape(data["department"])} · chave <code>{escape(data["concept_key"])}</code> · origem <strong>{escape(data["concept_source"])}</strong></p></div></section>
{best}
<div class="cn-card"><div class="cn-card-head"><h2>
{"Todas as ofertas" if show_all_stores else "Melhor oferta por rede"} ({len(visible_offers)})</h2>
<div style="display:flex;gap:8px;flex-wrap:wrap">{unit_switch}{toggle_html}</div></div>
<div class="table-wrap"><table><thead><tr><th>#</th><th>Rede / loja</th>
<th>Produto / marca</th><th>Preço</th><th>Preço unitário</th>
<th>Conteúdo</th><th>Condição</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div></div>
<p class="muted"><a href="/concepts">← voltar para todos os conceitos</a></p>
"""
    return _shell(f'{data["concept_name"]} — Conceito', "concept", body)


def render_overrides_page(
    overrides: list[dict[str, Any]],
    *,
    kind_filter: str | None = None,
    query: str | None = None,
    retailers: tuple[tuple[str, str], ...] = (),
) -> str:
    rows = []
    for item in overrides:
        if item["scope_type"] == "source_product":
            src_name = item.get("source_product_name") or f"sp#{item['source_product_id']}"
            src_ret = item.get("source_retailer") or ""
            ext = item.get("source_external_id") or ""
            meta_bits = [b for b in (f"cód. {ext}" if ext else "", f"sp#{item['source_product_id']}") if b]
            scope_desc = (
                (f'<span class="pill">{escape(src_ret)}</span> ' if src_ret else "")
                + f"<strong>{escape(src_name)}</strong>"
                + f'<div class="cn-sub"><small class="muted">{" · ".join(meta_bits)}</small></div>'
            )
        else:
            scope_desc = (
                f'<code>{escape(item["source_identity_key"] or "")}</code>'
                '<div class="cn-sub"><small class="muted">chave canônica</small></div>'
            )
        kind_badge = (
            '<span class="cn-badge gtin">SKU</span>'
            if item["override_kind"] == "sku"
            else '<span class="cn-badge lock">Conceito</span>'
        )
        target_href = (
            f"/canonical/{quote(item['target_key'], safe='')}"
            if item["override_kind"] == "sku"
            else f"/concepts/{quote(item['target_key'], safe='')}"
        )
        unit_info = (
            f"{_quantity(item['comparison_quantity'], item['comparison_unit'])}"
            if item.get("comparison_quantity")
            else "—"
        )
        t_members = item.get("target_retailers") or []
        if t_members:
            member_pills = "".join(
                '<span class="ov-ret-pill">'
                + escape(m["retailer"])
                + (
                    f' <small>{_brl(m["min_unit_price"])}/{escape(m["unit"])}</small>'
                    if m.get("min_unit_price") is not None and m.get("unit")
                    else (
                        f' <small>{_brl(m["min_price"])}</small>'
                        if m.get("min_price") is not None
                        else ""
                    )
                )
                + "</span>"
                for m in t_members
            )
            member_names_attr = " · ".join(m["retailer"] for m in t_members)
            members_html = (
                f'<div class="ov-ret-pills">{member_pills}</div>'
                f'<div class="cn-sub"><small class="muted">{len(t_members)} '
                f'{"mercado neste grupo" if len(t_members) == 1 else "mercados neste grupo"}'
                f' · <code>{escape(item["target_key"])}</code></small></div>'
            )
        else:
            member_names_attr = ""
            members_html = f'<div class="cn-sub"><code>{escape(item["target_key"])}</code></div>'
        rows.append(
            f"<tr>"
            f'<td data-label="Tipo">{kind_badge}</td>'
            f'<td data-label="Produto de origem">{scope_desc}</td>'
            f'<td data-label="Vinculado a"><a href="{target_href}"><strong>{escape(item["target_name"])}</strong></a>'
            f"{members_html}</td>"
            f'<td data-label="Depto">{escape(item["target_department"] or "—")}</td>'
            f'<td data-label="Medida">{escape(unit_info)}</td>'
            f'<td data-label="Nota">{escape(item["note"] or "—")}</td>'
            f'<td data-label="Ação"><div style="display:flex;gap:6px;flex-wrap:wrap">'
            f'<button type="button" class="cn-btn-sec" style="height:32px;font-size:11.5px" '
            f'data-add-key="{escape(item["target_key"])}" '
            f'data-add-name="{escape(item["target_name"])}" '
            f'data-add-kind="{escape(item["override_kind"])}" '
            f'data-add-members="{escape(member_names_attr)}">+ Adicionar mercados</button>'
            f'<button type="button" class="cn-btn-danger" '
            f'data-revoke="{item["id"]}">Revogar</button></div></td></tr>'
        )
    empty = (
        '<tr class="empty"><td colspan="7"><div class="empty-state">'
        "<strong>Nenhum vínculo manual ativo</strong>"
        "<p>Selecione um produto de origem e o equivalente acima para criar seu primeiro vínculo permanente.</p></div></td></tr>"
    )
    ret_opts = "".join(
        f'<option value="{escape(slug)}">{escape(name)}</option>'
        for slug, name in sorted(retailers, key=lambda x: x[1])
    )
    body = f"""
<section class="hero"><div><span class="eyebrow">Tabelona manual · vínculo permanente com lock</span>
<h1>Vincular produtos manualmente</h1>
<p>Escolha o produto de uma rede <strong>pelo nome</strong> e depois escolha o equivalente em outra rede (ou um conceito).
Por trás, o sistema grava automaticamente o <code>source_product_id</code> (código interno da fonte) e a chave canônica com
<strong>lock permanente</strong> — sobrevive a toda coleta nova e <code>canonical-backfill</code>.</p></div></section>

<div class="cn-override-box" style="margin-top:0;margin-bottom:18px">
<div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
<strong style="font-size:15.5px">🔗 Vincular dois produtos pelo nome (sem copiar códigos)</strong>
<div class="ov-kind-tabs" role="tablist">
<button type="button" class="active" data-kind="sku">Mesmo produto (SKU exato)</button>
<button type="button" data-kind="concept">Mesmo conceito (R$/kg · R$/L)</button>
</div>
</div>
<div class="ov-tip">
<strong>Como juntar vários mercados de uma vez:</strong> no <strong>Lado 1</strong>, troque o filtro de supermercado e vá clicando em <strong>+ Adicionar</strong> em cada rede (ex.: Dalben + Arena + Savegnago). Depois escolha o grupo no <strong>Lado 2</strong> (onde aparecem os mercados que já estão dentro dele) — ou clique em <strong>⚡ Unificar selecionados entre si</strong>. Para somar mais redes a um vínculo já salvo, clique em <strong>+ Adicionar mercados</strong> na tabela abaixo.
</div>

<div class="ov-ab">
<div class="ov-pane" id="pane-a">
<h3>1. Produtos de origem (pode marcar em várias redes)</h3>
<div class="ov-pane-tools">
<select id="ret-a" aria-label="Supermercado de origem"><option value="">Qualquer rede</option>{ret_opts}</select>
<input id="q-a" type="search" placeholder="Digite o nome do produto (ex.: chester, heineken)…">
<button type="button" class="cn-btn-sec" id="go-a">Buscar</button>
</div>
<div id="res-a" class="ov-results"><small class="muted">Escolha uma rede, busque pelo nome e clique nos produtos — você pode trocar de rede e acumular vários de uma vez.</small></div>
<div id="chosen-a" class="ov-chosen"></div>
</div>

<div class="ov-pane" id="pane-b">
<h3 id="title-b">2. Produto equivalente de destino (com filtro por rede)</h3>
<div id="b-sku-box">
<div class="ov-pane-tools">
<select id="ret-b" aria-label="Supermercado de destino"><option value="">Qualquer rede</option>{ret_opts}</select>
<input id="q-b" type="search" placeholder="Filtre por rede e digite o nome do destino…">
<button type="button" class="cn-btn-sec" id="go-b">Buscar</button>
</div>
<div id="res-b" class="ov-results"><small class="muted">Escolha a rede de destino e/ou busque o produto equivalente.</small></div>
</div>
<div id="b-concept-box" style="display:none">
<div class="ov-pane-tools">
<input id="q-concept" type="search" placeholder="Digite o conceito (ex.: Peito de Frango, Chester)…">
<button type="button" class="cn-btn-sec" id="go-concept">Buscar</button>
</div>
<div id="res-concept" class="ov-results"><small class="muted">Busque um conceito existente ou digite um novo nome acima.</small></div>
</div>
<div id="chosen-b" class="ov-chosen"></div>
</div>
</div>

<div class="ov-summary">
<div style="flex:1 1 320px">
<div id="ab-preview" class="muted" style="font-size:13.5px">Selecione <strong>1 ou mais produtos</strong> no lado 1 e o <strong>Destino 2</strong> para vincular tudo de uma vez.</div>
<div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
<input id="ab-note" style="height:36px;max-width:320px;font-size:12.5px" placeholder="Observação opcional (ex.: mesmo produto sem EAN)">
<select id="ab-dept" style="width:auto;height:36px;font-size:12.5px"><option value="">Departamento: manter atual</option>{_dept_options(None)}</select>
<button type="button" class="cn-btn-sec" id="ab-merge-self" style="display:none">⚡ Unificar selecionados entre si</button>
</div>
</div>
<button type="button" class="cn-btn" id="ab-save" disabled>🔒 Vincular permanentemente</button>
</div>
<div id="ov-msg" class="cn-msg"></div>

<details style="margin-top:14px"><summary class="muted" style="cursor:pointer;font-size:12.5px;font-weight:700">
Modo avançado (vincular por chave canônica / corrigir unidade ou peso manualmente)</summary>
<form id="new-override" class="cn-form-grid">
<label>Escopo
<select name="scope_type" id="ov-scope">
<option value="identity_key">Chave canônica (identity_key)</option>
<option value="source_product">Produto específico (source_product_id)</option>
</select></label>
<label id="lbl-ik">Chave de origem
<input name="source_identity_key" placeholder="ex.: heineken|cerveja sleek|350ml|0"></label>
<label id="lbl-sp" style="display:none">source_product_id
<input name="source_product_id" type="number" min="1" placeholder="ex.: 12345"></label>
<label>Tipo de vínculo
<select name="override_kind">
<option value="sku">SKU exato</option>
<option value="concept">Conceito (R$/kg · R$/L · R$/un)</option>
</select></label>
<label>Chave de destino
<input name="target_key" placeholder="ex.: gtin:78936683 ou peito-de-frango"></label>
<label>Nome de destino
<input name="target_name" required placeholder="ex.: Cerveja Heineken 350 ml ou Peito de Frango"></label>
<label>Departamento (opcional)
<select name="target_department"><option value="">Manter atual</option>{_dept_options(None)}</select></label>
<label>Unidade base (opcional)
<select name="comparison_unit"><option value="">Manter atual</option><option value="g">g (R$/kg)</option><option value="ml">ml (R$/L)</option><option value="un">un (R$/un)</option></select></label>
<label>Quantidade base (opcional)
<input name="comparison_quantity" type="number" step="0.001" min="0.001" placeholder="ex.: 1000"></label>
<label>Nota (opcional)
<input name="note" placeholder="Justificativa do lock"></label>
<button class="cn-btn" type="submit">Salvar com lock</button>
</form></details>
</div>

<form class="cn-tools" method="get" action="/canonical/overrides">
<input class="cn-search" type="search" name="q" placeholder="Filtrar vínculos salvos por produto, rede, chave ou nota…" value="{escape(query or "")}">
<select name="kind">
<option value="">Todos os tipos</option>
<option value="sku"{" selected" if kind_filter == "sku" else ""}>Só SKU</option>
<option value="concept"{" selected" if kind_filter == "concept" else ""}>Só Conceito</option>
</select>
<button class="cn-btn" type="submit">Filtrar</button></form>
<div class="cn-card"><div class="table-wrap"><table><thead><tr>
<th>Tipo</th><th>Produto de origem</th><th>Vinculado a</th><th>Depto</th><th>Medida</th><th>Nota</th><th></th>
</tr></thead><tbody id="ov-list">{"".join(rows) or empty}</tbody></table></div></div>
<script>
(function() {{
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, m => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[m]));
  const brl = v => v == null ? '—' : ('R$ ' + Number(v).toFixed(2).replace('.', ','));
  const msg = document.getElementById('ov-msg');
  let mode = 'sku';
  const selMap = new Map(); // source_product_id -> product object (multi-select across retailers)
  let selB = null;
  let reqA = 0, reqB = 0, reqC = 0;

  function showMsg(ok, text) {{
    msg.className = 'cn-msg' + (ok ? '' : ' err');
    msg.style.display = 'block';
    msg.textContent = text;
  }}

  function renderChosenA() {{
    const ca = document.getElementById('chosen-a');
    const items = [...selMap.values()];
    if (!items.length) {{
      ca.style.display = 'none';
      ca.innerHTML = '';
      return;
    }}
    ca.style.display = 'block';
    ca.innerHTML =
      '<strong>✓ ' + items.length + (items.length === 1 ? ' produto selecionado' : ' produtos selecionados') + '</strong> ' +
      '<small class="muted">(troque a rede acima para adicionar mais)</small>' +
      '<div class="ov-chips">' +
      items.map(p =>
        '<span class="ov-chip"><strong>' + esc(p.retailer) + '</strong> · ' + esc(p.product_name) +
        '<button type="button" data-rm-sp="' + p.source_product_id + '" title="Remover">×</button></span>'
      ).join('') +
      '</div>';
    document.querySelectorAll('#res-a .ov-opt').forEach(btn => {{
      btn.classList.toggle('selected', selMap.has(Number(btn.dataset.sp)));
    }});
  }}

  function renderMemberPills(members) {{
    if (!members || !members.length) return '';
    return '<div class="ov-ret-pills">' + members.map(m => {{
      const pTxt = m.min_unit_price != null && m.unit
        ? (brl(m.min_unit_price) + '/' + esc(m.unit))
        : (m.min_price != null ? brl(m.min_price) : '');
      return '<span class="ov-ret-pill">' + esc(m.retailer) + (pTxt ? ' <small>' + pTxt + '</small>' : '') + '</span>';
    }}).join('') + '</div>';
  }}

  function setMode(nextMode) {{
    mode = nextMode;
    document.querySelectorAll('.ov-kind-tabs button').forEach(b => b.classList.toggle('active', b.dataset.kind === mode));
    document.getElementById('b-sku-box').style.display = mode === 'sku' ? 'block' : 'none';
    document.getElementById('b-concept-box').style.display = mode === 'concept' ? 'block' : 'none';
    document.getElementById('title-b').textContent = mode === 'sku'
      ? '2. Produto equivalente de destino (com filtro por rede)'
      : '2. Conceito comparável (R$/kg · R$/L)';
  }}

  function renderChosenB() {{
    const cb = document.getElementById('chosen-b');
    if (!selB) {{
      cb.style.display = 'none';
      cb.innerHTML = '';
      return;
    }}
    cb.style.display = 'block';
    const pills = renderMemberPills(selB.members || []);
    const metaTxt = selB.meta ? (' <small class="muted">(' + esc(selB.meta) + ')</small>') : '';
    cb.innerHTML = '✓ Destino: <strong>' + esc(selB.target_name) + '</strong>' + metaTxt + pills;
  }}

  function refreshSummary() {{
    const preview = document.getElementById('ab-preview');
    const saveBtn = document.getElementById('ab-save');
    const mergeBtn = document.getElementById('ab-merge-self');
    const items = [...selMap.values()];
    const lockedItems = items.filter(p => p.identity_locked);
    const lockWarn = lockedItems.length
      ? '<div class="ov-warn">⚠️ ' + esc(lockedItems.map(p => p.retailer + ' · ' + p.product_name).join(', ')) +
        ' já possui vínculo manual. Salvar agora vai mover esse item para o novo destino (para somar novos mercados ao grupo dele, clique em <strong>+ Adicionar mercados</strong> na tabela abaixo).</div>'
      : '';
    mergeBtn.style.display = (mode === 'sku' && items.length >= 2) ? 'inline-flex' : 'none';
    if (items.length && selB) {{
      const leftTxt = items.length === 1
        ? ('<strong>' + esc(items[0].retailer) + '</strong> · ' + esc(items[0].product_name))
        : ('<strong>' + items.length + ' produtos</strong> (' + items.map(p => esc(p.retailer)).join(', ') + ')');
      preview.innerHTML =
        leftTxt +
        ' <span style="color:var(--green);font-weight:900">⟶</span> ' +
        '<strong>' + esc(selB.target_name) + '</strong>' +
        (mode === 'sku' ? ' <small class="muted">(' + esc(selB.meta || '') + ')</small>' : ' <span class="cn-badge lock">Conceito</span>') +
        lockWarn;
      saveBtn.disabled = false;
      saveBtn.textContent = items.length > 1
        ? ('🔒 Vincular ' + items.length + ' produtos permanentemente')
        : '🔒 Vincular permanentemente';
    }} else if (items.length) {{
      preview.innerHTML = '<strong>' + items.length + (items.length === 1 ? ' produto selecionado' : ' produtos selecionados') +
        '</strong> — escolha o <strong>Destino 2</strong> ao lado' +
        (mode === 'sku' && items.length >= 2 ? ' (ou clique em <strong>Unificar selecionados entre si</strong>).' : '.') +
        lockWarn;
      saveBtn.disabled = true;
      saveBtn.textContent = '🔒 Vincular permanentemente';
    }} else {{
      preview.innerHTML = 'Selecione <strong>1 ou mais produtos</strong> no lado 1 e o <strong>Destino 2</strong> para vincular tudo de uma vez.';
      saveBtn.disabled = true;
      saveBtn.textContent = '🔒 Vincular permanentemente';
    }}
  }}

  document.getElementById('chosen-a').addEventListener('click', ev => {{
    const rm = ev.target.closest('button[data-rm-sp]');
    if (!rm) return;
    selMap.delete(Number(rm.dataset.rmSp));
    renderChosenA();
    refreshSummary();
  }});

  document.getElementById('ab-merge-self').addEventListener('click', () => {{
    const items = [...selMap.values()];
    if (items.length < 2) return;
    // Choose the best anchor among selected: GTIN first, then highest retailer count.
    const sorted = [...items].sort((a, b) =>
      (Number(b.is_gtin) - Number(a.is_gtin)) || (b.retailers - a.retailers)
    );
    const anchor = sorted[0];
    selMap.delete(anchor.source_product_id);
    selB = {{
      target_key: anchor.identity_key,
      target_name: anchor.canonical_name || anchor.product_name,
      meta: anchor.retailer + (anchor.is_gtin ? ' · GTIN' : ''),
      members: anchor.group_retailers || []
    }};
    renderChosenB();
    renderChosenA();
    refreshSummary();
  }});

  document.querySelectorAll('.ov-kind-tabs button').forEach(btn => {{
    btn.addEventListener('click', () => {{
      setMode(btn.dataset.kind);
      selB = null;
      renderChosenB();
      refreshSummary();
    }});
  }});

  async function searchA() {{
    const q = (document.getElementById('q-a').value || '').trim();
    const ret = document.getElementById('ret-a').value || '';
    const box = document.getElementById('res-a');
    if (!q && !ret) {{ box.innerHTML = '<small class="muted">Escolha uma rede ou digite o nome.</small>'; return; }}
    const rid = ++reqA;
    box.innerHTML = '<small class="muted">Buscando…</small>';
    const qs = new URLSearchParams();
    if (q) qs.set('q', q);
    if (ret) qs.set('retailer', ret);
    qs.set('limit', '15');
    const res = await fetch('/canonical/api/products/pick?' + qs.toString());
    const data = await res.json();
    if (rid !== reqA) return;
    const items = data.products || [];
    if (!items.length) {{ box.innerHTML = '<small class="muted">Nenhum produto encontrado.</small>'; return; }}
    box.innerHTML = '';
    for (const p of items) {{
      const b = document.createElement('button');
      b.type = 'button';
      b.dataset.sp = String(p.source_product_id);
      b.className = 'ov-opt' + (selMap.has(p.source_product_id) ? ' selected' : '');
      const unitStr = p.unit_price != null ? (brl(p.unit_price) + '/' + esc(p.unit)) : brl(p.price);
      const lockBadge = p.identity_locked ? '<span class="cn-badge lock">🔒 já vinculado</span>' : '';
      const otherMembers = (p.group_retailers || []).filter(m => m.retailer_slug !== p.retailer_slug);
      const groupHtml = otherMembers.length
        ? ('<div class="ov-ret-pills"><small class="muted">Já junto com:</small>' +
           otherMembers.map(m => '<span class="ov-ret-pill">' + esc(m.retailer) + '</span>').join('') + '</div>')
        : '';
      b.innerHTML =
        '<div><strong>' + esc(p.product_name) + '</strong>' +
        '<div class="cn-sub"><span class="pill">' + esc(p.retailer) + '</span>' + lockBadge +
        '<small class="muted">' + esc(p.department) + ' · ' + brl(p.price) + ' (' + unitStr + ') · ' +
        (p.retailers === 1 ? 'órfão' : (p.retailers + ' redes')) + '</small></div>' + groupHtml + '</div>' +
        '<span class="cn-badge src">' + (selMap.has(p.source_product_id) ? '✓ Na lista' : '+ Adicionar') + '</span>';
      b.addEventListener('click', () => {{
        if (selMap.has(p.source_product_id)) {{
          selMap.delete(p.source_product_id);
          b.querySelector('.cn-badge').textContent = '+ Adicionar';
        }} else {{
          selMap.set(p.source_product_id, p);
          b.querySelector('.cn-badge').textContent = '✓ Na lista';
        }}
        renderChosenA();
        refreshSummary();
      }});
      box.appendChild(b);
    }}
  }}

  async function searchB() {{
    const q = (document.getElementById('q-b').value || '').trim();
    const ret = document.getElementById('ret-b').value || '';
    const box = document.getElementById('res-b');
    if (!q && !ret) {{ box.innerHTML = '<small class="muted">Escolha uma rede ou digite o nome.</small>'; return; }}
    const rid = ++reqB;
    box.innerHTML = '<small class="muted">Buscando…</small>';
    const qs = new URLSearchParams();
    if (q) qs.set('q', q);
    if (ret) qs.set('retailer', ret);
    qs.set('limit', '15');
    const res = await fetch('/canonical/api/coverage/targets?' + qs.toString());
    const data = await res.json();
    if (rid !== reqB) return;
    const items = data.targets || [];
    if (!items.length) {{ box.innerHTML = '<small class="muted">Nenhum produto equivalente encontrado.</small>'; return; }}
    box.innerHTML = '';
    for (const t of items) {{
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'ov-opt' + (selB && selB.target_key === t.identity_key ? ' selected' : '');
      const gtin = t.is_gtin ? '<span class="cn-badge gtin">GTIN</span>' : '';
      const unitStr = t.min_unit_price != null ? (brl(t.min_unit_price) + '/' + esc(t.unit)) : brl(t.min_price);
      const members = t.retailer_members || [];
      const retInfo = members.length
        ? (members.length + (members.length === 1 ? ' mercado' : ' mercados'))
        : (t.retailers > 1 ? (t.retailers + ' redes') : esc(t.sample_retailer));
      b.innerHTML =
        '<div><strong>' + esc(t.canonical_name) + '</strong>' +
        '<div class="cn-sub">' + gtin +
        '<small class="muted">' + retInfo + ' · ' + unitStr + ' · ' + esc(t.sample_name) + '</small></div>' +
        renderMemberPills(members) + '</div>' +
        '<span class="cn-badge src">Selecionar</span>';
      b.addEventListener('click', () => {{
        selB = {{ target_key: t.identity_key, target_name: t.canonical_name, meta: retInfo, members }};
        box.querySelectorAll('.ov-opt').forEach(el => el.classList.remove('selected'));
        b.classList.add('selected');
        renderChosenB();
        refreshSummary();
      }});
      box.appendChild(b);
    }}
  }}

  async function searchConcept() {{
    const q = (document.getElementById('q-concept').value || '').trim();
    const box = document.getElementById('res-concept');
    if (!q) {{ box.innerHTML = '<small class="muted">Digite o nome do conceito.</small>'; return; }}
    const rid = ++reqC;
    box.innerHTML = '<small class="muted">Buscando conceitos…</small>';
    const res = await fetch('/concepts/api/list?q=' + encodeURIComponent(q) + '&limit=10');
    const data = await res.json();
    if (rid !== reqC) return;
    const items = data.results || [];
    box.innerHTML = '';
    const pickConcept = (key, name, btn) => {{
      selB = {{ target_key: key, target_name: name, meta: 'Conceito', members: [] }};
      box.querySelectorAll('.ov-opt').forEach(el => el.classList.remove('selected'));
      btn.classList.add('selected');
      renderChosenB();
      refreshSummary();
    }};
    for (const c of items) {{
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'ov-opt';
      b.innerHTML =
        '<div><strong>' + esc(c.concept_name) + '</strong>' +
        '<div class="cn-sub"><span class="pill">' + esc(c.department) + '</span>' +
        '<small class="muted">' + c.retailers + ' redes · R$/' + esc(c.unit) + '</small></div></div>' +
        '<span class="cn-badge src">Selecionar</span>';
      b.addEventListener('click', () => pickConcept(c.concept_key, c.concept_name, b));
      box.appendChild(b);
    }}
    const createBtn = document.createElement('button');
    createBtn.type = 'button';
    createBtn.className = 'ov-opt';
    createBtn.innerHTML = '<div><strong>+ Usar novo conceito: "' + esc(q) + '"</strong></div><span class="cn-badge lock">Novo</span>';
    createBtn.addEventListener('click', () => pickConcept('', q, createBtn));
    box.appendChild(createBtn);
  }}

  document.getElementById('go-a').addEventListener('click', searchA);
  document.getElementById('q-a').addEventListener('keydown', e => {{ if (e.key === 'Enter') {{ e.preventDefault(); searchA(); }} }});
  document.getElementById('ret-a').addEventListener('change', () => {{ if (document.getElementById('q-a').value.trim()) searchA(); }});

  document.getElementById('go-b').addEventListener('click', searchB);
  document.getElementById('q-b').addEventListener('keydown', e => {{ if (e.key === 'Enter') {{ e.preventDefault(); searchB(); }} }});
  document.getElementById('ret-b').addEventListener('change', () => {{ if (document.getElementById('q-b').value.trim()) searchB(); }});

  document.getElementById('go-concept').addEventListener('click', searchConcept);
  document.getElementById('q-concept').addEventListener('keydown', e => {{ if (e.key === 'Enter') {{ e.preventDefault(); searchConcept(); }} }});

  document.getElementById('ab-save').addEventListener('click', async function() {{
    const items = [...selMap.values()];
    if (!items.length || !selB) return;
    this.disabled = true;
    this.textContent = 'Salvando ' + items.length + '…';
    const note = (document.getElementById('ab-note').value || '').trim();
    const dept = document.getElementById('ab-dept').value || '';
    const batch = items.map(p => ({{
      scope_type: 'source_product',
      source_product_id: p.source_product_id,
      override_kind: mode,
      target_key: selB.target_key,
      target_name: selB.target_name,
      target_department: dept,
      note: note || ('vínculo visual ' + p.retailer),
      locked: true
    }}));
    try {{
      const res = await fetch('/canonical/api/overrides/batch', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{ items: batch }})
      }});
      const out = await res.json();
      if (res.ok) {{
        showMsg(true, `${{out.saved}} vínculo(s) permanente(s) salvo(s). Recarregando…`);
        setTimeout(() => location.reload(), 600);
      }} else {{
        showMsg(false, out.detail || 'Erro ao salvar');
        this.disabled = false;
        refreshSummary();
      }}
    }} catch (e) {{
      showMsg(false, 'Falha de rede ao salvar');
      this.disabled = false;
      refreshSummary();
    }}
  }});

  // Modo avançado (chaves manuais / correção de peso)
  const scope = document.getElementById('ov-scope');
  const lblIk = document.getElementById('lbl-ik');
  const lblSp = document.getElementById('lbl-sp');
  function toggleScope() {{
    const isSp = scope.value === 'source_product';
    lblIk.style.display = isSp ? 'none' : 'block';
    lblSp.style.display = isSp ? 'block' : 'none';
  }}
  scope.addEventListener('change', toggleScope);
  toggleScope();
  document.getElementById('new-override').addEventListener('submit', async function(ev) {{
    ev.preventDefault();
    const body = Object.fromEntries(new FormData(this).entries());
    try {{
      const res = await fetch('/canonical/api/overrides', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(body)
      }});
      const out = await res.json();
      showMsg(res.ok, res.ok ? `Salvo (#${{out.id}}, ${{out.projected_listings}} listing(s) atualizados). Recarregando…` : (out.detail || 'Erro ao salvar'));
      if (res.ok) setTimeout(() => location.reload(), 600);
    }} catch (e) {{
      showMsg(false, 'Falha ao salvar');
    }}
  }});
  document.getElementById('ov-list').addEventListener('click', async function(ev) {{
    const addBtn = ev.target.closest('button[data-add-key]');
    if (addBtn) {{
      const kind = addBtn.dataset.addKind || 'sku';
      setMode(kind);
      const memNames = (addBtn.dataset.addMembers || '').split(' · ').filter(Boolean);
      selB = {{
        target_key: addBtn.dataset.addKey,
        target_name: addBtn.dataset.addName,
        meta: memNames.length ? (memNames.length + ' mercados já no grupo') : (kind === 'concept' ? 'Conceito' : 'SKU'),
        members: memNames.map(name => ({{ retailer: name }}))
      }};
      renderChosenB();
      refreshSummary();
      document.getElementById('pane-a').scrollIntoView({{ behavior: 'smooth', block: 'center' }});
      document.getElementById('q-a').focus();
      return;
    }}
    const btn = ev.target.closest('button[data-revoke]');
    if (!btn) return;
    const id = btn.dataset.revoke;
    const res = await fetch(`/canonical/api/overrides/${{id}}`, {{ method: 'DELETE' }});
    if (res.ok) location.reload();
  }});
}})();
</script>
"""
    return _shell("Vínculos manuais (Overrides)", "overrides", body)


def render_coverage_page(
    *,
    scoreboard: dict[str, Any],
    orphans: dict[str, Any],
    retailer: str | None,
    department: str | None,
    reason: str,
    query: str | None,
    reasons: tuple[tuple[str, str], ...],
) -> str:
    retailers_list = scoreboard.get("retailers") or []
    ret_cards = []
    for row in retailers_list:
        pct = float(row["cross_pct"] or 0.0)
        cls = "low" if pct < 45 else ("mid" if pct < 70 else "")
        active_cls = " active" if row["slug"] == retailer else ""
        params = [f"retailer={quote(row['slug'])}"]
        if department:
            params.append(f"department={quote(department)}")
        if reason and reason != "all":
            params.append(f"reason={quote(reason)}")
        if query:
            params.append(f"q={quote(query)}")
        href = "/canonical/coverage?" + "&".join(params)
        ret_cards.append(
            f'<a class="cov-ret{active_cls}" href="{href}">'
            f'<div class="cov-ret-top"><strong>{escape(row["name"])}</strong>'
            f'<span class="cov-ret-pct {cls}">{_br_pct(pct)}</span></div>'
            f'<div class="cov-bar"><i class="{cls}" style="width:{min(max(pct, 2), 100):.1f}%"></i></div>'
            f'<div class="cov-ret-meta"><span>{_br_int(row["matched_2plus"])} cruzados</span>'
            f'<span><strong>{_br_int(row["orphan_1"])}</strong> órfãos</span></div></a>'
        )

    ret_options = "".join(
        f'<option value="{escape(r["slug"])}"{" selected" if r["slug"] == retailer else ""}>'
        f'{escape(r["name"])} ({_br_int(r["orphan_1"])} órfãos · {_br_pct(r["cross_pct"])})</option>'
        for r in retailers_list
    )
    target_ret_options = "".join(
        f'<option value="{escape(r["slug"])}">{escape(r["name"])}</option>'
        for r in sorted(retailers_list, key=lambda x: x["name"])
    )
    reason_options = "".join(
        f'<option value="{escape(code)}"{" selected" if code == reason else ""}>'
        f"{escape(label)}</option>"
        for code, label in reasons
    )

    items = orphans.get("items") or []
    total_orphans = int(orphans.get("total") or 0)
    page = int(orphans.get("page") or 1)
    page_size = int(orphans.get("page_size") or 25)
    pages = max(1, (total_orphans + page_size - 1) // page_size)

    def page_url(target: int) -> str:
        params = [f"page={target}", f"size={page_size}"]
        if retailer:
            params.append(f"retailer={quote(retailer)}")
        if department:
            params.append(f"department={quote(department)}")
        if reason and reason != "all":
            params.append(f"reason={quote(reason)}")
        if query:
            params.append(f"q={quote(query)}")
        return "/canonical/coverage?" + "&".join(params)

    pager_links = []
    if page > 1:
        pager_links.append(f'<a href="{page_url(page - 1)}">←</a>')
    for target in range(max(1, page - 2), min(pages, page + 2) + 1):
        pager_links.append(
            f'<a class="{"active" if target == page else ""}" href="{page_url(target)}">{target}</a>'
        )
    if page < pages:
        pager_links.append(f'<a href="{page_url(page + 1)}">→</a>')

    cards_html = []
    for item in items:
        sp_id = item["source_product_id"]
        ik = item["identity_key"]
        ik_q = quote(ik, safe="")
        ref_html = (
            f'<span class="cn-badge ref">{escape(item["reference_store_badge"])}</span>'
            if item.get("reference_store_badge")
            else ""
        )
        gtin_html = (
            f'<span class="cn-badge gtin">EAN {escape(item["gtin"])}</span>'
            if item.get("gtin")
            else '<span class="cn-badge src">sem EAN</span>'
        )
        size_txt = _quantity(item["comparison_quantity"], item["base_unit"])
        price_txt = _brl(item["price"])
        unit_txt = _unit_price(item["unit_price"], item["unit"])
        orphan_dept = item["department"] or ""
        brand_badge = (
            f'<span class="cn-badge src">Marca: {escape(item["brand"])}</span>'
            if item.get("brand")
            else ""
        )
        ext_txt = f' · cód. {escape(item["external_id"])}' if item.get("external_id") else ""

        suggs_html = []
        for s in item.get("suggestions") or []:
            sc = int(s["score"])
            sc_cls = "hi" if sc >= 85 else ("mid" if sc >= 70 else "lo")
            s_gtin = '<span class="cn-badge gtin">GTIN</span>' if s.get("is_gtin") else ""
            s_unit = _unit_price(s["min_unit_price"], s["unit"])
            s_key_q = quote(s["identity_key"], safe="")
            members = s.get("members") or []
            multi_members = len(members) >= 2
            grp_btn_label = f"🔒 Vincular ao grupo ({len(members)})" if multi_members else "🔒 Vincular"

            def _render_member_row(
                m: dict[str, Any],
                *,
                o_dept: str = orphan_dept,
                o_sp_id: int = sp_id,
                is_multi: bool = multi_members,
            ) -> str:
                m_size = _quantity(m.get("comparison_quantity"), m.get("base_unit"))
                m_price = _brl(m.get("price"))
                m_unit = _unit_price(m.get("unit_price"), m.get("unit"))
                m_bits = [f'<strong class="price">{m_price}</strong>']
                if m_unit != "—":
                    m_bits.append(f"({m_unit})")
                if m_size != "—":
                    m_bits.append(escape(m_size))
                if m.get("brand"):
                    m_bits.append(f'Marca: {escape(m["brand"])}')
                if m.get("gtin"):
                    m_bits.append(f'EAN {escape(m["gtin"])}')
                m_dept = m.get("department") or ""
                if m_dept and o_dept and m_dept != o_dept:
                    m_bits.append(f'<span class="cov-dept-diff">{escape(m_dept)}</span>')
                elif m_dept:
                    m_bits.append(escape(m_dept))
                solo_btn = (
                    f'<button type="button" class="cov-solo-btn" '
                    f'title="Vincular apenas com {escape(m["retailer"])} (cria grupo limpo sem os demais mercados)" '
                    f'data-sp="{o_sp_id}" '
                    f'data-target-sp="{m["source_product_id"]}" '
                    f'data-target-name="{escape(m["product_name"])}" '
                    f'data-target-retailer="{escape(m["retailer"])}">'
                    f"🔒 Só com este</button>"
                    if is_multi
                    else ""
                )
                return (
                    f'<div class="cov-member-row">'
                    f'<div class="cov-member-info">'
                    f'<span class="ov-ret-pill">{escape(m["retailer"])}</span> '
                    f'<span class="cov-member-title">{escape(m["product_name"])}</span>'
                    f'<div class="cov-member-meta">{" · ".join(m_bits)}</div>'
                    f"</div>{solo_btn}</div>"
                )

            if members:
                visible_rows = "".join(_render_member_row(m) for m in members[:4])
                extra_rows = ""
                if len(members) > 4:
                    more_html = "".join(_render_member_row(m) for m in members[4:])
                    extra_rows = (
                        f'<details style="margin-top:2px"><summary class="muted" '
                        f'style="cursor:pointer;font-size:11.5px;font-weight:700">'
                        f"ver +{len(members) - 4} produto(s) neste grupo</summary>"
                        f'<div style="display:flex;flex-direction:column;gap:5px;margin-top:5px">{more_html}</div></details>'
                    )
                members_block = f'<div class="cov-members">{visible_rows}{extra_rows}</div>'
            else:
                members_block = ""

            suggs_html.append(
                f'<div class="cov-sugg">'
                f'<div class="cov-sugg-head">'
                f'<div class="cov-sugg-main">'
                f'<div class="cov-sugg-name"><a href="/canonical/{s_key_q}" target="_blank">'
                f'{escape(s["canonical_name"])}</a></div>'
                f'<div class="cn-sub">'
                f'<span class="cov-score {sc_cls}">{sc}%</span>'
                f"{s_gtin}"
                f'<small class="muted">{_br_int(s["retailers"])} redes · a partir de {s_unit}</small>'
                f"</div></div>"
                f'<button type="button" class="cov-link-btn" '
                f'data-sp="{sp_id}" '
                f'data-target-key="{escape(s["identity_key"])}" '
                f'data-target-name="{escape(s["canonical_name"])}" '
                f'data-orig-label="{escape(grp_btn_label)}">'
                f"{grp_btn_label}</button></div>"
                f"{members_block}</div>"
            )

        sugg_block = (
            f'<div class="cov-sugg-list">{"".join(suggs_html)}</div>'
            if suggs_html
            else '<p class="muted" style="font-size:12.5px;margin:0">Nenhuma sugestão automática forte — use a busca abaixo (com filtro de rede) para encontrar o produto exato.</p>'
        )

        cards_html.append(
            f'<article class="cov-item" data-sp="{sp_id}" data-ik="{escape(ik)}" data-dept="{escape(item["department"])}">'
            f"<div>"
            f'<div class="cn-sub">'
            f'<span class="pill">{escape(item["retailer"])}</span>'
            f'<span class="cn-badge src">{escape(item["department"])}</span>'
            f'<span class="cn-badge src">{escape(item["coverage_group"])}</span>'
            f"{brand_badge}{gtin_html}{ref_html}</div>"
            f'<div class="cov-orphan-title">{escape(item["product_name"])}</div>'
            f'<div class="cn-sub">'
            f'<strong class="price">{price_txt}</strong>'
            f'<small class="muted">({unit_txt} · {escape(size_txt)})</small>'
            f'<small class="muted">· {escape(item["store"])}{ext_txt}</small>'
            f'· <a href="/canonical/{ik_q}" style="color:var(--green);font-size:12px;font-weight:700">ver detalhe →</a>'
            f"</div>"
            f'<div class="cov-done"></div>'
            f"</div>"
            f"<div>"
            f'<div style="font-size:11px;font-weight:800;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin-bottom:6px">'
            f"Prováveis equivalentes nas outras redes</div>"
            f"{sugg_block}"
            f'<div class="cov-picker">'
            f'<select class="cov-target-ret" aria-label="Filtrar rede de destino">'
            f'<option value="">Qualquer rede</option>{target_ret_options}</select>'
            f'<input class="cov-target-q" type="search" placeholder="Buscar produto de destino nesta ou outra rede…">'
            f'<button type="button" class="cn-btn-sec cov-target-go">Buscar</button>'
            f"</div>"
            f'<div class="cov-picker-res"></div>'
            f"</div></article>"
        )

    empty = (
        '<div class="cn-card"><div class="empty-state">'
        "<strong>Nenhum produto órfão com esses filtros</strong>"
        "<p>Tente escolher outra rede, departamento ou termo de busca.</p></div></div>"
    )
    clear_link = (
        '<a class="cn-btn-sec" href="/canonical/coverage">Limpar filtros</a>'
        if (retailer or department or query or (reason and reason != "all"))
        else ""
    )

    retailer_label = next(
        (r["name"] for r in retailers_list if r["slug"] == retailer), retailer or ""
    )
    body = f"""
<section class="hero"><div><span class="eyebrow">Cobertura de cruzamento · vínculo permanente</span>
<h1>Cobertura &amp; Órfãos</h1>
<p>Veja o percentual de SKUs cruzados em 2+ redes por supermercado, filtre órfãos por rede, departamento ou nome,
e fixe o vínculo permanente (<code>source_product_id</code> com lock) em 1 clique — sem copiar nenhuma chave.</p></div></section>
<section class="metrics" aria-label="Resumo de cobertura">
<article><span>SKUs ativos</span><strong>{_br_int(scoreboard["total_skus"])}</strong>
<small>produtos canônicos com preço</small></article>
<article><span>Cruzados (2+ redes)</span><strong>{_br_int(scoreboard["matched_2plus"])}</strong>
<small>{_br_pct(scoreboard["cross_pct"])} do catálogo</small></article>
<article><span>Órfãos (só 1 rede)</span><strong>{_br_int(scoreboard["orphan_1"])}</strong>
<small>{_br_int(scoreboard["orphan_no_gtin_a"])} sem EAN A1/A2 · {_br_int(scoreboard["orphan_gtin"])} GTIN · {_br_int(scoreboard["orphan_review"])} revisão</small></article>
<article><span>Vínculos manuais (lock)</span><strong id="cov-lock-count">{_br_int(scoreboard["locked_sku_overrides"])}</strong>
<small><a href="/canonical/overrides" style="color:var(--green);font-weight:700">gerenciar overrides →</a></small></article>
</section>
<div style="font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin-bottom:8px">
Cobertura por rede (clique numa rede para filtrar os órfãos dela)</div>
<section class="cov-grid">{"".join(ret_cards)}</section>
<form class="cn-tools" method="get" action="/canonical/coverage">
<select name="retailer"><option value="">Todas as redes</option>{ret_options}</select>
<select name="department"><option value="">Todos os departamentos</option>{_dept_options(department)}</select>
<select name="reason">{reason_options}</select>
<input class="cn-search" type="search" name="q" placeholder="Filtrar órfão por nome, marca ou EAN…" value="{escape(query or "")}">
<button class="cn-btn" type="submit">Filtrar</button>
{clear_link}</form>
<p class="muted" style="font-size:13px;margin:-6px 0 14px">
Mostrando <strong>{_br_int(len(items))}</strong> de <strong>{_br_int(total_orphans)}</strong> produto(s) órfão(s)
{f' em <strong>{escape(retailer_label)}</strong>' if retailer else ''}
{f' · <strong>{escape(department)}</strong>' if department else ''}.</p>
<div id="cov-list">{"".join(cards_html) or empty}</div>
<nav class="cn-pager" aria-label="Paginação">{"".join(pager_links)}</nav>
<script>
(function() {{
  const list = document.getElementById('cov-list');
  const lockCountEl = document.getElementById('cov-lock-count');
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, m => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[m]));
  const brl = v => v == null ? '—' : ('R$ ' + Number(v).toFixed(2).replace('.', ','));

  async function linkPermanent(card, btn, targetKey, targetName) {{
    const spId = Number(card.dataset.sp);
    btn.disabled = true;
    const orig = btn.textContent;
    btn.textContent = 'Salvando…';
    try {{
      const res = await fetch('/canonical/api/overrides', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{
          scope_type: 'source_product',
          source_product_id: spId,
          override_kind: 'sku',
          target_key: targetKey,
          target_name: targetName,
          locked: true,
          note: 'vinculado via /canonical/coverage'
        }})
      }});
      const out = await res.json();
      if (!res.ok) {{
        alert(out.detail || 'Erro ao vincular');
        btn.disabled = false;
        btn.textContent = orig;
        return;
      }}
      card.classList.add('linked');
      const done = card.querySelector('.cov-done');
      done.style.display = 'flex';
      done.innerHTML =
        '<span>🔒 Vinculado permanentemente a <strong>' + esc(targetName) + '</strong></span>' +
        '<button type="button" class="cn-btn-danger cov-undo" data-oids="' + out.id + '">Desfazer</button>';
      btn.textContent = '✓ Vinculado';
      if (lockCountEl) {{
        const cur = parseInt((lockCountEl.textContent || '0').replace(/\\./g, ''), 10) || 0;
        lockCountEl.textContent = (cur + 1).toLocaleString('pt-BR');
      }}
    }} catch (e) {{
      alert('Falha de rede ao vincular');
      btn.disabled = false;
      btn.textContent = orig;
    }}
  }}

  async function linkIsolatedPair(card, btn, targetSpId, targetName, targetRetailer) {{
    const spId = Number(card.dataset.sp);
    btn.disabled = true;
    const orig = btn.textContent;
    btn.textContent = 'Salvando…';
    try {{
      const res = await fetch('/canonical/api/overrides/pair', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{
          orphan_source_product_id: spId,
          target_source_product_id: Number(targetSpId),
          target_name: targetName,
          note: 'vínculo isolado via /canonical/coverage'
        }})
      }});
      const out = await res.json();
      if (!res.ok) {{
        alert(out.detail || 'Erro ao vincular apenas com este produto');
        btn.disabled = false;
        btn.textContent = orig;
        return;
      }}
      card.classList.add('linked');
      const done = card.querySelector('.cov-done');
      done.style.display = 'flex';
      const idsAttr = (out.ids || []).join(',');
      const href = '/canonical/' + encodeURIComponent(out.target_key || '');
      done.innerHTML =
        '<span>🔒 Vinculado <strong>só com ' + esc(targetRetailer) + '</strong> · ' + esc(out.target_name || targetName) +
        ' <a href="' + href + '" target="_blank" style="color:var(--green);margin-left:4px">ver grupo →</a></span>' +
        '<button type="button" class="cn-btn-danger cov-undo" data-oids="' + esc(idsAttr) + '">Desfazer</button>';
      btn.textContent = '✓ Vinculado';
      if (lockCountEl) {{
        const cur = parseInt((lockCountEl.textContent || '0').replace(/\\./g, ''), 10) || 0;
        const inc = (out.ids || []).length || 2;
        lockCountEl.textContent = (cur + inc).toLocaleString('pt-BR');
      }}
    }} catch (e) {{
      alert('Falha de rede ao vincular');
      btn.disabled = false;
      btn.textContent = orig;
    }}
  }}

  async function undoLink(card, oidsStr) {{
    const ids = String(oidsStr || '').split(',').map(s => s.trim()).filter(Boolean);
    if (!ids.length) return;
    for (const oid of ids) {{
      const res = await fetch('/canonical/api/overrides/' + oid, {{ method: 'DELETE' }});
      if (!res.ok) {{ alert('Falha ao desfazer'); return; }}
    }}
    card.classList.remove('linked');
    const done = card.querySelector('.cov-done');
    done.style.display = 'none';
    done.innerHTML = '';
    card.querySelectorAll('.cov-link-btn').forEach(b => {{
      b.disabled = false;
      b.textContent = b.dataset.origLabel || '🔒 Vincular';
    }});
    card.querySelectorAll('.cov-solo-btn').forEach(b => {{
      b.disabled = false;
      b.textContent = '🔒 Só com este';
    }});
    if (lockCountEl) {{
      const cur = parseInt((lockCountEl.textContent || '1').replace(/\\./g, ''), 10) || 1;
      lockCountEl.textContent = Math.max(0, cur - ids.length).toLocaleString('pt-BR');
    }}
  }}

  function fmtQty(qty, baseUnit) {{
    if (qty == null || !baseUnit) return '';
    const v = Number(qty);
    if (baseUnit === 'g') return v >= 1000 ? ((v / 1000).toFixed(2).replace(/\\.?0+$/, '').replace('.', ',') + ' kg') : (Math.round(v) + ' g');
    if (baseUnit === 'ml') return v >= 1000 ? ((v / 1000).toFixed(2).replace(/\\.?0+$/, '').replace('.', ',') + ' L') : (Math.round(v) + ' ml');
    return v === 1 ? '1 un' : (v.toFixed(0) + ' un');
  }}

  function renderMemberRowHtml(card, m, multi) {{
    const orphanDept = card.dataset.dept || '';
    const bits = ['<strong class="price">' + brl(m.price) + '</strong>'];
    if (m.unit_price != null && m.unit) bits.push('(' + brl(m.unit_price) + '/' + esc(m.unit) + ')');
    const sz = fmtQty(m.comparison_quantity, m.base_unit);
    if (sz) bits.push(esc(sz));
    if (m.brand) bits.push('Marca: ' + esc(m.brand));
    if (m.gtin) bits.push('EAN ' + esc(m.gtin));
    if (m.department) {{
      bits.push(orphanDept && m.department !== orphanDept
        ? ('<span class="cov-dept-diff">' + esc(m.department) + '</span>')
        : esc(m.department));
    }}
    const soloBtn = multi
      ? ('<button type="button" class="cov-solo-btn" ' +
          'title="Vincular apenas com ' + esc(m.retailer) + ' (cria grupo limpo sem os demais mercados)" ' +
          'data-sp="' + esc(card.dataset.sp) + '" ' +
          'data-target-sp="' + esc(m.source_product_id) + '" ' +
          'data-target-name="' + esc(m.product_name) + '" ' +
          'data-target-retailer="' + esc(m.retailer) + '">🔒 Só com este</button>')
      : '';
    return '<div class="cov-member-row">' +
      '<div class="cov-member-info">' +
        '<span class="ov-ret-pill">' + esc(m.retailer) + '</span> ' +
        '<span class="cov-member-title">' + esc(m.product_name) + '</span>' +
        '<div class="cov-member-meta">' + bits.join(' · ') + '</div>' +
      '</div>' + soloBtn + '</div>';
  }}

  async function runTargetSearch(card) {{
    const q = (card.querySelector('.cov-target-q').value || '').trim();
    const ret = card.querySelector('.cov-target-ret').value || '';
    const box = card.querySelector('.cov-picker-res');
    if (!q && !ret) {{
      box.innerHTML = '<small class="muted">Digite o nome do produto ou escolha uma rede de destino.</small>';
      return;
    }}
    const reqId = (Number(card.dataset.req || 0) + 1);
    card.dataset.req = String(reqId);
    box.innerHTML = '<small class="muted">Buscando produtos…</small>';
    const qs = new URLSearchParams();
    if (q) qs.set('q', q);
    if (ret) qs.set('retailer', ret);
    if (card.dataset.ik) qs.set('exclude_identity_key', card.dataset.ik);
    qs.set('limit', '10');
    try {{
      const res = await fetch('/canonical/api/coverage/targets?' + qs.toString());
      const data = await res.json();
      if (Number(card.dataset.req) !== reqId) return;
      const targets = data.targets || [];
      if (!targets.length) {{
        box.innerHTML = '<small class="muted">Nenhum produto encontrado com esses filtros.</small>';
        return;
      }}
      box.innerHTML = targets.map(t => {{
        const gtin = t.is_gtin ? '<span class="cn-badge gtin">GTIN</span>' : '';
        const unitStr = t.min_unit_price != null ? (brl(t.min_unit_price) + '/' + esc(t.unit)) : brl(t.min_price);
        const prods = t.members || [];
        const multi = prods.length >= 2;
        const retInfo = prods.length
          ? (prods.length + (prods.length === 1 ? ' produto' : ' produtos'))
          : (t.retailers > 1 ? (t.retailers + ' redes') : esc(t.sample_retailer));
        const grpLabel = multi ? ('🔒 Vincular ao grupo (' + prods.length + ')') : '🔒 Vincular';
        const membersHtml = prods.length
          ? ('<div class="cov-members">' +
              prods.slice(0, 4).map(m => renderMemberRowHtml(card, m, multi)).join('') +
              (prods.length > 4
                ? ('<details style="margin-top:2px"><summary class="muted" style="cursor:pointer;font-size:11.5px;font-weight:700">ver +' +
                   (prods.length - 4) + ' produto(s) neste grupo</summary><div style="display:flex;flex-direction:column;gap:5px;margin-top:5px">' +
                   prods.slice(4).map(m => renderMemberRowHtml(card, m, multi)).join('') + '</div></details>')
                : '') +
             '</div>')
          : '';
        const href = '/canonical/' + encodeURIComponent(t.identity_key || '');
        return '<div class="cov-sugg">' +
          '<div class="cov-sugg-head">' +
            '<div class="cov-sugg-main">' +
              '<div class="cov-sugg-name"><a href="' + href + '" target="_blank">' + esc(t.canonical_name) + '</a></div>' +
              '<div class="cn-sub">' + gtin +
                '<span class="cn-badge src">' + esc(t.department || '') + '</span>' +
                '<small class="muted">' + retInfo + ' · a partir de ' + unitStr + '</small>' +
              '</div>' +
            '</div>' +
            '<button type="button" class="cov-link-btn" ' +
              'data-sp="' + esc(card.dataset.sp) + '" ' +
              'data-target-key="' + esc(t.identity_key) + '" ' +
              'data-target-name="' + esc(t.canonical_name) + '" ' +
              'data-orig-label="' + esc(grpLabel) + '">' + grpLabel + '</button>' +
          '</div>' + membersHtml + '</div>';
      }}).join('');
    }} catch (e) {{
      box.innerHTML = '<small class="muted">Erro na busca.</small>';
    }}
  }}

  list.addEventListener('click', function(ev) {{
    const linkBtn = ev.target.closest('button.cov-link-btn');
    if (linkBtn) {{
      const card = linkBtn.closest('.cov-item');
      linkPermanent(card, linkBtn, linkBtn.dataset.targetKey, linkBtn.dataset.targetName);
      return;
    }}
    const soloBtn = ev.target.closest('button.cov-solo-btn');
    if (soloBtn) {{
      const card = soloBtn.closest('.cov-item');
      linkIsolatedPair(
        card,
        soloBtn,
        soloBtn.dataset.targetSp,
        soloBtn.dataset.targetName,
        soloBtn.dataset.targetRetailer
      );
      return;
    }}
    const undoBtn = ev.target.closest('button.cov-undo');
    if (undoBtn) {{
      undoLink(undoBtn.closest('.cov-item'), undoBtn.dataset.oids || undoBtn.dataset.oid);
      return;
    }}
    const goBtn = ev.target.closest('button.cov-target-go');
    if (goBtn) {{
      runTargetSearch(goBtn.closest('.cov-item'));
    }}
  }});

  list.addEventListener('keydown', function(ev) {{
    if (ev.key === 'Enter' && ev.target.classList && ev.target.classList.contains('cov-target-q')) {{
      ev.preventDefault();
      runTargetSearch(ev.target.closest('.cov-item'));
    }}
  }});

  list.addEventListener('change', function(ev) {{
    if (ev.target.classList && ev.target.classList.contains('cov-target-ret')) {{
      const card = ev.target.closest('.cov-item');
      if ((card.querySelector('.cov-target-q').value || '').trim()) {{
        runTargetSearch(card);
      }}
    }}
  }});
}})();
</script>
"""
    return _shell("Cobertura & Órfãos", "coverage", body)
