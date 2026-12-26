# finhealth

A personal financial analyzer and spend control. Self-hosted, single-user,
opinionated: load transactions through the JSON API and surface where the money
actually goes.

> **Status:** JSON-only ingestion is the supported workflow. Historical PDF
> statements and their stored files are preserved; the application no
> longer ships a PDF upload screen, PDF processing pipeline, or model
> credentials.

---

## Features

### Available now

- **Async FastAPI** application with a clean factory pattern (`create_app`)
- **PostgreSQL + SQLAlchemy 2.x (async)** with session-scoped dependency injection
- **Alembic** async migrations with up/down round-trip tests
- **Server-rendered web shell** (Jinja2 + HTMX + Alpine.js + Tailwind CSS)
  with a dark-mode toggle
- **JSON transaction ingestion** — create one transaction or a batch of 1–200
  transactions atomically, with optional nested statement metadata for a new
  parent statement
- **Deterministic merchant normalization** — existing aliases and known
  merchant patterns resolve descriptions without any model call
- **Historical PDF preservation** — existing PDF-created statements keep their
  `source: "pdf"` provenance, file metadata, and files on the shared mount
- **Filterable transactions list** — date range, amount range, description
  search, currency; HTMX-powered filtering without page reloads
- **Manual category assignment** — PATCH a row's category in-place from
  the list page
- **Health endpoint** at `GET /api/v1/health` for liveness probes
- **Strict typing** (`mypy --strict`) and **linting** (`ruff check` +
  `ruff format`) wired in `pyproject.toml`
- **Test suite** with `pytest`, `pytest-asyncio`, and coverage

### Available now (Phase 2 — Classification, Merchant Resolution & Recurring Detection)

- **Closed-set categories** (`phase2-categories`,
  [spec](openspec/specs/phase2-categories/spec.md)) — 12 seeded Y-NAB
  category names. `category_id` input takes precedence and marks the row
  confident; a legacy free-form `category` string is preserved with
  `low_confidence=True`. `POST /api/v1/categories/{id}` rename propagates to
  every transaction atomically.
- **Merchant resolution & aliasing** (`phase2-merchant-aliasing`,
  [spec](openspec/specs/phase2-merchant-aliasing/spec.md)) — deterministic
  normalization strips Chilean legal-entity suffixes, branch identifiers,
  punctuation, and diacritics. Alias-table hits reuse a merchant; misses
  auto-create a canonical merchant and an alias.
- **Deterministic recurring-transaction detection**
  (`phase2-recurring-detection`,
  [spec](openspec/specs/phase2-recurring-detection/spec.md)) — detects
  repeated charges using median intervals and a ±15% amount band, and keeps
  historical rule links on deactivation.

### Available now (Phase 3 — Dashboard)

- **Read-side aggregation service** (`phase3-dashboard`,
  [spec](openspec/specs/phase3-dashboard/spec.md)) — per-currency
  sub-rollups (CLP and USD side-by-side, no FX conversion) for summary,
  categories, merchants, monthly series, and recurring rules.
- **JSON API endpoints** (`/api/v1/dashboard/*`) — thin HTTP wrappers over the
  service with validated query parameters.
- **Server-rendered dashboard page** (`/dashboard`) — card and period pickers
  with HTMX-loaded sections and no JS chart library.
- **Card picker** — "Todas las cards" plus every active credit card.
- **Period picker** — current month, last 3 / 6 / 12 months, and all history.

### Coming next

- **Phase 4 — Insights:** budgeting rules, alerts, exports

---

## Requirements

- **Python 3.12+** (`python --version` should report 3.12 or newer)
- **pip** (bundled with Python 3.12)
- **git**
- A POSIX shell (bash, zsh). Windows works under WSL.

> PostgreSQL 16 is required. The supported local deployment is Docker Compose.

No model credentials are required by finhealth. If you use an external AI
model to read a PDF elsewhere, that happens outside the application; see the
[external model privacy caution](#json-ingestion-workflow).

---

## Installation

### 1. Clone the repository

```bash
git clone https://github.com/tadevshi/finhealth.git
cd finhealth
```

### 2. Create a virtual environment

```bash
python3.12 -m venv .venv
source .venv/bin/activate
```

On Windows (PowerShell):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 3. Install dependencies (with dev extras)

```bash
pip install -e ".[dev]"
```

### 4. Configure environment variables

```bash
cp .env.example .env
```

Open `.env` in your editor. At minimum set the PostgreSQL connection values
and replace `SECRET_KEY` with a real random value for any non-development use:
`python -c "import secrets; print(secrets.token_urlsafe(32))"`.

### 5. Start PostgreSQL and the application

```bash
docker compose up -d
```

Compose waits for PostgreSQL health, runs the one-shot `migrate` service, then
starts the application. The baseline migration seeds the supported banks.

---

## Usage

### Start the development server

```bash
uvicorn app.main:app --reload
```

The server listens on `http://127.0.0.1:8000` by default.

### Web UI

| URL                              | Purpose                                     |
| -------------------------------- | ------------------------------------------- |
| `http://127.0.0.1:8000/cards` | Register cards with optional per-currency limits and list them with IDs |
| `http://127.0.0.1:8000/transactions` | Filterable, paginated transaction list |
| `http://127.0.0.1:8000/dashboard` | Phase 3 dashboard (KPIs + Tailwind bars + HTMX partials) |
| `http://127.0.0.1:8000/docs`     | Interactive OpenAPI / Swagger UI            |
| `http://127.0.0.1:8000/redoc`    | ReDoc API reference                         |

The `/dashboard` page renders the read-side aggregation layer with two pickers
(card + period) and five HTMX-loaded sections. The first paint is meaningful
with JavaScript disabled; the picker change triggers an HTMX partial refresh
(no full page reload) and the per-section endpoint uses the same
`app.services.dashboard.DashboardService` as the JSON API. See the
[Phase 3 spec](openspec/specs/phase3-dashboard/spec.md) for the per-section
contract.

### API endpoints (v1)

| Method | Path                                  | Purpose                                       |
| ------ | ------------------------------------- | --------------------------------------------- |
| GET    | `/api/v1/health`                      | Liveness probe (DB round-trip)                |
| GET    | `/api/v1/banks`                       | List active banks                             |
| GET    | `/api/v1/cards`                       | List registered cards                         |
| POST   | `/api/v1/cards`                       | Register CLP and/or USD cards with limits     |
| GET    | `/api/v1/statements/{statement_id}`   | Read a single statement (with transactions)   |
| GET    | `/api/v1/transactions`                | List transactions with filters                |
| POST   | `/api/v1/transactions`                | Create one JSON transaction linked to an existing or new statement |
| POST   | `/api/v1/transactions/batch`          | Create 1-200 JSON transactions atomically     |
| PATCH  | `/api/v1/transactions/{transaction_id}` | Update a single transaction's category      |
| GET    | `/api/v1/categories`                  | List the 12 closed-set Y-NAB categories      |
| POST   | `/api/v1/categories/{id}`             | Rename a category + propagate to its transactions |
| GET    | `/api/v1/merchants`                   | List canonical merchants                      |
| POST   | `/api/v1/merchants/{id}/aliases`      | Bind a user-supplied alias to a merchant      |
| GET    | `/api/v1/recurring`                   | List active recurring-transaction rules       |
| PATCH  | `/api/v1/recurring/{id}`              | Activate or deactivate a recurring rule       |
| GET    | `/api/v1/dashboard/summary`           | Phase 3 KPI tile payload for a single month   |
| GET    | `/api/v1/dashboard/categories`        | Phase 3 closed-set category rows for a month  |
| GET    | `/api/v1/dashboard/merchants`         | Phase 3 top-N merchants for a month           |
| GET    | `/api/v1/dashboard/monthly`           | Phase 3 monthly time series for the bar chart |
| GET    | `/api/v1/dashboard/recurring`         | Phase 3 active recurring rules with an in-band occurrence |

#### Card registration

`POST /api/v1/cards` registers one card per requested currency, using only the
last four digits. Choosing both `CLP` and `USD` creates two independent cards
with separate IDs and optional limits; `GET /api/v1/cards` lists every card
with its ID for later transaction entry. The web `/cards` page uses the same
service.

```json
{
  "bank_id": "11111111-1111-4111-8111-111111111111",
  "cardholder": "ANA PEREZ",
  "last_four": "0123",
  "currencies": {
    "CLP": 1000000,
    "USD": null
  }
}
```

The endpoint always returns an array (one item per created currency, in `CLP`
then `USD` order) with `id`, `bank_id`, `card_number_masked`, `cardholder`,
`currency`, `credit_limit`, and `is_active`. The stored mask preserves leading
zeros, e.g. `XXXX XXXX XXXX 0123`. No full PAN or CVV is ever accepted or
stored; extra fields are rejected. Cards are not unique by last four, so
separate registrations may share the same last four digits.

| Field | Rule |
| --- | --- |
| `bank_id` | UUID of an existing active bank. Unknown or inactive banks return `404` and persist nothing. |
| `cardholder` | Required, 1-100 characters, not blank (whitespace-only rejected). |
| `last_four` | Required string of exactly four ASCII digits (`0123`); leading zeros preserved. |
| `currencies` | Required object containing one or both keys `CLP` and `USD`; empty objects and other currencies return `422`. |
| `currencies.CLP` | `null` (limit unspecified) or a nonnegative whole-peso limit; fractional values return `422`. |
| `currencies.USD` | `null` (limit unspecified) or a nonnegative amount exactly representable in cents. Send fractional amounts as strings: `"250.500"` is accepted as `"250.50"`; `"250.501"`, floats and booleans return `422`. |
| Request body | Decimal limits use integers or decimal strings; invalid combinations return `422` before any rows persist. Rejected input values are not echoed back. |

### JSON ingestion workflow

JSON ingestion is the supported and only ingestion path. A typical workflow is:

1. Read the bank statement yourself (or with any external/frontier AI model
   outside finhealth) and extract the transactions you want to record.
2. Review dates, descriptions, amounts, currencies, categories, and statement
   metadata before loading anything.
3. Send the rows with POST `/api/v1/transactions` for one item or
   POST `/api/v1/transactions/batch` for 1–200 items.

finhealth needs no model credentials and makes no model calls. Keep model
usage, prompts, and credentials in the tool you choose outside this deployment.

> **External model privacy caution:** bank statements contain sensitive data
> such as card numbers, national identifiers, balances, and merchant history.
> Sending a PDF or its extracted text to an external AI provider may transmit
> and retain that data under the provider's terms. Use only a provider and
> deployment you trust, prefer local processing or redaction when possible, and
> review the provider's privacy and data-retention policy before uploading
> financial documents.

Every item is append-only and must name a `statement_id`; there is no
statement-less transaction creation.

#### Existing statement: ID-only

For a statement that already exists, send only `statement_id` plus transaction
fields. Do **not** copy nested statement metadata into later requests.

```json
{
  "statement_id": "11111111-1111-4111-8111-111111111111",
  "date": "2026-09-10",
  "description": "LIDER COM 3",
  "amount": "12500.00",
  "currency": "CLP",
  "category_id": "22222222-2222-4222-8222-222222222222"
}
```

If `statement` metadata is supplied for an existing statement, the API returns
`409 statement_already_exists` even when the metadata matches. Retry with
ID-only linkage.

#### New statement: nested metadata

For a missing statement UUID, include one nested `statement` object. The server
creates that parent and the transaction in one database transaction.

```json
{
  "statement_id": "44444444-4444-4444-8444-444444444444",
  "statement": {
    "credit_card_id": "33333333-3333-4333-8333-333333333333",
    "period_start": "2026-09-01",
    "period_end": "2026-09-30",
    "statement_date": "2026-10-01"
  },
  "date": "2026-09-10",
  "description": "LIDER COM 3",
  "amount": "12500.00",
  "currency": "CLP"
}
```

API-created statements are returned with `source: "api"`, `status: "completed"`,
and `file_path` / `file_hash` set to `null`. Here `completed` means the API
write completed; it does not mean the statement is a complete financial record.
Historical PDF-created statements keep `source: "pdf"`, their file metadata,
and their stored files.

#### Batch and shared metadata

`POST /api/v1/transactions/batch` accepts `{ "transactions": [...] }` with 1 to
200 items. The response preserves input order and returns `{ "transactions":
[...], "count": N }` only after all rows commit.

A batch may mix existing and new statements. For each new `statement_id`, exactly
one item supplies the nested `statement` object; the metadata-bearing item may be
before or after other items that reference the same UUID. Additional metadata
objects for the same new UUID return 422, even if identical.

```json
{
  "transactions": [
    {
      "statement_id": "11111111-1111-4111-8111-111111111111",
      "date": "2026-09-10",
      "description": "EXISTING PARENT ROW",
      "amount": "12500.00",
      "currency": "CLP"
    },
    {
      "statement_id": "44444444-4444-4444-8444-444444444444",
      "date": "2026-09-11",
      "description": "NEW PARENT ROW BEFORE METADATA",
      "amount": "9900.00",
      "currency": "CLP"
    },
    {
      "statement_id": "44444444-4444-4444-8444-444444444444",
      "statement": {
        "credit_card_id": "33333333-3333-4333-8333-333333333333",
        "period_start": "2026-09-01",
        "period_end": "2026-09-30",
        "statement_date": "2026-10-01"
      },
      "date": "2026-09-12",
      "description": "NEW PARENT METADATA CARRIER",
      "amount": "5000.00",
      "currency": "CLP"
    }
  ]
}
```

#### Categories, merchants, currencies, and retries

| Topic | Contract |
| --- | --- |
| Category | `category_id` wins, stores the canonical category name, and marks the row confident. Without `category_id`, legacy `category` is stored verbatim and low confidence. With neither field, both stay null and low confidence. |
| Merchant | Creation uses deterministic merchant normalization and aliases only. It makes no model call and does not infer a transaction category from merchant defaults. |
| Currency | The transaction currency must be exactly `CLP` or `USD` and must match the resolved statement's card currency. No conversion or inference is performed. |
| Concurrent new statement | If two clients create the same new `statement_id`, one may succeed and the loser receives 409 with no request-owned rows persisted. The retry is an explicit later request using ID-only linkage. |
| Duplicate caveat | Successful creation is not idempotent. Re-sending the same body may append another ordinary row. If a client times out after commit, verify existing rows before retrying. |
| Response/source caveat | Statement `source` describes how the parent statement was created, not transaction-level provenance. API rows appended to a historical PDF statement leave that statement as `source: "pdf"`. |

#### Non-goals

This API does not add statement-less transactions, standalone statement creation,
synthetic placeholder statements, idempotency keys, automatic retry deduplication,
PDF reconciliation/merge/replacement, recurring-detection changes, transaction-level
provenance, or removal of historical PDF statements/files. There is no PDF upload
endpoint, upload screen, in-app PDF extraction, or model provider configuration.

### Quick health check

```bash
curl http://127.0.0.1:8000/api/v1/health
```

Expected response:

```json
{"status": "ok", "app": "finhealth", "version": "0.1.0"}
```

### Transaction filters

The `/transactions` page supports filtering by:

- **Date range** — `date_from` and `date_to` (inclusive, ISO `YYYY-MM-DD`)
- **Amount range** — `min_amount` and `max_amount` (absolute value bounds)
- **Description substring** — case-insensitive `ILIKE` match
- **Currency** — `CLP` or `USD`
- **Statement** — `statement_id` UUID to scope to a single statement

Filters compose with AND. The page returns up to 200 rows.

---

## Development

### Run the test suite

```bash
pytest
```

The suite is async-mode auto and includes a coverage report by default. To
skip coverage:

```bash
pytest --no-cov
```

For focused verification, run:

```bash
./scripts/verify.sh
```

The script runs focused application, PostgreSQL/Compose lifecycle, and
documentation checks, then Ruff and `compileall`.

### Lint and format

```bash
ruff check .        # lint
ruff format .       # auto-format
```

### Static type checking

```bash
mypy --strict app/
```

The `app/` package is checked under `--strict`. `alembic/versions/` and
`tests/` are intentionally excluded — see `pyproject.toml` for the exact
configuration.

### Database migrations

```bash
# Apply the baseline to an empty PostgreSQL database
alembic upgrade head

# Show the current revision
alembic current
```

The repository has one destructive PostgreSQL baseline. It only initializes an
empty database; do not use it to upgrade a pre-existing schema.

### Pre-commit hooks (optional)

The repository ships with a `.pre-commit-config.yaml` that runs `ruff`,
`ruff-format`, and `mypy` on staged files. To enable it:

```bash
pip install pre-commit
pre-commit install
```

Now every `git commit` will run the hooks on changed files. To run them
manually across the whole repo:

```bash
pre-commit run --all-files
```

---

## Project structure

```
finhealth/
├── app/                     # Application package
│   ├── api/                 #   API routes (versioned)
│   │   └── v1/              #     v1 router (banks, health, statements, transactions, dashboard)
│   ├── core/                #   Cross-cutting (settings, lifespan)
│   ├── db/                  #   Async engine + session factory
│   ├── models/              #   SQLAlchemy ORM models (Bank, CreditCard, Statement, Transaction)
│   ├── schemas/             #   Pydantic request/response models
│   ├── services/            #   Domain services (transactions, merchants, recurring, dashboard)
│   ├── static/              #   Static assets served at /static
│   ├── web/                 #   Server-rendered HTML routes
│   │   └── templates/       #     Jinja2 templates (base, transactions, dashboard, partials)
│   └── main.py              #   FastAPI factory + module-level `app`
├── alembic/                 #   Database migrations
│   ├── env.py               #     Async-aware env config
│   └── versions/            #     Auto-generated migration scripts
├── tests/                   #   pytest test suite (async)
├── shared/                  #   Historical PDF files (gitignored local data)
├── .env.example             # Environment template
├── .pre-commit-config.yaml  # Optional pre-commit hooks
├── alembic.ini              # Alembic config
├── pyproject.toml           # Project + tooling config
└── README.md
```

---

## Configuration reference

All settings are read from environment variables (or a `.env` file in the
project root). Ingestion is JSON-only; no model credentials are used. Key
entries:

| Variable            | Default                                | Purpose                                       |
| ------------------- | -------------------------------------- | --------------------------------------------- |
| `APP_NAME`          | `finhealth`                            | Display name + OpenAPI title                  |
| `DEBUG`             | `false`                                | Verbose errors / autoreload hint              |
| `SECRET_KEY`        | `change-me-in-production`              | Secret used for signing tokens                |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | *(required)* | PostgreSQL credentials and database name |
| `POSTGRES_HOST` / `POSTGRES_PORT` | `postgres` / `5432` | PostgreSQL connection location |
| `CORS_ORIGINS`      | `["http://localhost:8000", ...]`       | Allowed CORS origins                          |

---

## License

[MIT](./LICENSE)

---

## Deployment

finhealth ships with a multi-stage `Dockerfile` and a single
`docker-compose.yml` with PostgreSQL in a named volume and the historical
shared data directory as a host bind mount.

### Quick start

1. Create a `.env` file from the template and set PostgreSQL credentials plus
   a real `SECRET_KEY`:

   ```bash
   cp .env.example .env
   # Edit .env — at minimum set SECRET_KEY and the PostgreSQL values.
   ```

2. Build the image and start the container in the background:

   ```bash
   docker compose build
   docker compose up -d
   ```

3. Open <http://localhost:8000>. The transactions list is at `/transactions`,
   the dashboard at `/dashboard`, and the interactive API docs at `/docs`.
   To use a different host port, set `APP_PORT` (see
   [Published port](#published-port-app_port)).

The first `up -d` waits for PostgreSQL health, then the one-shot `migrate`
service runs `alembic upgrade head`. `finhealth` starts only after that
service succeeds, and the baseline seeds the supported banks.

### Configuration

All settings come from environment variables, which the compose file reads
from your local `.env`. The most relevant keys for a Docker deployment are:

| Variable            | Default (Docker)                              | Purpose                                       |
| ------------------- | --------------------------------------------- | --------------------------------------------- |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | *(required)* | PostgreSQL credentials and database name. |
| `POSTGRES_HOST` / `POSTGRES_PORT` | `postgres` / `5432` | PostgreSQL connection location. |
| `SECRET_KEY`        | `change-me-in-production`                     | Set a real random value in `.env` for production. |
| `APP_PORT`          | `8000`                                        | Host port published to the container's fixed internal port `8000`. |

No model credentials are passed to the container.

### Published port (APP_PORT)

Compose publishes `${APP_PORT:-8000}:8000`. `APP_PORT` changes only the host
port; the container still listens on internal port `8000`, and its healthcheck
still probes `http://127.0.0.1:8000/api/v1/health`.

```bash
APP_PORT=8080 docker compose up -d
curl http://localhost:8080/api/v1/health
```

Or add `APP_PORT=8080` to `.env` and restart:

```bash
docker compose up -d
```

`APP_PORT` is not passed into the container and does not change
`CORS_ORIGINS`.

### Volumes

The compose file keeps database data in the named `postgres_data` volume and
bind-mounts `./shared` for historical PDF files. Normal container restarts
preserve both. `docker compose down -v` destroys named volumes, including
PostgreSQL data.

| Storage | Location | Purpose |
| --- | --- | --- |
| Named volume | `postgres_data` | PostgreSQL data, retained across normal restarts. |
| Bind mount | `./shared:/app/shared` | Historical PDF files. JSON ingestion does not write to this mount. |

Both directories are tracked as empty in git via `.gitkeep` files, so a fresh
`git clone` produces the directories Docker needs to bind-mount. Anything you
drop in there is ignored by git (see `.gitignore`).

### PostgreSQL backup and restore

Use PostgreSQL-native tools through the database service. Back up before any
destructive operation:

```bash
mkdir -p backups
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' \
  > "backups/finhealth-$(date +%F).dump"
```

To restore, stop the app, recreate its database, restore the custom dump, and
start it again:

```bash
docker compose stop finhealth
docker compose exec -T postgres sh -c 'dropdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
docker compose exec -T postgres sh -c 'createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
cat backups/finhealth-YYYY-MM-DD.dump | docker compose exec -T postgres \
  sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists'
# Start the stopped application container without rerunning the one-shot migrate service.
docker start finhealth
curl http://localhost:8000/api/v1/health
```

To reset all database data permanently, first take a backup and then run:

```bash
docker compose down -v
docker compose up -d --build
```

If an interrupted teardown leaves the default named volume behind, remove it
explicitly before starting again:

```bash
docker volume rm finhealth_postgres_data
```

### File ownership (HOST_UID / HOST_GID)

The compose file maps the container's effective user to
`${HOST_UID:-0}:${HOST_GID:-0}`. The default `0:0` (root) works for any host
that does not care who owns the shared data directory.

To keep shared historical files owned by your own user (recommended for
self-hosted deployments), set `HOST_UID` and `HOST_GID` in `.env` to match
your host user:

```bash
echo "HOST_UID=$(id -u)" >> .env
echo "HOST_GID=$(id -g)" >> .env
docker compose up -d
```

The variables are read on every `docker compose` invocation, so no rebuild is
needed — `docker compose restart` is enough to apply a new UID/GID.

Restart the application without recreating PostgreSQL data:

```bash
docker compose restart finhealth
```

### Updating

Pull the new code, rebuild, and restart:

```bash
git pull
docker compose build
docker compose up -d
```

Migrations are owned by the one-shot Compose service. To apply a rebuilt image
explicitly, run `docker compose run --rm migrate` before starting `finhealth`.

### Logs

```bash
# Stream the app's stdout/stderr.
docker compose logs -f finhealth

# Last 100 lines, no follow.
docker compose logs --tail=100 finhealth
```

### Health check

The container declares a Docker-level `HEALTHCHECK` against
`/api/v1/health`, which does a DB round-trip. Check the state with:

```bash
docker compose ps
#   NAME        IMAGE           COMMAND                  SERVICE     STATUS
#   finhealth   finhealth:local "uvicorn app.main:app"  finhealth   Up 2 minutes (healthy)
```

The status column switches to `(unhealthy)` if the DB is unreachable or the
migrations fail.
