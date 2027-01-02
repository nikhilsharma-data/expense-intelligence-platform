# Expense Intelligence Platform

A full-stack personal-finance application for importing bank statements, tracking confirmed statement coverage, categorizing transactions with transparent provenance, and generating coverage-aware financial analytics.

Architecture: **Streamlit** (`dashboard.py`) -> **FastAPI** (`main.py`) -> **PostgreSQL** (`db.py`, currently hosted on Neon for DEV).

## Features

- **Authentication & account isolation:** Signup, login, logout, bcrypt password hashing, expiring HS256 JWT bearer tokens, `token_version` session revocation, Resend-based password recovery, durable PostgreSQL rate limiting (`login_rate_limits`, migration `006`), password-confirmed account deletion (`HTTP 403` on wrong password), redacted auth logs (`user_id` only, no raw emails), and user-scoped data ownership on every query and mutation.
- **Read-only Admin Portal:** Database-backed `role` (`user`/`admin`) and `is_active` flags with `GET /me`, aggregate `GET /admin/overview`, and searchable/paginated `GET /admin/users`. Role and activation mutations are not exposed via HTTP.
- **Multi-format statement ingestion:** `CSV`, `TSV`, `XLS` (`xlrd`), `XLSX` (`openpyxl`), `HTML`/`HTM` tables (`lxml`), and text-based `PDF` statements (`pdfplumber` primary with `pypdf` cross-validation and fallback; 100-page limit; scanned/image-only PDFs rejected).
- **Preview-first import workflow:** Server-side read-only preview (`preview_only=true`), inline invalid-row correction or explicit exclusion, duplicate-candidate review (suggestions only; repeated legitimate transactions are preserved), **Append** and **Replace** modes, statement-level currency confirmation (`users.account_currency`), and statement coverage confirmation before commit.
- **Merchant rules & manual categorization:** 19 supported categories (`SUPPORTED_CATEGORIES`), user-scoped saved merchant rules (`user_merchant_rules`), manual categorization review queue (`PUT /transactions/{transaction_id}/category`), forward-only rule editing/deletion (`GET`/`PUT`/`DELETE /merchant-rules`), and provenance-aware categorization explanations (`transaction_explanations.py`).
- **Statement coverage & zero-transaction periods:** Persistent `user_statement_coverage` intervals recorded from reliable extracted metadata or explicit user confirmation, including confirmed zero-transaction months (`POST /statement-coverage`). Missing/uncovered months remain unknown and are never treated as zero spending.
- **Coverage-aware analytics & UI:** Overview KPIs, strict 4-column `Recent transactions` and `Transactions` tables/CSV exports (unified `csv_export.py` formula/control/BOM neutralization; numeric amounts preserved), coverage-aware monthly spend averages, Plotly cashflow and category distribution charts (with a wrapping HTML chip legend below the donut chart), coverage-gated 1-month expense forecast, robust median/MAD unusual-spending alerts, and password-confirmed account-deletion controls.
- **Isolated academic research:** Experimental LIME, Multinomial Naive Bayes, Logistic Regression, and ARIMA evaluations live under [`research/`](research/README.md) and are **not** production categorization or forecasting features.

## Technology

- **Frontend:** Streamlit (`1.56.0`), Plotly (`6.5.0`)
- **Backend:** FastAPI (`0.135.3`), Uvicorn (`0.44.0`), Pydantic (`2.13.0`)
- **Database:** PostgreSQL (`psycopg2-binary==2.9.11`), hosted on Neon in DEV
- **Security & email:** PyJWT (`>=2.10,<3`), bcrypt, Resend (`2.50.0`)
- **Data & statement processing:** pandas (`3.0.2`), openpyxl (`>=3.1,<4`), xlrd (`>=2,<3`), lxml (`>=5,<7`), pdfplumber (`0.11.9`), pypdf (`>=5.4,<7`), python-dotenv (`1.2.2`), python-multipart (`0.0.26`), requests (`2.33.1`)

## Project Structure

```text
.
|-- dashboard.py                    # Streamlit frontend (theme in .streamlit/config.toml)
|-- csv_export.py                   # Unified spreadsheet-safe CSV serializer
|-- main.py                         # FastAPI backend, API routes, startup readiness validators
|-- db.py                           # PostgreSQL connection helper (reads DB_* env vars)
|-- analytics.py                    # Coverage-aware metrics, forecast, and median/MAD anomalies
|-- statement_parser.py             # CSV/TSV/XLS/XLSX/HTML/PDF parsers and coverage/currency hints
|-- transaction_explanations.py     # Provenance-aware categorization explanation formatter
|-- scripts/
|   |-- migrations/
|   |   |-- 001_transaction_ownership.py
|   |   |-- 002_user_roles.py
|   |   |-- 003_account_currency.py
|   |   |-- 004_merchant_rules_and_import_metadata.py
|   |   |-- 005_statement_coverage.py
|   |   `-- 006_login_rate_limits.py
|   |-- bootstrap_admin.py          # Interactive first-admin provisioning CLI
|   `-- evaluate_forecast.py        # CLI forecast comparison (requires explicit --coverage)
|-- test/                           # Unit, API, AppTest, parser fixture, and opt-in PostgreSQL integration tests
|-- demo_data/statements/           # Synthetic INR demo statement pack (see README there)
|-- research/                       # Isolated M.Tech research (evaluation, LIME, ARIMA; not production)
|   |-- research_evaluation.py
|   |-- categorization_research.py
|   |-- forecasting_research.py
|   |-- docs/
|   `-- tests/
|-- docs/
|   |-- LOCAL_SETUP_AND_VALIDATION.md
|   `-- archive/ENGINEERING_AUDIT_2026-09-13.md
|-- .devcontainer/                  # VS Code / Codespaces container configuration
|-- .streamlit/                     # Streamlit theme configuration (config.toml)
|-- .env.example                    # Safe environment variable template (no real values)
|-- .gitignore                      # Ignore rules (.venv*/, .env*, *.pdf except Dec demo PDF)
|-- .gitattributes                  # Preserves binary integrity of the synthetic demo PDF
|-- pytest.ini                      # Defines the opt-in `integration` pytest marker
|-- requirements.txt                # Runtime dependencies
|-- requirements-dev.txt            # Runtime + pytest/httpx2 test dependencies
`-- requirements-research.txt       # Optional isolated research dependencies (not for production)
```

## Configuration (Environment Variables)

### Environment Separation

Keep credentials and environment configuration strictly isolated across environments:

- **Local ignored `.env`:** existing **Neon DEV** credentials only.
- **Render private environment variables:** **Neon PROD** credentials and production JWT secret.
- **Streamlit Community Cloud Secrets:** `EXPENSE_API_BASE_URL` and `EXPENSE_DEPLOYMENT_ENV=production` only.
- **GitHub:** safe `.env.example` placeholders only (never commit actual credentials).

Copy `.env.example` to `.env` for local backend configuration and keep `.env` out of Git. Never place real hostnames, database URLs, credentials, JWT secrets, or API keys in documentation or source control.

| Variable | Used by | Purpose |
|---|---|---|
| `DB_NAME` | `db.py` | Required PostgreSQL database name (pooled Neon DEV endpoint may be used for normal app traffic). |
| `DB_USER` | `db.py` | Required PostgreSQL role name. |
| `DB_PASSWORD` | `db.py` | Required PostgreSQL password. |
| `DB_HOST` | `db.py` | Required PostgreSQL host. |
| `DB_PORT` | `db.py` | Required PostgreSQL port. |
| `DB_SSLMODE` | `db.py` | TLS mode; defaults to `require` (required for Neon). |
| `ALLOWED_ORIGINS` | `main.py` | Comma-separated CORS origins allowed to call FastAPI (default: local Streamlit origins on port `8501`). |
| `LOG_LEVEL` | `main.py` | Application logging level (default: `INFO`). |
| `MAX_UPLOAD_SIZE_MB` | `main.py`, `dashboard.py` | Maximum uploaded statement file size in MB (default: `10`). |
| `MAX_UPLOAD_ROWS` | `main.py`, `dashboard.py` | Maximum parsed transaction rows per upload (default: `5000`). |
| `EXPENSE_API_BASE_URL` | `dashboard.py` | FastAPI base URL read from environment first, then Streamlit secrets (defaults to localhost port `8000` in development; required in production). |
| `EXPENSE_DEPLOYMENT_ENV` | `dashboard.py` | Deployment mode (`development` or `production`); production fails closed if `EXPENSE_API_BASE_URL` is absent. |
| `JWT_SECRET_KEY` | `main.py` | Secret key used to sign and verify HS256 bearer tokens; use a unique strong secret per environment. |
| `JWT_ALGORITHM` | `main.py` | JWT signing algorithm (default: `HS256`). |
| `JWT_EXPIRATION_MINUTES` | `main.py` | Access token lifetime in minutes (default: `60`). |
| `RESEND_API_KEY` | `main.py` | Resend API key for password-reset email delivery. |
| `RESEND_FROM_EMAIL` | `main.py` | Sender address for password-reset emails (verified domain required in production). |
| `PASSWORD_RESET_URL` | `main.py` | Base Streamlit URL embedded in password-reset links (HTTPS deployment URL in production). |
| `MIGRATION_DATABASE_URL` | `scripts/migrations/001`–`006` | Explicit PostgreSQL DSN for versioned DDL migrations; scripts do **not** read `.env` or `db.py`. |
| `ADMIN_BOOTSTRAP_DATABASE_URL` | `scripts/bootstrap_admin.py` | Explicit PostgreSQL DSN for interactive one-time creation of the first active administrator. |
| `TEST_DATABASE_URL` | `test/*_integration.py` | Explicit PostgreSQL DSN for opt-in isolated-schema integration tests (guarded to local test DB). |
| `RUN_POSTGRES_INTEGRATION` | `test/*_integration.py` | Opt-in flag enabling PostgreSQL integration tests when set to `1`. |
| `ALLOW_TEST_DB_DESTRUCTIVE_SETUP` | `test/*_integration.py` | Additional opt-in guard required by the migration/schema integration tests that create and drop temporary test schemas. |

## Local Development Setup

- **Python version:** **Python 3.11+** is required by the pinned runtime dependencies (`pandas==3.0.2` declares `Requires-Python: >=3.11`; FastAPI and Streamlit declare `>=3.10`). The verified canonical DEV virtual environment (`.venv`) runs **Python 3.11.9**.
- **Database requirement:** Normal local application execution connects to the existing **Neon-hosted PostgreSQL DEV database** configured via `DB_*` with `DB_SSLMODE=require`. A local PostgreSQL server is **not** required to run FastAPI and Streamlit against Neon DEV.

On Windows PowerShell (canonical DEV setup):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
```

Install `requirements-dev.txt` for development and testing (it includes `requirements.txt` plus `pytest` and `httpx2`). On macOS or Linux, create `.venv` with `python3.11 -m venv .venv` and activate via `source .venv/bin/activate`.

### Running the Application

Start FastAPI in terminal 1:

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Start Streamlit in terminal 2:

```powershell
.\.venv\Scripts\python.exe -m streamlit run dashboard.py --server.address 127.0.0.1 --server.port 8501
```

In development, Streamlit resolves `EXPENSE_API_BASE_URL` from the environment (or Streamlit secrets) and defaults to `http://127.0.0.1:8000`. In production, set `EXPENSE_DEPLOYMENT_ENV=production` and configure `EXPENSE_API_BASE_URL` explicitly; startup fails closed if it is missing.

Normal application traffic through `db.py` may use the **pooled Neon endpoint** (with `DB_SSLMODE=require`). Never point local development at a production database.

## Database Architecture and Migrations (`001`–`006`)

At startup, `startup_db()` in `main.py` creates only the base tables if absent (`users` with `token_version`, `password_reset_tokens`, and `transactions` plus basic indexes), commits them, and then executes **six fail-closed readiness validators**:

1. `validate_transaction_ownership_schema(conn)` (migration `001`)
2. `validate_user_role_schema(conn)` (migration `002`)
3. `validate_account_currency_schema(conn)` (migration `003`)
4. `validate_merchant_rules_schema(conn)` (migration `004`)
5. `validate_statement_coverage_schema(conn)` (migration `005`)
6. `validate_login_rate_limits_schema(conn)` (migration `006`)

Application startup **never** executes versioned migrations automatically. On a fresh or partially migrated database, startup refuses to serve traffic until the required migrations have been run explicitly in order. **Apply migration `006` before deploying this release**, because `startup_db()` fails closed without `login_rate_limits`.

### Pooled vs. Direct Neon Connections

- **Pooled endpoint (`DB_*`):** Suitable for normal FastAPI runtime traffic.
- **Direct (non-pooler) endpoint (`MIGRATION_DATABASE_URL`):** Use the **direct** Neon connection URL (with SSL required) when running DDL migrations `001`–`006`. Migrations `001`–`005` acquire table locks on `users`/`transactions`, while `006` creates the independent `login_rate_limits` table with zero locks on existing financial tables. Obtain the direct URL from the target Neon branch's connection details (non-pooled option), set `MIGRATION_DATABASE_URL` temporarily in the current shell session only, and remove it immediately afterward.

All six migration scripts require `--schema <schema>`, read only `MIGRATION_DATABASE_URL` from the process environment (they never load `.env` or import `db.py`), run inside a single transaction, and roll back on failure.

### Migration Sequence and Prerequisites

| Order | Module | Prerequisites | Main changes & safeguards |
|---|---|---|---|
| `001` | `scripts.migrations.001_transaction_ownership` | Base `users.id` and `transactions.user_id` (`INTEGER`) | Locks tables, rejects NULL or orphaned `user_id` rows, enforces `NOT NULL` and validated `ON DELETE CASCADE` FK (`fk_transactions_user_id_users`). |
| `002` | `scripts.migrations.002_user_roles` | Base `users` table with `users.token_version` (`INTEGER NOT NULL`) | Adds `users.role` (`TEXT NOT NULL DEFAULT 'user'`, check `user`/`admin`) and `users.is_active` (`BOOLEAN NOT NULL DEFAULT TRUE`), validates existing values, increments `token_version` when adding columns so existing JWTs are invalidated. |
| `003` | `scripts.migrations.003_account_currency` | Base `users`/`transactions` + migrations `001` and `002` | Adds nullable `users.account_currency` (`DEFAULT 'INR'` for new rows) and validated check `account_currency IS NULL OR account_currency = 'INR'`. Recognizes equivalent `NOT VALID` constraints and validates them in place. Leaves existing historical users `NULL` without backfilling or modifying transactions. |
| `004` | `scripts.migrations.004_merchant_rules_and_import_metadata` | Base tables + migrations `001`, `002`, and `003` | Adds `transactions.source_transaction_id`, `normalized_merchant`, `needs_categorization` (`BOOLEAN NOT NULL DEFAULT FALSE`), and `categorization_source` (checked against `keyword_rule`, `merchant_rule`, `manual`, `fallback`, or `NULL`). Creates `user_merchant_rules` (`id`, `user_id` cascading FK, `normalized_merchant`, `display_merchant`, `category` restricted to the 19 supported categories, `created_at`, unique `(user_id, normalized_merchant)`). Flags existing `Others`/NULL/blank rows `needs_categorization = TRUE` without changing historical `category` or `categorization_source`. Does **not** create `user_import_batches` or `currency_code`. |
| `005` | `scripts.migrations.005_statement_coverage` | Base tables + migrations `001`, `002`, `003`, and `004` | Creates `user_statement_coverage` (`id`, `user_id` cascading FK, `period_start`, `period_end`, `source` checked against `extracted_metadata`/`user_confirmed`, `created_at`, check `period_end >= period_start`). Never infers coverage from existing transaction dates. |
| `006` | `scripts.migrations.006_login_rate_limits` | Base tables + migrations `001`–`005` (`user_statement_coverage` present) | Creates independent `login_rate_limits` (`bucket_key` PK hex-64 digest check, `bucket_type` check `login_ip_email`/`login_ip`/`delete_account_user`, `failed_count >= 0`, `window_started_at`, `locked_until` null or `>= window_started_at`, `updated_at DEFAULT NOW()`) and btree cleanup index `idx_login_rate_limits_cleanup (updated_at, locked_until)`. Zero locks or edits on `users`/`transactions`. Stores HMAC-SHA256 digests only. |

Run against the verified target schema in sequence (after verifying the target endpoint and backing up existing data):

```powershell
$env:MIGRATION_DATABASE_URL = "<direct non-pooler PostgreSQL URL for the verified target database>"
.\.venv\Scripts\python.exe -m scripts.migrations.001_transaction_ownership --schema public
.\.venv\Scripts\python.exe -m scripts.migrations.002_user_roles --schema public
.\.venv\Scripts\python.exe -m scripts.migrations.003_account_currency --schema public
.\.venv\Scripts\python.exe -m scripts.migrations.004_merchant_rules_and_import_metadata --schema public
.\.venv\Scripts\python.exe -m scripts.migrations.005_statement_coverage --schema public
.\.venv\Scripts\python.exe -m scripts.migrations.006_login_rate_limits --schema public
Remove-Item Env:MIGRATION_DATABASE_URL -ErrorAction SilentlyContinue
```

### First Administrator Bootstrap

No default administrator account or password exists. After migrations complete, an operator can provision the first active admin interactively using `ADMIN_BOOTSTRAP_DATABASE_URL` (separate from `.env` and startup):

```powershell
$env:ADMIN_BOOTSTRAP_DATABASE_URL = "<explicit PostgreSQL URL for the verified target database>"
.\.venv\Scripts\python.exe -m scripts.bootstrap_admin --schema public
Remove-Item Env:ADMIN_BOOTSTRAP_DATABASE_URL -ErrorAction SilentlyContinue
```

The CLI prompts for name, email, and twice for a 12+ character password, and refuses to run if an active administrator already exists.

## API Endpoints

```text
GET    /
POST   /signup
POST   /login
POST   /logout
GET    /me
GET    /admin/overview
GET    /admin/users
POST   /forgot-password
POST   /reset-password
POST   /upload
GET    /statement-coverage
POST   /statement-coverage
DELETE /delete-transactions
DELETE /delete-account
GET    /summary
GET    /transactions
PUT    /transactions/{transaction_id}/category
GET    /merchant-rules
PUT    /merchant-rules/{rule_id}
DELETE /merchant-rules/{rule_id}
GET    /category-breakdown
GET    /monthly-trend
GET    /insights
GET    /dashboard-overview
GET    /forecast
GET    /anomalies
```

## Upload Format, Import Workflow, and Categorization

Supported statement formats:

- **Tabular exports (`statement_parser.py`):** `CSV`, `TSV`, `XLS` (`xlrd`), `XLSX` (`openpyxl`), and `HTML`/`HTM` tables (`lxml`).
- **Text-based PDFs:** Parsed via `pdfplumber` with `pypdf` page-completeness cross-checks and text fallback (100-page limit; scanned/image-only and partially unreadable PDFs are rejected before database mutation).

Basic CSV columns (common Indian statement aliases such as `Transaction Date`, `Narration`, `Debit`, `Credit`, `Withdrawal`, `Deposit`, `Dr/Cr`, and reference columns are also recognized):

```csv
Date,Description,Amount
2026-01-01,Salary,60000
2026-01-02,Rent,-18000
2026-01-03,Groceries,-450
```

Import workflow in `Import Statements` (`POST /upload`):

1. **Read-only preview (`preview_only=true`):** Validates server-side without modifying database rows and reports detected, valid, invalid, corrected, excluded, and accepted counts plus income/expense totals computed strictly from accepted rows.
2. **Invalid-row review:** Allows inline correction of date, description, or amount, or explicit exclusion of individual invalid rows (`confirm_exclusions=true`). The server independently revalidates every submitted correction.
3. **Duplicate-candidate review:** Flags potential intra-file and existing-account matches (in Append mode) as suggestions only; legitimate repeated purchases remain included unless explicitly excluded.
4. **Append and Replace modes:** Append (default) preserves existing transactions and extends coverage. Replace removes only the authenticated user's existing transactions after explicit confirmation (`confirm_replace=true`), updating transactions and statement coverage atomically in one transaction.
5. **Currency confirmation:** Statement currency hints use only statement-level evidence (headers, explicit currency column, or PDF metadata header lines). New accounts default to `users.account_currency = 'INR'`; legacy `NULL` accounts require explicit user confirmation before committing INR imports. Foreign-currency statements are rejected without conversion.
6. **Statement coverage confirmation:** Uses an extracted statement period only when detection is reliable (for example, explicit PDF header metadata); otherwise requires explicit start and end dates covering all accepted rows. Coverage and transaction mutations commit atomically. Zero-transaction covered months can be confirmed separately via `POST /statement-coverage`.

Categorization, merchant rules, and provenance explanations:

- **Priority order:** (1) user-specific saved merchant rule (`user_merchant_rules`), (2) deterministic keyword rules, (3) `Others` fallback (sets `needs_categorization = TRUE`).
- **Manual review & forward-only rules:** The `Transactions` page lists uncategorized items for manual assignment across all 19 `SUPPORTED_CATEGORIES`, with optional *Remember this merchant* and *Apply to matching uncategorized transactions* actions (never overwriting already categorized rows silently). Editing or deleting saved rules in `Settings` affects future imports only and does not recategorize historical transactions.
- **Provenance explanations & CSV exports:** `GET /transactions` includes an additive `categorization_explanation` derived by `transaction_explanations.py` from recorded `categorization_source` (`merchant_rule`, `manual`, `keyword_rule`, or `fallback`). Historical rows with `NULL` provenance or mismatched current rules report an unavailable explanation rather than inventing provenance. Both `Overview` (`Recent transactions`) and `Transactions` keep a strict 4-column table, and both CSV exports call `csv_export.safe_csv_bytes()` (excluding internal IDs, review flags, and explanation fields, neutralizing leading `=`, `+`, `-`, `@`, `\t`, `\r`, `\n`, `\v`, `\f`, `\uFEFF`, and formula triggers after leading whitespace/control/BOM characters, while keeping numeric `amount` values numeric via `pd.to_numeric`). Display tables remain unchanged.
- **Deferred item:** Database-backed import-batch history (`user_import_batches`), file-hash deduplication, and batch undo are **not** part of migration `004` or the current import workflow.

Limitations: Scanned/image-only PDFs and OCR are unsupported. No bank-specific statement layout is guaranteed.

## Authentication, Analytics, and Academic Research

- **Authentication, rate limiting, account deletion & recovery:** Login issues signed HS256 bearer tokens; protected endpoints derive the user ID exclusively from the verified token. Signup and login `INFO` logs record `user_id` only (no raw email addresses). Failed sign-in and account-deletion attempts are rate-limited in PostgreSQL (`login_rate_limits`) using domain-separated HMAC-SHA256 bucket digests derived from `JWT_SECRET_KEY`: `10` failures / `15` min per `(ip, email)`, `30` failures / `15` min per `ip`, and `10` failures / `15` min per authenticated user on `DELETE /delete-account`. Active locks return `HTTP 429` with `Retry-After` before bcrypt runs; counter storage errors fail closed with `HTTP 503`; unknown and inactive users execute a dummy bcrypt check; successful login clears only `(ip, email)`; expired-row cleanup (`ORDER BY updated_at ASC LIMIT 100 FOR UPDATE SKIP LOCKED`, `24`-hour retention) runs best-effort after committing the failure increment so contention cannot roll back counters. `DELETE /delete-account` requires `{"password": "<current password>"}` (`min_length=1`, `422` if missing/blank), locks `users` where `id = %s AND is_active IS TRUE FOR UPDATE`, returns `HTTP 403` (`Password confirmation failed`) on wrong password (keeping the browser session active), and atomically removes `user_statement_coverage`, `transactions`, the user's rate-limit bucket, and `users` (cascading `user_merchant_rules` and `password_reset_tokens`). Password recovery sends a 15-minute reset link via Resend, stores SHA-256 token hashes, enforces cooldown even on delivery failure, and increments `token_version` upon successful reset to invalidate prior sessions.
- **Reverse-proxy / Render deployment gate:** `main.py` reads the client IP strictly from `request.client.host` and never trusts arbitrary `X-Forwarded-For` headers. Because no `render.yaml`, `Procfile`, or `Dockerfile` is tracked in this repository, verify Render's live Uvicorn Start Command and trusted-proxy configuration (explicit trusted proxy allowlist — **never** wildcard `*`) before enabling per-IP rate limiting in production. Without trusted proxy configuration, all users behind Render's proxy share a single `login_ip` bucket.
- **Currency display:** Outputs use the persisted `users.account_currency` (`INR` when confirmed, `units` when `NULL`). No currency conversion is performed.
- **Coverage-aware monthly averages:** `Average monthly spend` in Overview insights averages expenses across **complete covered months** (counting confirmed zero-transaction complete months as `0.0`), while excluding uncovered and partial months.
- **Coverage-gated forecasting (`analytics.py`):** `monthly_spending_forecast()` requires explicit `coverage_intervals` and **never** infers coverage from transaction dates. Uncovered months remain unknown (not zero), and partial months do not count as complete. A 1-month forecast (mean of the trailing 3 consecutive complete covered months) requires at least 3 consecutive complete covered months; chronological rolling-origin MAE/RMSE vs. the last-observed-month baseline requires at least 2 held-out periods. Outputs carry no confidence interval or accuracy guarantee.
- **Unusual-spending alerts (`analytics.py`):** `detect_unusual_spending()` compares each expense against earlier same-category expenses using a robust median/MAD rule (`minimum_history=3`, `threshold=3.5`). Results are review indicators, not fraud findings.
- **Academic research separation (`research/`):** All synthetic benchmark and academic experiment code is isolated under [`research/`](research/README.md) — including `research/research_evaluation.py` (fixed rule-vs-Naive-Bayes and anomaly benchmarks), Multinomial Naive Bayes / Logistic Regression / mask-disjoint LIME evaluation, and rolling-origin ARIMA forecasting. **No research endpoint or `Research` tab is exposed in the production API or dashboard**, **LIME and ARIMA are not production features**, and optional research packages (`scikit-learn`, `lime`, `statsmodels`, `scipy`) are intentionally excluded from `requirements.txt`.

### Forecast Evaluation CLI

`scripts/evaluate_forecast.py` requires at least one explicit `--coverage START:END` interval (`YYYY-MM-DD:YYYY-MM-DD`). Statement coverage is **never** inferred from transaction dates. Repeat `--coverage` for multiple non-contiguous periods.

```powershell
.\.venv\Scripts\python.exe scripts\evaluate_forecast.py path\to\transactions.csv --coverage 2026-08-01:2026-11-30
```

The input CSV must contain `date` and signed `amount` columns (expenses negative); invalid rows are skipped and JSON forecast/evaluation output is printed to stdout.

## Automated Testing

See [`docs/LOCAL_SETUP_AND_VALIDATION.md`](docs/LOCAL_SETUP_AND_VALIDATION.md) for the complete validation record.

GitHub Actions runs two separate suites on pushes to `Dev`, `test`, and `main`, and on pull requests targeting `test` or `main`:

- The non-PostgreSQL safe suite runs with `pytest -m "not integration"`.
- The PostgreSQL integration suite provisions a fresh local PostgreSQL database named `expense_intelligence_test` on the runner, enables the two explicit integration-test opt-ins, and runs `pytest -m integration`.

The integration tests validate the exact database name, port, and loopback server address before opening connections. They use uniquely named temporary schemas and guarded cleanup. CI never connects to Neon, Render, Streamlit Cloud, or any shared/production database.

Run the non-PostgreSQL safe test suite (excluding `integration`-marked tests defined in `pytest.ini`):

```powershell
$env:JWT_SECRET_KEY = "local-test-only-not-for-production"
Remove-Item Env:RUN_POSTGRES_INTEGRATION -ErrorAction SilentlyContinue
Remove-Item Env:ALLOW_TEST_DB_DESTRUCTIVE_SETUP -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m pytest -m "not integration" -q
```

Recorded test results (kept separate because they were executed in separate runs):

- **Latest non-PostgreSQL safe suite (`feature/security-hardening`, reconciled onto `ea657cdc`):** `450 passed, 2 skipped, 49 deselected, 3 warnings` (pre-existing `DeprecationWarning` entries from `main.py` `@app.on_event("startup")`, `fastapi/applications.py`, and `starlette/testclient.py`).
- **Isolated research test suite (`feature/security-hardening`, `.venv-research`):** `34 passed, 2 warnings` across `research/tests/`.
- **PostgreSQL integration suite (`49` tests marked `integration`):** Pending execution on the disposable loopback PostgreSQL runner (GitHub Actions CI or local `expense_intelligence_test`); not executed against Neon DEV `public` or Neon PROD (prior recorded run prior to migration `006`: `44 passed`).

The suites above are separate results and were not executed in a single combined run. Optional research tests requiring `scikit-learn`, `lime`, or `statsmodels` skip cleanly when run in `.venv` without `requirements-research.txt`; see [`research/README.md`](research/README.md).

## Demo Data and Documentation

- Synthetic INR demonstration statements and preview-only samples: [`demo_data/statements/README.md`](demo_data/statements/README.md) (no real data, no passwords stored).
- Local setup and validation details: [`docs/LOCAL_SETUP_AND_VALIDATION.md`](docs/LOCAL_SETUP_AND_VALIDATION.md).
- Academic research consolidation and reproduction notes: [`research/README.md`](research/README.md).
