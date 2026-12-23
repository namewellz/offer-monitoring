"""Server-rendered shopping list screens (index + builder).

Layout do builder (prioridade = os itens adicionados ficam na tela):
  1) abas + título
  2) tabela dos itens da lista (departamento · produto · unidade · detalhe,
     origem, quantidade SEMPRE visível com default 1, valor, obs)
  3) totalizador fixo
  4) seção "Adicionar itens" (busca abre resultados só ao digitar)
"""

from __future__ import annotations

import json
from html import escape
from typing import Any

from app.catalog.taxonomy import CANONICAL_DEPARTMENTS
from app.enrichment.dashboard import RETAILER_LABELS

_CSS = """
.addsec{background:#fff;border:1px solid var(--line);border-radius:14px;padding:14px;margin-top:4px}
.addsec h2{margin:0 0 10px;font-size:16px;color:var(--green)}
.tools{display:flex;flex-wrap:wrap;gap:10px;align-items:center;border:1px solid var(--line);border-radius:12px;padding:8px 10px;background:#fafcfb}
.review-search{flex:1 1 260px;display:flex;align-items:center;border:1px solid var(--line);border-radius:11px;padding:2px 4px 2px 12px;background:#fff}
.review-search input{border:0;outline:0;width:100%;padding:10px 6px;font-size:14px;background:transparent}
.pick{display:grid;gap:6px;max-height:360px;overflow:auto;background:#fff;border:1px solid var(--line);border-radius:12px;padding:8px;margin-top:10px}
.pick-row{display:flex;align-items:flex-start;gap:10px;padding:6px 8px;border-radius:8px;flex-wrap:wrap}
.pick-row:hover{background:#f2f7f4}
.pick-row .cat{flex:1;font-weight:700;font-size:14px;min-width:140px}
.pick-row .cat .dept{display:block;font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);font-weight:600;margin-top:3px}
.chiplink{border:1px solid var(--line);background:#f6f9f7;color:var(--green);border-radius:99px;padding:4px 10px;font-size:12px;cursor:pointer}
.chiplink:hover{background:var(--green);color:#fff}
.sli-table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:14px;overflow:hidden}
.sli-table th{text-align:left;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);padding:10px 12px;background:#fafcfb;border-bottom:1px solid var(--line)}
.sli-table td{padding:9px 12px;border-bottom:1px solid #eef2f0;font-size:13px;vertical-align:top}
.sli-table td .dept{display:inline-block;font-size:10px;text-transform:uppercase;letter-spacing:.08em;color:var(--green);background:#e7f3ee;border-radius:99px;padding:2px 8px}
.sli-item h4{margin:4px 0 4px;font-size:15px}
.uni{display:inline-block;font-size:11.5px;color:#51615a;background:#f1f6f3;border-radius:8px;padding:2px 8px;font-weight:600}
.uni .tipo{display:block;font-size:9px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);font-weight:700;margin-bottom:1px}
select.utype{padding:5px 7px;border:1px solid var(--line);border-radius:8px;font-size:12.5px;background:#fff;font-weight:700;color:#145c42}
.detail{display:block;font-size:11.5px;color:#5a6b63;margin-top:5px;line-height:1.35;max-width:420px}
input.qty{width:58px;padding:6px 8px;border:1px solid var(--line);border-radius:8px}
.qtywrap{display:flex;align-items:center;gap:6px;white-space:nowrap}
.qtywrap .uk{color:var(--muted);font-size:12px;font-weight:700}
select.src{padding:6px 8px;border:1px solid var(--line);border-radius:8px;min-width:170px;background:#fff}
input.note{width:96px;padding:5px 8px;border:1px solid var(--line);border-radius:8px;font-size:12px}
td.price{white-space:nowrap;text-align:right;font-variant-numeric:tabular-nums}
td.price b{font-size:15px;color:var(--green)}
td.price .pkg{display:block;font-size:10.5px;color:var(--muted);font-weight:600;text-align:right}
.del{color:var(--red);background:none;border:0;font-size:18px;cursor:pointer}
.totalbar{position:sticky;bottom:10px;background:var(--green);color:#fff;border-radius:14px;padding:13px 18px;display:flex;gap:18px;align-items:center;margin:14px 0;box-shadow:var(--shadow);flex-wrap:wrap}
.totalbar b{font-size:22px}
.totalbar .muted{color:#cfe8dd;font-weight:600}
.empty{background:#fff;border:1px dashed var(--line);border-radius:14px;padding:26px;text-align:center;color:var(--muted)}
.listcard{background:#fff;border:1px solid var(--line);border-radius:14px;padding:16px;display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}
.listcard a{color:var(--green);font-weight:700;text-decoration:none}
.hint{font-size:12px;color:var(--muted)}
.viewseg{display:flex;gap:8px;margin:14px 0 4px}
.viewseg button{border:1px solid var(--line);background:#fff;color:var(--muted);border-radius:99px;padding:7px 16px;font-size:13px;font-weight:700;cursor:pointer;transition:background .12s,color .12s}
.viewseg button.on{background:var(--green);color:#fff;border-color:var(--green)}
.mgroup{margin:12px 0;background:#fff;border:1px solid var(--line);border-radius:14px;overflow:hidden;box-shadow:var(--shadow)}
.mgroup-head{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:12px 16px;background:#f2f8f5;border-bottom:1px solid var(--line);flex-wrap:wrap}
.mgroup-head b{font-size:16px;color:var(--green)}
.mgroup-head .mcount{color:var(--muted);font-size:12px;font-weight:600;margin-left:6px}
.mgroup-head .msub{font-size:16px;font-weight:800;color:var(--green)}
.mgroup .sli-table{border:0;border-radius:0;box-shadow:none;margin:0}
.hero-actions{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.export-dlg{border:1px solid var(--line);border-radius:14px;padding:16px;width:min(680px,92vw);box-shadow:var(--shadow);background:#fff}
.export-dlg::backdrop{background:rgba(0,0,0,.45)}
.export-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}
.export-head b{font-size:16px;color:var(--green)}
.export-dlg textarea{width:100%;height:300px;resize:vertical;border:1px solid var(--line);border-radius:10px;padding:10px;font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:#fafcfb;color:#1c2b25;white-space:pre;box-sizing:border-box}
.export-actions{display:flex;gap:8px;justify-content:flex-end;margin-top:10px;flex-wrap:wrap}
@media(max-width:720px){.sli-table,.sli-table tbody,.sli-table tr,.sli-table td{display:block}.sli-table thead{display:none}.sli-table td{border-bottom:1px solid #eef2f0;padding:8px 12px}}
"""


def _brl(value: float | None) -> str:
    if value is None:
        return "—"
    return f"R$ {value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


_UNIT_TITLE = {
    "kg": "kg",
    "L": "litro",
    "un": "unidade",
    "pacote": "pacote",
    "embalagem": "embalagem",
}
_TIPO_TITLE = {
    "kg": "Kilo",
    "L": "Litro",
    "un": "Unidade",
    "pacote": "Pacote",
    "caixa": "Caixa",
    "embalagem": "Embalagem",
}


def _unit_title(unit: str) -> str:
    return _UNIT_TITLE.get(unit, unit)


def _forms_for(row_map: dict[str, Any], department: str, category: str) -> list[str]:
    """Unidades de venda disponíveis para um produto no catálogo."""
    prefix = f"{department}|{category}|"
    forms: list[str] = []
    for row_key in row_map:
        if row_key.startswith(prefix):
            form = row_key[len(prefix) :]
            if form not in forms:
                forms.append(form)
    return forms


def _unit_html(
    department: str, category: str, unit: str, label: str, row_map: dict[str, Any]
) -> str:
    """Rótulo da unidade. Para Hortifrúti o produto é a identidade e a unidade
    ('tipo': Kilo/Unidade/…) é um atributo trocável depois de adicionar."""
    if department == "Hortifruti":
        forms = _forms_for(row_map, department, category)
        if len(forms) > 1:
            options = "".join(
                f'<option value="{escape(form)}"'
                + (" selected" if form == unit else "")
                + f">{escape(_TIPO_TITLE.get(form, form))}</option>"
                for form in forms
            )
            return (
                "<span class='uni'><label class='tipo'>Tipo</label>"
                f"<select class='utype'>{options}</select></span>"
            )
    return f"<span class='uni'>{escape(_line_title(department, label, unit))}</span>"


def _line_title(department: str, label: str, unit: str) -> str:
    """Rótulo da unidade exibido no item: Açougue mostra a forma de venda;
    demais departamentos mostram 'por kg/L/unidade'."""
    if department == "Açougue":
        return f"{label} · {unit}"
    return f"por {_unit_title(unit)}"


def _page(title: str, inner: str) -> str:
    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#145c42"><title>{escape(title)}</title>
<link rel="stylesheet" href="/static/catalog.css?v=20260829-4">
<style>{_CSS}</style></head><body>
<header class="topbar"><div class="shell brandbar">
<a class="brand" href="/"><span class="brand-mark">OM</span><span>Offer Monitor</span></a>
<nav class="topnav"><a href="/">Início</a><a href="/catalog">Catálogo</a><a href="/catalog/updates">Atualizações</a></nav>
<span class="live"><i></i> Lista de compras</span></div></header>
<main class="shell">{inner}</main></body></html>"""


def _tabs(active: str) -> str:
    items = [
        ("cuts", "/catalog/cuts", "Comparativo R$/kg"),
        ("review", "/catalog/butcher-review", "Revisão"),
        ("categories", "/catalog/categories", "Categorias"),
        ("shopping", "/shopping-lists", "Lista"),
    ]
    links = "".join(
        f'<a href="{href}"{' class="active"' if key == active else ""}>{label}</a>'
        for key, href, label in items
    )
    return f'<nav class="view-tabs" aria-label="Visões">{links}</nav>'


def render_index(lists: list[dict[str, Any]]) -> str:
    cards = []
    for row in lists:
        cards.append(
            "<div class='listcard'><div>"
            f"<a href='/shopping-lists/{row['id']}'>{escape(row['name'])}</a>"
            f"<div class='hint'>{row['item_count']} item(ns)</div></div>"
            f"<form method='post' action='/shopping-lists/{row['id']}/delete' "
            "onsubmit=\"return confirm('Apagar esta lista?')\">"
            "<button class='del'>×</button></form></div>"
        )
    body = "".join(cards) or '<div class="empty">Nenhuma lista ainda — crie uma abaixo.</div>'
    inner = (
        _tabs("shopping")
        + "<section class='hero'><div><span class='eyebrow'>Lista de compras</span>"
        "<h1>Minhas listas</h1>"
        "<p>Cada item começa na fonte mais barata; você pode trocar a fonte item a item.</p>"
        "</div></section>" + "<div class='tools'><form method='post' action='/shopping-lists' "
        "style='display:flex;gap:8px;flex:1;flex-wrap:wrap'>"
        "<input style='flex:1;min-width:220px;padding:10px 12px;border:1px solid var(--line);"
        "border-radius:10px' name='name' required placeholder='Nome da nova lista…'>"
        "<button class='page-button' style='background:var(--green);color:#fff'>Criar lista</button>"
        "</form></div>" + body
    )
    return _page("Lista de compras", inner)


def render_builder(
    name: str,
    list_id: int,
    catalog: dict[str, dict[str, Any]],
    list_items: list[dict[str, Any]],
    catalog_pending: bool = False,
) -> str:
    # catalog = índice client-ready keyed "department|category|form", pré-computado
    # e cacheado em shop_catalog. A página embute APENAS as linhas da lista (mais
    # as formas alternativas da mesma categoria, para Hortifrúti trocar unidade),
    # nunca o catálogo inteiro.
    item_map: dict[str, dict[str, Any]] = {}
    prefixes = {
        f"{(it.get('department') or 'Açougue')}|{it['category']}|" for it in list_items
    }
    for key, info in catalog.items():
        if any(key.startswith(prefix) for prefix in prefixes):
            item_map[key] = info

    item_rows = [_item_row(it, item_map) for it in list_items]
    payload_rows = json.dumps(item_map, ensure_ascii=False)
    has_items = bool(item_rows)
    dept_opts = "<option value='all'>Todos os departamentos</option>" + "".join(
        f'<option value="{escape(d)}">{escape(d)}</option>' for d in CANONICAL_DEPARTMENTS
    )
    table = (
        "<table class='sli-table' id='sltable'>"
        "<thead><tr><th>Item (departamento · produto · unidade)</th>"
        "<th>Origem (onde comprar)</th><th>Qtd</th><th>Valor</th>"
        "<th>Obs</th><th></th></tr></thead>"
        f"<tbody id='items'>{''.join(item_rows)}</tbody></table>"
    )
    empty = (
        "<div class='empty' id='empty' style='"
        + ("display:none" if has_items else "")
        + "'>Nenhum item ainda — use a busca abaixo para adicionar.<br>"
        "Cada item entra com quantidade <b>1</b> (a caixa fica na tela para você ajustar).</div>"
    )
    viewseg = (
        "<div class='viewseg'>"
        "<button type='button' id='viewFlat' class='on'>Lista completa</button>"
        "<button type='button' id='viewMarket'>Por mercado</button>"
        "</div>"
    )
    inner = (
        _tabs("shopping")
        + "<section class='hero'><div><span class='eyebrow'>Lista de compras</span>"
        f"<h1>{escape(name)}</h1>"
        "<p>Fonte padrão: <b>mais barata</b>. Troque a origem item a item e ajuste a "
        "quantidade direto na linha.</p></div>"
        "<div class='hero-actions'>"
        "<button type='button' class='page-button' id='btnExport' "
        "style='background:var(--green);color:#fff'>📋 Exportar texto</button>"
        "<a class='page-button' href='/shopping-lists'>← listas</a></div></section>"
        + viewseg
        + table
        + empty
        + "<div id='grouped'></div>"
        + "<div class='totalbar'><span>Sua lista (fontes escolhidas)</span>"
        "<b id='total'>R$ 0,00</b><span class='muted'>menor preço possível: "
        "<b id='totalmin'>R$ 0,00</b></span></div>" + "<div class='addsec'><h2>Adicionar itens</h2>"
        "<div class='tools'>"
        "<select id='deptfilter' title='Filtrar por departamento' "
        "style='padding:8px 10px;border:1px solid var(--line);border-radius:9px;"
        "font-size:13px;background:#fff;max-width:220px'>" + dept_opts + "</select>"
        "<div class='review-search'><input id='search' type='search' "
        "placeholder='Buscar produto…'></div>"
        "<span class='hint' id='hint'></span></div>"
        "<div class='pick' id='pick' style='display:none'></div></div>"
        + _export_dialog()
    )
    return _page(f"Lista: {name}", inner) + _script(payload_rows, list_items, list_id, catalog_pending)


def _export_dialog() -> str:
    return (
        "<dialog id='exportDlg' class='export-dlg'>"
        "<div class='export-head'><b>Texto para WhatsApp</b>"
        "<button type='button' id='exportClose' class='del' title='Fechar'>×</button></div>"
        "<textarea id='exportText' readonly spellcheck='false'></textarea>"
        "<div class='export-actions'>"
        "<button type='button' id='exportCopy' class='page-button'>Copiar</button>"
        "<a id='exportWa' class='page-button' style='background:var(--green);color:#fff' "
        "target='_blank' rel='noopener' href='#'>Enviar no WhatsApp</a>"
        "<button type='button' id='exportClose2' class='page-button'>Fechar</button>"
        "</div></dialog>"
    )


def _item_row(it: dict[str, Any], row_map: dict[str, Any]) -> str:
    department = it.get("department") or "Açougue"
    key = f"{department}|{it['category']}|{it['form']}"
    info = row_map.get(key)
    sources = (info or {}).get("sources") or []
    unit = (info or {}).get("unit") or "kg"
    label = (info or {}).get("label") or it["form"]
    dept = (info or {}).get("department") or department

    chosen = it["retailer"] if it["retailer"] else None
    saved_retailer = it.get("retailer") or ""
    detail = ""
    if not sources:
        select_opts = '<option value="">—</option>'
    else:
        if chosen not in [s["slug"] for s in sources]:
            chosen = sources[0]["slug"]
        select_opts = "".join(
            f'<option value="{s["slug"]}"{" selected" if s["slug"] == chosen else ""}>'
            f"{escape(RETAILER_LABELS.get(s['slug'], s['slug']))} — {_brl(s['price'])}"
            f"/{escape(unit)}"
            "</option>"
            for s in sources
        )
        base = next((s for s in sources if s["slug"] == chosen), sources[0])
        detail_parts = []
        if base.get("store"):
            detail_parts.append(str(base["store"]))
        if base.get("sample"):
            detail_parts.append(str(base["sample"]))
        detail = escape(" · ".join(detail_parts))
    note = escape(it.get("note") or "")
    qty = float(it.get("qty") or 1)
    qty_s = f"{qty:g}"
    unit_html = _unit_html(dept, it["category"], unit, label, row_map)
    return (
        "<tr class='sli' data-id='" + str(it["id"]) + "' data-retailer=\"" + escape(saved_retailer) + "\">"
        f"<td><input type='hidden' class='deptv' value=\"{escape(dept)}\">"
        f"<input type='hidden' class='cat' value=\"{escape(it['category'])}\">"
        f"<input type='hidden' class='formv' value=\"{escape(it['form'])}\">"
        f"<span class='dept'>{escape(dept)}</span>"
        f"<div class='sli-item'><h4>{escape(it['category'])}</h4>"
        f"{unit_html}"
        f"<span class='detail'>{detail}</span></div></td>"
        f"<td><select class='src'>{select_opts}</select></td>"
        f"<td><div class='qtywrap'><input class='qty' type='number' min='1' step='1' "
        f"value=\"{qty_s}\"><span class='uk'>{escape(unit)}</span></div></td>"
        f"<td class='price'>—</td>"
        f"<td><input class='note' type='text' placeholder='obs.' value=\"{note}\"></td>"
        "<td><button class='del rm' type='button'>×</button></td></tr>"
    )


def _script(
    rows_json: str,
    list_items: list[dict[str, Any]],
    list_id: int,
    catalog_pending: bool = False,
) -> str:
    template = """<script>
(function(){
  const LIST_ID = @@LIST_ID@@;
  const ROWS = @@ROWS@@;
  const ITEMS = @@ITEMS@@;
  const CATALOG_PENDING = @@CATALOG_PENDING@@;
  const LABEL = {'arena-atacado':'Arena','goodbom':'GoodBom','atacadao':'Atacadão','savegnago':'Savegnago','davitta':'Davitta','assai':'Assaí','tenda':'Tenda','sao-vicente':'São Vicente','max-atacadista':'Max'};
  const fmt = v => 'R$ ' + Number(v).toLocaleString('pt-BR', {minimumFractionDigits:2, maximumFractionDigits:2});
  const key = (d,c,f) => d + '|' + c + '|' + f;
  const label = s => LABEL[s] || s;
  const UT = {'kg':'kg','L':'litro','un':'unidade','pacote':'pacote','embalagem':'embalagem'};
  const lineTitle = (d,lab,u) => d === 'Açougue' ? (lab + ' · ' + u) : ('por ' + (UT[u] || u));
  const TP = {'kg':'Kilo','L':'Litro','un':'Unidade','pacote':'Pacote','caixa':'Caixa','embalagem':'Embalagem'};
  const fold = s => (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
  let cats = {};
  let catList = [];
  function buildCats() {
    cats = {};
    for (const k in ROWS) { const [d,c] = k.split('|'); (cats[d + '|' + c] = cats[d + '|' + c] || []).push(k); }
    catList = Object.keys(cats).sort();
  }
  buildCats();
  function formsFor(d,c){ const fs=[]; for (const k of (cats[d + '|' + c] || [])){ const f=ROWS[k].form; if (fs.indexOf(f)<0) fs.push(f); } return fs; }
  const search = document.getElementById('search');
  const deptSel = document.getElementById('deptfilter');
  const pick = document.getElementById('pick');
  const hint = document.getElementById('hint');
  const empty = document.getElementById('empty');
  const tableEl = document.getElementById('sltable');
  const groupedEl = document.getElementById('grouped');
  const btnFlat = document.getElementById('viewFlat');
  const btnMarket = document.getElementById('viewMarket');
  let marketView = false;

  // Catálogo completo só é buscado quando o usuário usa a busca (nunca na página).
  let fullCatalogLoaded = false;
  let catalogLoading = false;
  let catalogWaiters = [];
  function ensureCatalog(after) {
    if (fullCatalogLoaded) { after(); return; }
    catalogWaiters.push(after);
    if (catalogLoading) return;
    catalogLoading = true;
    if (hint) hint.textContent = 'Carregando produtos…';
    fetch('/api/shopping/catalog')
      .then(r => { if (!r.ok) throw new Error('bad status'); return r.json(); })
      .then(data => {
        for (const k in data) { if (!(k in ROWS)) ROWS[k] = data[k]; }
        buildCats();
        fullCatalogLoaded = true;
        catalogLoading = false;
        const waiters = catalogWaiters; catalogWaiters = [];
        for (const fn of waiters) fn();
      })
      .catch(() => { catalogLoading = false; catalogWaiters = []; });
  }
  function onSearch() {
    const t = fold(search.value.trim());
    if (!t && deptSel.value === 'all') { pick.style.display = 'none'; pick.innerHTML = ''; hint.textContent = ''; return; }
    ensureCatalog(renderPick);
  }
  function refreshItems() {
    const byId = {};
    for (const it of ITEMS) byId[it.id] = it;
    for (const tr of [...document.querySelectorAll('#items tr.sli')]) {
      const src = byId[tr.dataset.id];
      if (!src) continue;
      const it = Object.assign({}, src);
      it.qty = parseFloat(tr.querySelector('input.qty').value) || it.qty || 1;
      it.note = tr.querySelector('input.note').value || it.note || '';
      const nt = makeRow(it);
      tr.replaceWith(nt);
      bindRow(nt);
    }
    if (marketView) renderGrouped();
    compute();
  }

  function renderPick() {
    const t = fold(search.value.trim());
    const dept = deptSel.value;
    if (!t && dept === 'all') { pick.style.display = 'none'; pick.innerHTML = ''; hint.textContent = ''; return; }
    const show = catList.filter(gk => {
      const [d,c] = gk.split('|');
      if (dept !== 'all' && d !== dept) return false;
      if (!t) return true;
      if (fold(c).includes(t)) return true;
      if (fold(d).includes(t)) return true;
      for (const k of cats[gk]) {
        const info = ROWS[k];
        if (fold(info.label).includes(t)) return true;
        if (info.terms && fold(info.terms).includes(t)) return true;
        if (info.sources.some(s => fold((s.sample||'') + ' ' + (s.store||'')).includes(t))) return true;
      }
      return false;
    });
    pick.innerHTML = '';
    const makeChip = (d,c,info) => {
      const src = info.sources[0];
      const chip = document.createElement('button'); chip.type = 'button'; chip.className = 'chiplink';
      chip.textContent = lineTitle(d, info.label, info.unit) + ' · ' + label(src.slug) + ' ' + fmt(src.price) + '/' + info.unit;
      chip.title = 'Adicionar com quantidade 1 (ajuste na linha)';
      chip.onclick = async () => {
        chip.disabled = true;
        try {
          const r = await fetch('/shopping-lists/' + LIST_ID + '/items', {
            method: 'POST', headers: {'Content-Type':'application/json'},
            body: JSON.stringify({department:d, category:c, form:info.form, retailer:src.slug, qty:1})
          });
          if (r.ok) { addItem(await r.json()); } else { alert('Falha ao adicionar'); }
        } catch (e) { alert('Falha ao adicionar'); }
        chip.disabled = false;
      };
      return chip;
    };
    for (const gk of show.slice(0, 30)) {
      const [d,c] = gk.split('|');
      const first = ROWS[cats[gk][0]];
      const row = document.createElement('div'); row.className = 'pick-row';
      const cat = document.createElement('span'); cat.className = 'cat';
      const dept = document.createElement('span'); dept.className = 'dept';
      dept.textContent = first.department;
      cat.appendChild(document.createTextNode(c)); cat.appendChild(dept);
      const forms = document.createElement('span'); forms.style.cssText = 'display:flex;gap:6px;flex-wrap:wrap;align-items:center';
      if (d === 'Hortifruti') {
        // produto canônico: adiciona direto; o tipo/unidade é escolhido na linha
        const ks = cats[gk];
        const defKey = ks.find(k => ROWS[k].form === 'kg') || ks[0];
        const def = ROWS[defKey];
        const chip = document.createElement('button'); chip.type = 'button'; chip.className = 'chiplink';
        chip.textContent = 'Adicionar (mais barato em ' + (TP[def.unit] || def.unit) + ')';
        chip.title = 'Adiciona o produto ' + c + ' (qtd 1). Depois você escolhe o tipo (kg/unidade/…) na linha.';
        chip.onclick = async () => {
          chip.disabled = true;
          try {
            const src = def.sources[0];
            const r = await fetch('/shopping-lists/' + LIST_ID + '/items', {
              method: 'POST', headers: {'Content-Type':'application/json'},
              body: JSON.stringify({department:d, category:c, form:def.form, retailer:src.slug, qty:1})
            });
            if (r.ok) { addItem(await r.json()); } else { alert('Falha ao adicionar'); }
          } catch (e) { alert('Falha ao adicionar'); }
          chip.disabled = false;
        };
        forms.appendChild(chip);
        if (ks.length > 1) {
          const defTipo = TP[def.unit] || def.unit;
          const alt = ks.map(k => (TP[ROWS[k].form] || ROWS[k].form)).filter(x => x !== defTipo);
          const note = document.createElement('span'); note.className = 'hint';
          note.textContent = 'tipo na linha: ' + alt.join(' / ');
          forms.appendChild(note);
        }
      } else {
        for (const k of cats[gk]) forms.appendChild(makeChip(d, c, ROWS[k]));
      }
      row.appendChild(cat); row.appendChild(forms); pick.appendChild(row);
    }
    pick.style.display = show.length ? 'block' : 'none';
    hint.textContent = show.length
      ? (show.length + (show.length > 30 ? '+' : '') + ' produto(s) — clique para adicionar (qtd 1)')
      : (t ? 'Nada encontrado para "' + search.value.trim() + '"' : 'Nenhuma categoria neste departamento.');
  }
  search.addEventListener('input', onSearch);
  deptSel.addEventListener('change', onSearch);

  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
  function makeRow(it) {
    const dept = it.department || 'Açougue';
    const info = ROWS[key(dept, it.category, it.form)];
    const sources = info ? info.sources : [];
    const unit = info ? info.unit : 'kg';
    const lab = info ? info.label : it.form;
    let chosen = it.retailer || (sources[0] ? sources[0].slug : '');
    if (sources.length && !sources.some(s => s.slug === chosen)) chosen = sources[0].slug;
    const opts = sources.map(s =>
      '<option value="' + esc(s.slug) + '"' + (s.slug === chosen ? ' selected' : '') + '>' +
      esc(label(s.slug)) + ' — ' + fmt(s.price) + '/' + unit + '</option>'
    ).join('') || '<option value="">—</option>';
    const base = sources.find(s => s.slug === chosen) || sources[0];
    const detParts = [];
    if (base && base.store) detParts.push(esc(base.store));
    if (base && base.sample) detParts.push(esc(base.sample));
    const qty = parseFloat(it.qty) || 1;
    let unitHtml = "<span class='uni'>" + esc(lineTitle(dept, lab, unit)) + "</span>";
    if (dept === 'Hortifruti') {
      const fs = formsFor(dept, it.category);
      if (fs.length > 1) {
        unitHtml = "<span class='uni'><label class='tipo'>Tipo</label><select class='utype'>" +
          fs.map(f => '<option value="' + esc(f) + '"' + (f === it.form ? ' selected' : '') + '>' + esc(TP[f] || f) + '</option>').join('') +
          "</select></span>";
      }
    }
    const tr = document.createElement('tr'); tr.className = 'sli'; tr.dataset.id = it.id;
    tr.innerHTML =
      "<td><input type='hidden' class='deptv' value='" + esc(dept) + "'>" +
      "<input type='hidden' class='cat' value='" + esc(it.category) + "'>" +
      "<input type='hidden' class='formv' value='" + esc(it.form) + "'>" +
      "<span class='dept'>" + esc(dept) + "</span>" +
      "<div class='sli-item'><h4>" + esc(it.category) + "</h4>" +
      unitHtml +
      "<span class='detail'>" + detParts.join(' · ') + "</span></div></td>" +
      "<td><select class='src'>" + opts + "</select></td>" +
      "<td><div class='qtywrap'><input class='qty' type='number' min='1' step='1' value='" + qty + "'><span class='uk'>" + esc(unit) + "</span></div></td>" +
      "<td class='price'>—</td>" +
      "<td><input class='note' type='text' placeholder='obs.' value=''></td>" +
      "<td><button class='del rm' type='button'>×</button></td>";
    return tr;
  }
  function bindRow(tr) {
    const id = tr.dataset.id;
    const ut = tr.querySelector('select.utype');
    if (ut) ut.addEventListener('change', async function(){
      if (this.disabled) return;
      this.disabled = true;
      try {
        const r = await fetch('/shopping-lists/items/' + id + '/unit', {
          method: 'POST', headers: {'Content-Type':'application/json'},
          body: JSON.stringify({form: this.value})
        });
        if (!r.ok) { alert('Falha ao trocar o tipo'); this.disabled = false; return; }
        const it = await r.json();
        if (String(it.id) !== String(id)) { location.reload(); return; }
        const info = ROWS[key(it.department, it.category, it.form)];
        if (info && info.sources[0]) it.retailer = info.sources[0].slug;
        persist(it.id, {retailer: it.retailer});
        const nt = makeRow(it);
        tr.replaceWith(nt);
        bindRow(nt);
        compute();
      } catch (e) { this.disabled = false; }
    });
    tr.querySelector('select.src').addEventListener('change', function(){ persist(id, {retailer: this.value}); if (marketView) renderGrouped(); compute(); });
    tr.querySelector('input.qty').addEventListener('input', function(){
      const s = (this.value || '').trim();
      if (s === '') return;                      // permite apagar para digitar
      const n = parseFloat(s.replace(',', '.'));
      if (Number.isNaN(n)) return;
      let i = Math.round(n);                     // quantidade inteira, sem decimal
      if (i < 1) i = 1;
      if (String(i) !== s.replace(',', '.')) this.value = String(i);
      persist(id, {qty: i});
      compute();
    });
    tr.querySelector('input.note').addEventListener('change', function(){ persist(id, {note: this.value}); });
    tr.querySelector('.rm').addEventListener('click', async function(){
      if (!confirm('Remover item?')) return;
      this.disabled = true;
      const r = await fetch('/shopping-lists/items/' + id + '/delete', {method:'POST'});
      if (r.ok) { tr.remove(); if (marketView) renderGrouped(); compute(); } else { this.disabled = false; alert('Falha ao remover'); }
    });
  }
  const tbody = document.getElementById('items');
  function setView(v) {
    marketView = v === 'market';
    if (btnFlat) btnFlat.classList.toggle('on', !marketView);
    if (btnMarket) btnMarket.classList.toggle('on', marketView);
    if (!marketView) {
      for (const tr of [...groupedEl.querySelectorAll('tr.sli')]) tbody.appendChild(tr);
      groupedEl.innerHTML = '';
      groupedEl.style.display = 'none';
    } else {
      renderGrouped();
    }
    compute();
  }
  function renderGrouped() {
    if (!marketView) return;
    for (const tr of [...groupedEl.querySelectorAll('tr.sli')]) tbody.appendChild(tr);
    groupedEl.innerHTML = '';
    const rows = [...document.querySelectorAll('#items tr.sli')];
    const groups = {};
    for (const tr of rows) {
      const sel = tr.querySelector('select.src');
      const slug = sel ? (sel.value || '_none') : '_none';
      (groups[slug] = groups[slug] || []).push(tr);
    }
    const slugs = Object.keys(groups).sort((a, b) => {
      if (a === '_none') return 1;
      if (b === '_none') return -1;
      return label(a).localeCompare(label(b), 'pt-BR');
    });
    for (const slug of slugs) {
      const sec = document.createElement('section'); sec.className = 'mgroup'; sec.dataset.slug = slug;
      const head = document.createElement('div'); head.className = 'mgroup-head';
      const name = (slug === '_none' || slug === '') ? 'Sem mercado' : label(slug);
      head.innerHTML = '<div><b>' + esc(name) + '</b> <span class="mcount"></span></div><span class="msub">R$ 0,00</span>';
      const tbl = document.createElement('table'); tbl.className = 'sli-table';
      const tb = document.createElement('tbody');
      for (const tr of groups[slug]) tb.appendChild(tr);
      tbl.appendChild(tb); sec.appendChild(head); sec.appendChild(tbl);
      groupedEl.appendChild(sec);
    }
    groupedEl.style.display = rows.length ? '' : 'none';
    if (tableEl) tableEl.style.display = 'none';
  }
  function addItem(it) {
    const d = it.department || 'Açougue';
    const k = key(d, it.category, it.form);
    let existing = null;
    for (const tr of document.querySelectorAll('#items tr.sli, #grouped tr.sli')) {
      const td = tr.querySelector('.deptv').value;
      const tc = tr.querySelector('.cat').value;
      const tf = tr.querySelector('.formv').value;
      const same = d === 'Hortifruti'
        ? (td === d && tc === it.category)
        : key(td, tc, tf) === k;
      if (same) { existing = tr; break; }
    }
    if (existing) {
      if (d === 'Hortifruti' && existing.querySelector('.formv').value !== it.form) {
        // mesmo produto já está na lista com outro tipo: não duplica, foca a linha
        existing.scrollIntoView({block: 'center'});
        existing.style.outline = '2px solid var(--green)';
        setTimeout(() => { existing.style.outline = ''; }, 900);
        return;
      }
      existing.querySelector('input.qty').value = parseFloat(it.qty) || 1;
      const sel = existing.querySelector('select.src');
      if (sel.querySelector('option[value="' + it.retailer + '"]')) sel.value = it.retailer;
    } else {
      const tr = makeRow(it);
      tbody.appendChild(tr);
      bindRow(tr);
    }
    search.value = ''; renderPick();
    if (marketView) renderGrouped();
    compute();
  }
  function compute() {
    const rows = [...document.querySelectorAll('#items tr.sli, #grouped tr.sli')];
    let total = 0, totalmin = 0;
    for (const tr of rows) {
      const d = tr.querySelector('.deptv').value;
      const c = tr.querySelector('.cat').value, f = tr.querySelector('.formv').value;
      const info = ROWS[key(d,c,f)];
      if (!info) continue;
      const sel = tr.querySelector('select.src');
      const src = info.sources.find(s => s.slug === sel.value) || info.sources[0];
      const qty = parseFloat(tr.querySelector('input.qty').value) || 1;
      total += (src ? src.price : 0) * qty;
      totalmin += (info.sources[0] ? info.sources[0].price : 0) * qty;
      const det = tr.querySelector('.detail');
      if (det) {
        const parts = [];
        if (src && src.store) parts.push(src.store);
        if (src && src.sample) parts.push(src.sample);
        det.textContent = parts.join(' · ');
      }
      const priceEl = tr.querySelector('.price');
      if (priceEl) {
        const pkg = info.sources.find(s => s.slug === sel.value) || info.sources[0];
        priceEl.innerHTML = src
          ? '<b>' + fmt(src.price * qty) + '</b><span class="pkg">' + fmt(pkg ? pkg.price : src.price) + '/' + info.unit + '</span>'
          : '—';
      }
    }
    document.getElementById('total').textContent = fmt(total);
    document.getElementById('totalmin').textContent = fmt(totalmin);
    if (empty) empty.style.display = rows.length ? 'none' : 'block';
    if (!marketView) {
      if (tableEl) tableEl.style.display = rows.length ? '' : 'none';
      if (groupedEl) groupedEl.style.display = 'none';
    } else {
      if (tableEl) tableEl.style.display = 'none';
      if (groupedEl) groupedEl.style.display = rows.length ? '' : 'none';
      const subs = {};
      for (const tr of rows) {
        const d = tr.querySelector('.deptv').value, c = tr.querySelector('.cat').value, f = tr.querySelector('.formv').value;
        const info = ROWS[key(d, c, f)]; if (!info) continue;
        const sel = tr.querySelector('select.src');
        const src = info.sources.find(s => s.slug === sel.value) || info.sources[0];
        const qty = parseFloat(tr.querySelector('input.qty').value) || 1;
        const slug = sel ? (sel.value || '_none') : '_none';
        subs[slug] = (subs[slug] || 0) + (src ? src.price : 0) * qty;
      }
      for (const sec of groupedEl.querySelectorAll('.mgroup')) {
        const slug = sec.dataset.slug;
        const n = sec.querySelectorAll('tr.sli').length;
        const cnt = sec.querySelector('.mcount'); if (cnt) cnt.textContent = n + (n === 1 ? ' item' : ' itens');
        const sub = sec.querySelector('.msub'); if (sub) sub.textContent = fmt(subs[slug] || 0);
      }
    }
  }
  async function persist(id, payload) {
    try {
      await fetch('/shopping-lists/items/' + id, {
        method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
      });
    } catch (e) {}
  }
  // ---- Exportar texto (WhatsApp) ----
  const exportDlg = document.getElementById('exportDlg');
  const exportText = document.getElementById('exportText');
  const exportWa = document.getElementById('exportWa');
  function buildExportText() {
    const rows = [...document.querySelectorAll('#items tr.sli, #grouped tr.sli')];
    const listName = ((document.querySelector('.hero h1') || {}).textContent || '').trim() || 'Lista de compras';
    const dateStr = new Date().toLocaleDateString('pt-BR');
    const markets = {};
    const order = [];
    let grandTotal = 0;
    for (const tr of rows) {
      const d = tr.querySelector('.deptv').value;
      const c = tr.querySelector('.cat').value;
      const f = tr.querySelector('.formv').value;
      const info = ROWS[key(d, c, f)];
      const sel = tr.querySelector('select.src');
      const slug = sel ? (sel.value || '_none') : '_none';
      const src = info ? (info.sources.find(s => s.slug === slug) || info.sources[0]) : null;
      const qty = parseFloat(tr.querySelector('input.qty').value) || 1;
      const note = (tr.querySelector('input.note') || {}).value || '';
      const unit = info ? info.unit : 'kg';
      const price = src ? src.price : 0;
      const sub = price * qty;
      grandTotal += sub;
      const marketName = (slug === '_none' || slug === '') ? 'Sem mercado' : label(slug);
      if (!markets[marketName]) { markets[marketName] = {items: [], total: 0}; order.push(marketName); }
      const qtyTxt = String(qty).replace('.', ',');
      let line = '• ' + c;
      if (d === 'Açougue' && info && info.label) line += ' (' + info.label + ')';
      line += ' — ' + qtyTxt + ' ' + unit + ' x ' + fmt(price) + ' = ' + fmt(sub);
      if (note) line += ' [obs: ' + note + ']';
      if (src && (src.store || src.sample)) line += '\\n  ' + [src.store, src.sample].filter(Boolean).join(' · ');
      markets[marketName].items.push(line);
      markets[marketName].total += sub;
    }
    order.sort((a, b) => a === 'Sem mercado' ? 1 : (b === 'Sem mercado' ? -1 : a.localeCompare(b, 'pt-BR')));
    const out = [];
    out.push('🛒 *' + listName + '*');
    out.push('_Lista de compras · ' + dateStr + '_');
    out.push('');
    if (!order.length) {
      out.push('Nenhum item na lista.');
    } else {
      for (const m of order) {
        const g = markets[m];
        out.push('🏪 *' + m + '* — ' + g.items.length + (g.items.length === 1 ? ' item' : ' itens') + ' — ' + fmt(g.total));
        for (const ln of g.items) out.push(ln);
        out.push('');
      }
      out.push('💵 *Total estimado: ' + fmt(grandTotal) + '*');
    }
    return out.join('\\n');
  }
  function openExport() {
    const text = buildExportText();
    exportText.value = text;
    exportWa.href = 'https://api.whatsapp.com/send?text=' + encodeURIComponent(text);
    if (exportDlg.showModal) exportDlg.showModal(); else exportDlg.setAttribute('open', '');
  }
  function closeExport() { if (exportDlg.close) exportDlg.close(); else exportDlg.removeAttribute('open'); }
  document.getElementById('btnExport').addEventListener('click', openExport);
  document.getElementById('exportClose').addEventListener('click', closeExport);
  document.getElementById('exportClose2').addEventListener('click', closeExport);
  const exportCopyBtn = document.getElementById('exportCopy');
  exportCopyBtn.addEventListener('click', async function(){
    try { await navigator.clipboard.writeText(exportText.value); }
    catch (e) { exportText.select(); try { document.execCommand('copy'); } catch (e2) {} }
    exportCopyBtn.textContent = 'Copiado ✓';
    setTimeout(() => { exportCopyBtn.textContent = 'Copiar'; }, 1500);
  });
  exportDlg.addEventListener('click', function(e){ if (e.target === exportDlg) closeExport(); });
  for (const tr of [...document.querySelectorAll('#items tr.sli')]) bindRow(tr);
  if (btnFlat && btnMarket && groupedEl) {
    btnFlat.addEventListener('click', () => setView('flat'));
    btnMarket.addEventListener('click', () => setView('market'));
  }
  if (CATALOG_PENDING) ensureCatalog(refreshItems);
  else { compute(); renderPick(); }
})();
</script>"""
    items_json = json.dumps(list_items, ensure_ascii=False)
    pending_json = "true" if catalog_pending else "false"
    return (
        template.replace("@@LIST_ID@@", str(list_id))
        .replace("@@ROWS@@", rows_json)
        .replace("@@ITEMS@@", items_json)
        .replace("@@CATALOG_PENDING@@", pending_json)
    )
