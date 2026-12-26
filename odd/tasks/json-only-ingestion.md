# JSON-only ingestion
Branch: refactor/json-only-ingestion

## Specs
S1 “ayudame a analizar el repositorio y hacer algo de limpieza. Tenemos variable sde entrno y tal vez codigo referenete a usar llms para ller los pdfs. en este moemnto lo hemos sacasdo del scope porque es inviable con los modelos locales y no vamos a pagar una suscripcion para mdoelos  mas potentes. en vez de eso al se puede leer el pdf desde un modelo frontera cualquiera y que el modelo cargue los datos via api.”
S2 “Solo carga por API JSON (recomendado)” — “Retirar la pantalla y el endpoint de subida, el procesamiento PDF/LLM y su configuración. Conservar los datos históricos y los archivos existentes.”

S3 “buen punto. parametricemos ese púerto. incluyelo en losa cambios despues de la limpoieza” — `"${APP_PORT:-8000}:8000"` (published port only).

## Tasks
T1 S1–S2 | Remove PDF entry points, runtime and deployment configuration; retain JSON and history | parallel workers | done | f3dee07 (web), 4c69512 (backend + deployment, coupled deletions)
T2 S1–S2 | Verify integrated behavior and preservation | independent verifier | blocked on PostgreSQL test host and protected environment template | f3dee07, 4c69512, e9580dd

T3 S3 | Parameterize published port after cleanup | worker | done | e9580dd; RED fixed mapping; GREEN 15 tests + Compose 8000/8080

## Log
L1 ayudame a analizar el repositorio y hacer algo de limpieza. Tenemos variable sde entrno y tal vez codigo referenete a usar llms para ller los pdfs. en este moemnto lo hemos sacasdo del scope porque es inviable con los modelos locales y no vamos a pagar una suscripcion para mdoelos  mas potentes. en vez de eso al se puede leer el pdf desde un modelo frontera cualquiera y que el modelo cargue los datos via api.
L2 Solo carga por API JSON (recomendado)
L3 buen punto. parametricemos ese púerto. incluyelo en losa cambios despues de la limpoieza
L4 Split web, coupled backend/deployment removals, published port, and OpenSpec correction. Large diff mainly removes retired modules/tests. verify.sh passed; pytest --no-cov 156 passed, 385 skipped (POSTGRES_TEST_HOST missing). Independent probes confirmed routes, unchanged schema/migrations, shared mount. Scratch lacked protected environment template (two baseline and candidate failures); strict mypy has 21 pre-existing errors. OpenSpec YAML parsed; HTTP tests collected but skipped. No production or private files touched.
