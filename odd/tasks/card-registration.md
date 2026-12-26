# Card registration
Branch: feat/card-registration

## Specs
S1 “Avancemos con el registro de la tarjeta, lo mas simple es tratarla como dos tarjetas distintas una en USD y otra en CLP ya que incluso pueden tener cupos distintos”
S2 “Web y API JSON (recomendado): formulario y listado con ID para cargar movimientos”
S3 “Elegir CLP, USD o ambas en una sola carga (recomendado)”
S4 “Guardar un cupo opcional por moneda (recomendado)”

## Tasks
T1 S1–S4 | Persist optional per-card limits, register and list via JSON, integrate web form and list | parallel workers | done | ad0fb1b (DB), 436f88c (JSON), 0305571 (web)
T2 S1–S4 | Verify migration, JSON and browser flows | independent verifier + parent | done for S1–S4 | a395726..0305571

## Log
L1 Avancemos con el registro de la tarjeta, lo mas simple es tratarla como dos tarjetas distintas una en USD y otra en CLP ya que incluso pueden tener cupos distintos
L2 Web y API JSON (recomendado): formulario y listado con ID para cargar movimientos; Elegir CLP, USD o ambas en una sola carga (recomendado); Guardar un cupo opcional por moneda (recomendado)
L3 Baseline with isolated PostgreSQL: 545 passed, two failures (empty category PATCH, index footer). Slices keep tests with each behavior, with API and web exceeding 400 lines including integration tests. Migration/model 34, API 28 and web registration 17 focused checks passed.
L4 All four specs verified on disposable PostgreSQL, including manual browser dual creation, per-currency IDs, API integration and dashboard filters. Independent review: 63 focused tests passed and 18 unchanged GETs compared with main. Whole suite 594 passed, same two pre-existing failures as L3; strict mypy same 21 existing errors. Ruff and docs tests passed. README clarifies whole-cent USD amounts. No persistent DB migration executed.
