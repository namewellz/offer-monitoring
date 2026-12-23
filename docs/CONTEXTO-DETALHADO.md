# Contexto detalhado — como o Offer Monitoring funciona

> Gerado em 22/12/2026 a partir do código em `app/`, dos documentos em `docs/`
> e das notas de memória do repositório. Este documento consolida: arquitetura,
> regras definidas, como é feita a comparação de produtos, a ordem do pipeline
> e onde cada coisa "reflete" (tabela, arquivo, tela, job ou comando).

Documentos relacionados: `PROJECT-CONTEXT.md`, `CONTEXTO-PROJETO.md`,
`ARQUITETURA-CATALOGO-V3.md`, `V2-LLM-FIRST-CANONICAL-SPEC.md`,
`CATALOG-COLLECTION-AND-ENRICHMENT.md`, `DATABASE-ERD.md`.

---

## 1. Objetivo e escopo

Monitor centralizado de **catálogos, preços e ofertas** de supermercados
(região Campinas/Hortolândia-SP, com referências regionais quando não há filial
na região). Dois fluxos convivem:

1. **Catálogos estruturados** — o fluxo principal (painel `/catalog`): coleta
   APIs/e-commerces, normaliza, persiste uma "fotografia datada" de produtos e
   preços e alimenta busca, ofertas, variações e lista de compras.
2. **Encartes e extração visual** — fluxo original: descobre encartes, guarda
   imagens em `/data`, permite revisão em `/annotation` e extrai com Qwen3-VL
   via Ollama (desabilitado na Oracle; `ollama=false` é esperado lá).

O foco operacional é Hortolândia/SP. Quando uma fonte não tem a filial da
região, a loja de referência é registrada explicitamente, sem fingir que o
preço é de Hortolândia.

---

## 2. Arquitetura em camadas (o pipeline de catálogo)

```text
Scheduler (APScheduler, cron 0 6,14,22 America/Sao_Paulo)
        ↓ enfileira 12 redes
Redis/RQ (fila "flyers", lock por rede, deduplicação)
        ↓
Worker → run_catalog_collection
        ↓
Coletor da fonte (client) → API/site do supermercado
        ↓
write_catalog: JSON em /data/catalog/<rede>  (artefato de auditoria)
        ↓
persist → ingest_catalog_v2  (transação: run + produto + versão + listing + período)
        ↓
enqueue_post_collection → [normalize_new] + [classify_new]
        ↓
Projeção canônica (store_listings) + agregado canonical_products
        ↓
Telas: /catalog, /canonical, /catalog/produce-prices, lista de compras…
```

**Processos** (monólito modular; mesma base de código em processos separados):
`api` (rotas HTTP + painel), `worker` (coleta), `scheduler` (cria tarefas por
SLA/freshness). Os planos de interpretação/resolução LLM-first e de projeção
ainda não são processos separados em produção (ver §7).

**Fila e concorrência** (`app/jobs/tasks.py`, `app/jobs/queue.py`): tudo usa a
fila RQ `flyers`. Há um lock por rede (`catalog:{slug}`) e deduplicação por
chave — pedidos repetidos enquanto a rede está na fila ou em execução reutilizam
o job. O ambiente tem um worker: as redes são processadas em sequência.

---

## 3. Fontes (12 redes)

Configuração em `app/catalog/v2/registry.py` (`CATALOG_SOURCES`,
`TARGET_DEFAULTS`). Coletores em `app/catalog/*.py`; o mapeamento
coletor→persistência está em `app/jobs/tasks.py` (`CATALOG_COLLECTORS`).

| Slug | Provider | Plataforma | Filial/referência |
|---|---|---|---|
| `arena-atacado` | `arena-api` | Demandware `Search-UpdateGrid` | catálogo público |
| `goodbom` | `goodbom-api` | GraphQL Mercafácil | loja 2 Hortolândia (CEP 13184-222) |
| `atacadao` | `atacadao-app-api` | App (in-store offers) | filiais Campinas |
| `savegnago` | `savegnago-vtex-api` | VTEX | LJ55 Hortolândia (CEP 13184-222) |
| `davitta` | `davita-mobilesim-api` | MobileSIM autenticada | Loja 04 Monte Mor (`store_id=101`) |
| `assai` | `assai-authenticated-api` | APIs Meu Assaí | Hortolândia (store 175/code 173) |
| `tenda` | `tenda-public-api` | API pública | CT39 Hortolândia (branch 46) |
| `sao-vicente` | `saovicente-demandware-api` | Demandware | loja 018 Hortolândia |
| `max-atacadista` | `max-public-api` | Grupo Muffato | Campinas (`cod_store=141`) |
| `dalben` | `dalben-vipcommerce-api` | VIPCommerce | Campinas |
| `spani` | `spani-vipcommerce-api` | VIPCommerce | Campinas |
| `pague-menos` | `paguemenos-convertiez-api` | Convertiez/VTEX FastStore | loja 16 Rosolém |

Coletores multi-loja expõem `collect_all()` (um catálogo por filial física); os
de loja única mantêm `collect()`.

---

## 4. Modelo de dados v2 (papéis das tabelas)

Definição em `app/db/models_v2.py`. Princípio central (v3): **toda leitura lê
estado corrente denormalizado; todo histórico é append-only; tudo é derivado na
escrita, nunca na leitura.**

| Tabela | Papel |
|---|---|
| `catalog_sources` | namespace técnico da fonte (código + provider + URL) |
| `collection_targets` | alvo de coleta = fonte × filial/seller/CEP (chave `target_key`) |
| `collection_runs` | execução de uma coleta (manifesto: status, contagens, páginas, erros) |
| `collection_run_errors` | erros por escopo de uma execução |
| `source_products` | produto da fonte, chave lógica `(source_id, external_id)` |
| `source_product_versions` | versão imutável do produto (abre quando `raw_hash` muda); `department` derivado aqui uma única vez |
| `store_listings` | **read model**: 1 linha corrente por `(target, produto)` com todos os campos derivados (departamento, nome, marca, GTIN, rede, loja, preços, is_offer, variação, identidade canônica) |
| `price_periods` | **histórico imutável** de preço, particionado por `HASH(store_listing_id)` (16 partições); append-only, nunca DELETE |
| `normalized_product_versions` | saída do normalizador canônico (match_key, tamanho, pack, grupo de cobertura…) |
| `canonical_products` | **agregado da lista canônica**: 1 linha por `identity_key` |
| `product_concepts` / `product_variants` / `trade_items` / `trade_item_identifiers` / `product_resolutions` | tabelas da resolução LLM-first (criadas, **vazias** em produção — ver §7) |
| `brands` / `brand_aliases` / `invalid_brands` | dicionário de marcas (migração 0016, ainda vazias) |
| legado `catalog_price_observations` | **congelado** (~30,6 M linhas, 10,1 GB); dual-write desligado (`LEGACY_CATALOG_WRITE_ENABLED=false`) |

O que era derivado na leitura (departamento, contagem, filtro em Python) passou
a ser materializado na escrita — foi isso que levou `/catalog` de ~13 s para
~0,5–0,9 s (detalhes e números em `ARQUITETURA-CATALOGO-V3.md`).

---

## 5. Regras definidas

### 5.1 Taxonomia de departamentos — `app/catalog/taxonomy.py`

15 departamentos canônicos (`Açougue`, `Bebidas`, `Bazar e Utilidades`,
`Congelados`, `Doces e Sobremesas`, `Frios e Laticínios`, `Higiene`,
`Hortifruti`, `Limpeza`, `Mercearia`, `Padaria`, `Peixaria`, `Pet Shop`,
`Saudáveis e Orgânicos`, `Outros`).

`canonical_department(categories, product_name)`:
1. primeiro casa as **categorias da fonte** (`_SOURCE_RULES`, ordenadas da mais
   específica para a mais ampla);
2. senão, casa o **nome do produto** (`_PRODUCT_RULES`);
3. senão, `Outros`.

É determinístico e reaplicável: `python -m app.cli reclassify-catalog`. O
departamento é calculado **uma vez** na criação da `source_product_versions` e
copiado para o read model — nunca recalculado na leitura.

### 5.2 Normalizador canônico — `app/canonical/normalize.py` (`canon-3.0`)

Puro (sem rede, sem LLM, sem banco). Regras `r1`–`r5`, `q1`–`q10` e correções
`c1`–`c7`:

- **r1/r1k/r1u**: tamanho implícito (kg/granel → `1000g`; `1un`).
- **r2**: departamentos sem marca (Hortifruti, Açougue, Peixaria, Padaria,
  Bazar) + ovos/granel → marca "não importa".
- **r3**: inferência de marca por dicionário do corpus.
- **r4**: pacotes "leve X pague Y", "X por Y", tamanho do multiplicador.
- **r5**: fallback de core quando só há marca.
- **q1–q10**: dimensões (`cm`/volts/tamanho) não viram preço unitário; dúzia e
  contagens viram pack; promoções "grátis" e "% desc" são removidas; ovos de
  páscoa não são ovos; rótulos com `|` em bebidas ganham "ml"; kit com 2 marcas
  não ganha marca; etc.
- **c1–c7**: `Original`/`Flores e Vegetais` são marcas reais; `YOPRO/PRO+`,
  faixas `350g-370g`, `30CP`; kit multi-marca; `Porta Ovos Duzia` não é ovo nem
  dúzia; `Lo'r`→`L'Or`; ruído de departamento (`dept_noise`); Dalben/Davitta não
  têm campo de marca.

A extração de tamanho cuida para **não** usar `rstrip('0')` (bug 500g→5g
corrigido) e usa `:g` para formatar.

### 5.3 Identidade canônica e grupos de cobertura — `assign_groups`

Chave de linha (`match_key`) usada para comparar:

```text
match_key = "{brand_key}|{core}|{size}|{qty}"
```

`core` = nome sem marca/sem stopwords/sem números, tokens ordenados e únicos.
`qty` = pack_qty ou unit_count. O grupo de cobertura depende de **casamentos
cross-rede** (o corpus inteiro é normalizado em memória):

| Grupo | Significado | Comparável? |
|---|---|---|
| **A1** | mesmo GTIN **ou** mesmo `match_key` em ≥ 2 redes | sim (automático) |
| **A2** | marca+size+core ok, sem conflito, marca da fonte ou "não importa" | sim |
| B1 | marca **inferida** (não veio da fonte) | revisão |
| B2 | tamanho conflitante ou multi-tamanho | revisão |
| B3 | marca sem tamanho | revisão |
| B4 | tamanho sem marca | revisão |
| C | nada extraível | não coberto |
| R | GTIN ok mas tamanho `implicit_un` | revisão |

A leitura considera comparáveis só **A1 e A2** (`COMPARABLE_GROUPS` em
`app/catalog/v2/canonical_read.py`). Cobertura medida: ~88% A1+A2 no backfill
inicial.

### 5.4 Nome canônico

`build_canonical_names` monta:

```text
canonical_name = Produto + Marca + Embalagem + Tamanho + Pack N
canonical_name_no_brand = Produto + Embalagem + Tamanho + Pack N
```

Ex.: `Cerveja Heineken Lata 350ml`, `Arroz Tio João 5 kg`, `Picanha`.

### 5.5 Marca relevante × irrelevante — `app/enrichment/canonical_name.py`

Segunda camada de nome (usada na **lista de compras** e busca), determinística:

- **`generic`** (sem marca): classe/agrupamento — `Cerveja`, `Arroz`,
  `Maçã Fuji`, `Picanha`.
- **`specific`** (com especificidades): `Cerveja Heineken 350ml`,
  `Arroz Tio João 5kg`, `Maçã Fuji`.

A marca entra na identidade quando a classe é **brand-relevant** (cerveja,
refrigerante, arroz, café, iogurte, chocolate, shampoo, detergente…). É
irrelevante em **Açougue/Peixaria/Hortifruti** e em commodities puras (sal,
açúcar, farinha) — aí `specific == generic`. O `render_builder` da tela de
compras injeta `terms` por linha (categoria + label + dept + generic/specific/
brand/size) para o picker casar.

### 5.6 Hortifruti e açougue — identidade própria

- `app/enrichment/produce.py` (`normalize_produce`): identidade = **fruta +
  variedade** (`Maçã Fuji`); marca/origem/cor dobram para `descriptor` e **não**
  redefinem o produto (todas as "Maçã" agrupam). `app/enrichment/produce_prices.py`
  normaliza toda apresentação para **R$/kg** por rede e ranqueia (ofertas por
  unidade ficam separadas, nunca somem). Tela `/catalog/produce-prices`.
- `app/enrichment/butcher.py` / `meat.py`: cortes por categoria canônica;
  "Costela" (bovina) ganha separação de "Costela Suína".
- `app/enrichment/units.py` (`PACKAGE_CATEGORIES`): itens vendidos **por pacote**
  e não por kg — Pão de Alho, Pão de Queijo, Pão de Forma, **Morango**, **Uva**.

### 5.7 Preço — sanitização e sentinela — `app/catalog/v2/ingest.py` + `registry.py`

- Piso global `MIN_VALID_PRICE_CENTS = 5` (nenhum item custa menos que R$ 0,05).
- **Sentinela por rede** (`SourceConfig.sentinel_prices`), nunca global:
  - Assaí → `999.9` (sem preço/indisponível);
  - Max Atacadista → `0.01`;
  - Pague Menos → **sem** sentinela (R$ 999,90 lá é preço real de vinho).
- `_sanitize_prices` zera o preço sentinela **antes** de avaliar o período; o
  período aberto anterior continua intacto (o item só ficou indisponível).

### 5.8 Preço fantasma (disponibilidade)

`_should_price` + `_clear_listing_price`: item `OUT_OF_STOCK` **não** abre nem
confirma período de preço (a API devolve placeholder ou o último valor). Sem
preço válido, o listing sai da tela mas o histórico permanece. Redes que não
informam disponibilidade (`UNKNOWN`) continuam precificadas.

### 5.9 Período de preço (append-only)

Algoritmo em `_apply_price_period` (spec §9.3):

1. mesmo estado (`state_hash` igual) → só `confirmation_count += 1` e
   `last_confirmed_at = now`;
2. estado mudou → fecha o período aberto (`ended_at`) e abre versão nova;
3. sem período aberto → cria `version = max(version)+1`;
4. coleta atrasada (`observed_at < started_at`) → ignorada, nunca substitui.

### 5.10 Oferta — `_is_offer` / `_offer_kind`

É oferta se: `effective < regular` **ou** há preço condicional
(`best_conditional`) **ou** há termos (tags/tiers). `offer_kind`:
`club`, `wholesale`, `app`, `quantity`, `promotion`, `price_drop`.

### 5.11 Variação de preço

Calculada na **escrita** (`_sync_listing_snapshot`), comparando o período aberto
com o **imediatamente anterior** do mesmo listing. Regra
`shelf_previous_cents`: **quando o preço atual é o de prateleira e o anterior
era desconto, a base é a prateleira anterior** (evita variação inflada quando um
desconto expira). `change_percent = (atual − base) / base`.

### 5.12 Expiração e frescor

- `expire_stale_prices` (job diário `price-expiry` às 05:30, `PRICE_EXPIRY_DAYS=7`):
  preço que a fonte parou de confirmar sai da tela (corrige preço congelado).
- Frescor de leitura: preço válido se `last_confirmed_at` ≤ 2 dias
  (`PRICE_MAX_AGE` em `read.py`); o filtro `fresh` do painel usa horas
  (0/12/24/48/72/168, padrão 24h).

### 5.13 Unidade de comparação / preço unitário

`unit_price_micros = round(effective_price_cents × 10000 / quantidade_base)`
— **micro-reais por grama, mililitro ou unidade**. A conversão para kg/L
acontece só na formatação (`_unit_label`), nunca no banco. A quantidade base
converte `kg→g`, `l/lt→ml`, `dz→un`, `peca/capsula/folha/sache/rolo/tablete/
saco→un` e multiplica por `pack_qty`. `dim:` (dimensão de embalagem) **não**
gera preço unitário.

---

## 6. Como é feita a comparação de produtos

Há **dois mecanismos**, um em produção e outro especificado:

### 6.1 Comparação determinística (em produção) — "lista canônica"

1. Coleta → `source_product_versions`.
2. Normalizador `canon-3.0` grava `normalized_product_versions` com `match_key`,
   tamanho, pack e grupo de cobertura.
3. `app/canonical/project.py` copia para `store_listings`:
   `identity_key`, `canonical_name`, `coverage_group`, `comparison_quantity/unit`
   e `unit_price_micros`.
4. `refresh_canonical_products` reconstrói `canonical_products` (1 linha por
   `identity_key`, com `mode()` para nome/departamento, contagem de ofertas e
   redes, min/max de preço unitário).
5. Tela `/canonical` lê a tabela agregada (sem `GROUP BY`), ordena por nº de
   ofertas e calcula o spread de preço.

**Comparação = mesmo `identity_key`** (mesma marca+core+tamanho+pack) **ou
mesmo GTIN válido**, entre redes, com preço normalizado por unidade base. Só
grupos A1/A2 são comparáveis.

### 6.2 Resolução LLM-first (especificada, tabelas criadas mas vazias)

`docs/V2-LLM-FIRST-CANONICAL-SPEC.md` + `app/identity/` + `app/classification/`.
Níveis de identidade e relações (`app/identity/schemas.py`):

```text
Conceito (Cerveja) → Variante (Cerveja Pilsen) → Item comercial (Heineken Lata 350 ml)
```

Relações distintas (não existe um único "produto igual"):
`EXACT`, `VARIANT_EQUIVALENT`, `CONCEPT_RELATED`, `SUBSTITUTE`,
`NOT_COMPARABLE`, `INSUFFICIENT_INFORMATION`.

Fingerprints (`app/identity/fingerprints.py`):
- `identity_fingerprint` — só campos que mudam identidade (preço/estoque fora);
- `commercial_fingerprint` — preço/estoque/condições (nunca chama LLM);
- `request_hash` — chave de cache de interpretação/resolução (inclui modelo,
  prompt, schema, política e conjunto de candidatos).

Decisões fechadas: a LLM **nunca** sobrescreve dado original nem resolução
humana bloqueada; só preço/estoque não chama LLM; toda interpretação guarda
modelo/prompt/schema/política/evidências.

**Estado real:** o normalizador determinístico é o que roda; a resolução LLM
(`ai_assessments`, grupo R) está **desligada de propósito**. A classificação
DeepSeek roda para departamento (`run_classify_new`, `classification/automation.py`),
mas os dicionários de marcas e as resoluções A1 ainda não foram gravados em
produção (amostrar antes).

---

## 7. A ordem (sequência fim-a-fim)

1. **Scheduler** (`app/scheduler.py`) no cron `0 6,14,22` enfileira as 12 redes;
   no boot, redes sem nenhuma coleta são enfileiradas imediatamente; às **05:30**
   roda `expire_stale_prices`.
2. **Worker** executa `run_catalog_collection(retailer_slug)` (`app/jobs/tasks.py`):
   lock `catalog:{slug}` → `collect()`/`collect_all()` → `write_catalog` (JSON)
   → `persist()`.
3. **`persist_*`** chama `ingest_catalog_v2` (`app/catalog/v2/ingest.py`) na
   própria transação:
   - sanitiza preços sentinela;
   - `_upsert_source_product` (versão nova se `raw_hash` mudou; `department`
     calculado aqui);
   - `_apply_price_period` (confirma/fecha/abre período);
   - `_sync_listing_snapshot` (read model: is_offer, offer_kind, variação,
     unit_price_micros);
   - `finish_run` (`SUCCESS`/`PARTIAL_SUCCESS`).
4. **`enqueue_post_collection`** (após salvar, se SUCCESS/PARTIAL_SUCCESS):
   - `enqueue_normalize_new` (se `canonical_enabled`; default `true`);
   - `enqueue_classify_new` (DeepSeek, até 800 itens por vez).
5. **Normalização/projeção** (quando habilitada ou via CLI):
   `canonical-backfill` (lote) ou `normalize_retailer` (incremental por rede) →
   `project_products`/`project_all` → `refresh_canonical_products`.
6. **Leitura**: telas leem `store_listings` (catálogo/ofertas/variações),
   `canonical_products` (lista canônica), `price_periods` (histórico por item).

**Comandos de manutenção** (`app/cli.py`): `reclassify-catalog`,
`backfill-v2`, `backfill-catalog-read-model`, `purge-catalog-sentinels`,
`purge-unavailable-prices`, `expire-stale-prices`, `canonical-backfill`, além
dos coletores individuais (`atacadao-catalog`, `tenda-catalog`, …).

---

## 8. Onde cada coisa "reflete"

### 8.1 Tabelas

| Conceito | Onde fica |
|---|---|
| Identidade original da fonte | `source_products.external_id` + `internal_code`/`ean` (nunca reescritos) |
| Versão descritiva imutável | `source_product_versions` (abre quando `raw_hash` muda) |
| Estado corrente para a tela | `store_listings` (read model denormalizado) |
| Histórico de preço | `price_periods` (append-only, particionado) |
| Execução/auditoria | `collection_runs` + `collection_run_errors` |
| Identidade canônica determinística | `normalized_product_versions` → projetado em `store_listings` (`identity_key`, `canonical_name`, `coverage_group`) |
| Lista canônica agregada | `canonical_products` (1 linha por `identity_key`) |
| Resolução LLM-first (futura) | `product_concepts`, `product_variants`, `trade_items`, `product_resolutions` (vazias) |
| Histórico legado | `catalog_price_observations` (congelado) |

### 8.2 Arquivos (módulos)

| Responsabilidade | Arquivo |
|---|---|
| Configuração de fontes/alvos/sentinela | `app/catalog/v2/registry.py` |
| Escrita v2 (ingest) | `app/catalog/v2/ingest.py` |
| Leitura v2 (variação, ofertas, frescor) | `app/catalog/v2/read.py` |
| Leitura da lista canônica | `app/catalog/v2/canonical_read.py` |
| Rebuild/backfill/purge/expiração | `app/catalog/v2/rebuild.py` |
| Hashes de identidade/estado | `app/catalog/v2/hashing.py` |
| Taxonomia de departamentos | `app/catalog/taxonomy.py` |
| Normalizador canônico (regras) | `app/canonical/normalize.py` |
| Estágios de refinamento de texto | `app/canonical/stages/` (`ancora`, `plural`, `abrev`, `ruido`) |
| Projeção + agregado | `app/canonical/project.py` |
| Backfill e incremental | `app/canonical/backfill.py`, `app/canonical/incremental.py` |
| Nome canônico 2 camadas | `app/enrichment/canonical_name.py` |
| Hortifruti/açougue/unidades | `app/enrichment/produce.py`, `produce_prices.py`, `butcher.py`, `units.py` |
| Interpretação/resolução LLM | `app/identity/` (schemas, fingerprints, states), `app/classification/` |
| Jobs e fila | `app/jobs/tasks.py`, `app/jobs/queue.py` |
| Cron | `app/scheduler.py` |
| CLI | `app/cli.py` |
| Modelos v2 | `app/db/models_v2.py` |
| Persistência legada (dual-write) | `app/catalog/persistence.py` |

### 8.3 Telas e rotas

| Tela/endpoint | O que mostra |
|---|---|
| `/catalog` | painel principal (busca, filtros, ofertas, variações, CSV) |
| `/catalog/updates` | log por fonte |
| `/catalog/departments`, `/catalog/offers`, `/catalog/price-changes`, `/catalog/price-history` | departamentos/ofertas/variações/histórico |
| `/catalog/v2/prices`, `/v2/offers`, `/v2/price-changes` | APIs paginadas no SQL (31–100 ms) |
| `/canonical` e `/canonical/{key}` | lista canônica comparada por preço unitário |
| `/catalog/produce-prices` | hortifruti "onde comprar mais barato" (R$/kg) |
| `/catalog/dept-prices` | preços por departamento |
| `/catalog/categories` | categorias (única tela com escrita) |
| `/catalog/cuts`, `/catalog/butcher-review`, `/catalog/department-review` | revisão de açougue/departamentos |
| `/shopping-lists` | lista de compras (itens por identidade canônica) |
| `/annotation` | revisão de encartes |
| `/health`, `/docs` | saúde e OpenAPI |

---

## 9. Invariantes e decisões-chave (resumo)

- **Código da fonte nunca é reescrito** (`(retailer_id, external_id)`); código
  canônico é camada adicional, nunca substituição.
- **Histórico append-only**: observações/versões/períodos nunca são reescritos;
  metadados do produto podem ser atualizados, o passado não.
- **Variação compara só com o período imediatamente anterior do mesmo
  produto+filial** (nunca entre lojas).
- **Departamento derivado uma vez na escrita**, nunca na leitura.
- **Índices parciais `WHERE active`** devem ser casados por `active` puro
  (nunca `active IS TRUE`) — senão o Postgres ignora o índice.
- **Preço-sentinela é por rede**, nunca global.
- **Preço fantasma**: disponibilidade `OUT_OF_STOCK` não precifica.
- **A LLM não sobrescreve** dado original nem resolução humana bloqueada;
  só preço/estoque não a chama.
- **Falha parcial não invalida a fonte**: resultados válidos são persistidos e
  os erros registrados por escopo (`PARTIAL_SUCCESS`).
- **A fila transporta eventos/referências**, não o catálogo; payload bruto fica
  em arquivo (`/data/catalog/<rede>`).

---

## 10. Estado atual e pendências

- Tenda bloqueada por WAF na Oracle → rota por proxy Tailscale
  (`TENDA_PROXY_URL`, máquina de dev em `100.103.174.68:3128`).
- Resolução canônica LLM-first **desligada**; normalizador determinístico ativo
  (`canonical_enabled` default `true` — o job `run_normalize_new` roda no
  pós-coleta e projeta a identidade canônica no read model).
- Tabelas de conceitos/variantes/itens **vazias** (aguardando fases seguintes).
- Dicionário de marcas (`brands`, `brand_aliases`, `invalid_brands`) vazio;
  ~200 marcas candidatas pendentes de aprovação.
- GTINs com dígito verificador inválido e regras de "1 un" implícito ainda
  precisam de amostragem antes de gravar resoluções A1.
- Backlog de filiais, backup externo e autenticação do painel — ver
  `CONTEXTO-PROJETO.md` §6.
