# Local Setup and Validation

Current verified setup and validation record for the canonical DEV repository (`Expense_Tracker`) on branch `feature/security-hardening` (reconciled onto production `main` @ `ea657cdc19fae3f4452775f279c27c149ae3c382`).

## Environment

- **Operating system:** Windows (PowerShell)
- **Python runtime (verified `.venv`):** `Python 3.11.9`
- **Dependency requirement:** `Python >=3.11` (`pandas==3.0.2` declares `Requires-Python: >=3.11`; `fastapi==0.135.3` and `streamlit==1.56.0` declare `>=3.10`). No `pyproject.toml`, `runtime.txt`, or `.python-version` file pins a higher version.
- **Virtual environment:** `.venv` (packages installed from `requirements-dev.txt`, which includes `requirements.txt` plus `pytest>=8,<9` and `httpx2>=2.16,<3`).
- **Database for local app execution:** Existing **Neon-hosted PostgreSQL DEV database** configured via `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, and `DB_SSLMODE=require`. A local PostgreSQL database is **not** required to run FastAPI and Streamlit against Neon DEV.
- **Database for opt-in integration tests:** Separate isolated local PostgreSQL test database referenced only by `TEST_DATABASE_URL` when `RUN_POSTGRES_INTEGRATION=1` (and `ALLOW_TEST_DB_DESTRUCTIVE_SETUP=1` where required).

Never commit `.env` or record real hostnames, connection strings, passwords, JWT secrets, or API keys in documentation.

### Environment Separation

- **Local ignored `.env`:** existing **Neon DEV** credentials only.
- **Render private environment variables:** **Neon PROD** credentials and production JWT secret.
- **Streamlit Community Cloud Secrets:** `EXPENSE_API_BASE_URL` and `EXPENSE_DEPLOYMENT_ENV=production` only.
- **GitHub:** safe `.env.example` placeholders only.

## Startup Commands

Start FastAPI (terminal 1):

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Start Streamlit (terminal 2):

```powershell
.\.venv\Scripts\python.exe -m streamlit run dashboard.py --server.address 127.0.0.1 --server.port 8501
```

In development, Streamlit defaults `EXPENSE_API_BASE_URL` to `http://127.0.0.1:8000` when unset. Normal application traffic via `db.py` may use the **pooled Neon endpoint** (`DB_SSLMODE=require`).

## Required Schema Readiness and Migrations (`001`–`006`)

`startup_db()` in `main.py` creates base tables if missing (`users` with `token_version`, `password_reset_tokens`, `transactions`), commits them, and runs six fail-closed readiness validators:

1. `validate_transaction_ownership_schema(conn)` — migration `001`
2. `validate_user_role_schema(conn)` — migration `002`
3. `validate_account_currency_schema(conn)` — migration `003`
4. `validate_merchant_rules_schema(conn)` — migration `004`
5. `validate_statement_coverage_schema(conn)` — migration `005`
6. `validate_login_rate_limits_schema(conn)` — migration `006`

Startup **does not** execute versioned migrations automatically. **Apply migration `006` before deploying this release**, because `startup_db()` refuses to serve traffic without `login_rate_limits`. When migrating a verified target schema:

- Set `MIGRATION_DATABASE_URL` temporarily in the current PowerShell process using the **direct (non-pooler) Neon endpoint** (SSL required). Migration scripts never read `.env` or `db.py`.
- Run migrations in strict order with `--schema public`:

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

See the migration table in [`../README.md`](../README.md) for prerequisites and constraints. First-administrator provisioning uses `scripts.bootstrap_admin --schema public` with `ADMIN_BOOTSTRAP_DATABASE_URL`.

## Security Hardening, Proxy Assumptions & Deployment Order

- **Unified formula-safe CSV export (`csv_export.py`):** Both `Export current page as CSV` and `Prepare CSV export of all filtered results` cast `amount` with `pd.to_numeric(..., errors="coerce")` and serialize through `safe_csv_bytes()`. `neutralize_spreadsheet_formula()` prefixes `'` before any text starting with `=`, `+`, `-`, `@`, `\t`, `\r`, `\n`, `\v`, `\f`, or `\uFEFF` (and formula triggers after leading whitespace/control/BOM characters), preserving numeric positive/negative amounts and leaving displayed tables unchanged.
- **Password-confirmed account deletion & redacted auth logs:** `DELETE /delete-account` enforces `DeleteAccountRequest(password: str = Field(..., min_length=1))` (`422` if missing/blank), locks `users` (`id = %s AND is_active IS TRUE FOR UPDATE`), returns `HTTP 403` (`Password confirmation failed`) on wrong password (preserving browser session), throttles failures (`10` / `15` min per user), and atomically deletes user-owned rows (`user_statement_coverage`, `transactions`, the user's rate-limit bucket, and `users`, cascading `user_merchant_rules` and `password_reset_tokens`). Signup and login `INFO` logs emit `user_id` only (no raw email addresses).
- **Durable PostgreSQL rate limiting (`login_rate_limits`):** `login_ip_email` (`10` / `15` min), `login_ip` (`30` / `15` min), and `delete_account_user` (`10` / `15` min) store HMAC-SHA256 digests keyed from `JWT_SECRET_KEY`. Active locks return `HTTP 429` + `Retry-After` before bcrypt runs; counter storage errors fail closed with `HTTP 503`; unknown/inactive accounts run dummy bcrypt verification; successful login clears only `login_ip_email`; expired-row cleanup (`ORDER BY updated_at ASC LIMIT 100 FOR UPDATE SKIP LOCKED`, `24`-hour retention) executes best-effort after the failure counter commits so contention never rolls back counters.
- **Proxy trust assumptions & Render deployment blocker:** `main.py` reads `request.client.host` directly and ignores arbitrary `X-Forwarded-For` headers. No `render.yaml`, `Procfile`, or `Dockerfile` exists in the repo, so Render's Uvicorn start command (`--proxy-headers` / `--forwarded-allow-ips`) is unverified. Do **not** enable wildcard `*` proxy trust, and do **not** enable per-IP enforcement in production until Render's actual proxy header semantics and trusted proxy allowlist are confirmed (otherwise all clients share one `login_ip` bucket).
- **Rollout order:** (1) Pass all safe + `49` disposable loopback PostgreSQL integration tests (CI or local `expense_intelligence_test`); (2) Verify Render trusted-proxy config; (3) Confirm Neon PROD snapshot/recovery point; (4) Apply migration `006` via direct non-pooler `MIGRATION_DATABASE_URL` (zero locks or edits on `users`/`transactions`); (5) Deploy FastAPI, then Streamlit; (6) Run read-only smoke checks.
- **Rollback strategy:** Roll back Render/Streamlit to `ea657cdc19fae3f4452775f279c27c149ae3c382` (zero data loss; additive `login_rate_limits` table is safely ignored by `001`–`005` validators). Only if explicitly required, drop `public.login_rate_limits` afterward (no dependent tables).

## Forecast CLI Check

`scripts/evaluate_forecast.py` requires at least one explicit `--coverage START:END` interval (`YYYY-MM-DD:YYYY-MM-DD`) and never infers coverage from transaction dates:

```powershell
.\.venv\Scripts\python.exe scripts\evaluate_forecast.py path\to\transactions.csv --coverage 2026-08-01:2026-11-30
```

Repeat `--coverage` for multiple non-contiguous statement periods.

## Automated Validation Results

The suites below were executed separately and are intentionally reported separately (do **not** treat them as a single combined run).

### 1. Latest Non-PostgreSQL Safe Suite (`feature/security-hardening`)

Command:

```powershell
$env:JWT_SECRET_KEY = "local-test-only-not-for-production"
Remove-Item Env:RUN_POSTGRES_INTEGRATION -ErrorAction SilentlyContinue
Remove-Item Env:ALLOW_TEST_DB_DESTRUCTIVE_SETUP -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m pytest -m "not integration" -q
```

Recorded result:

```text
450 passed, 2 skipped, 49 deselected, 3 warnings in 101.63s (0:01:41)
```

- **Exit code:** `0` (`0` failures)
- **Deselected:** `49` tests marked `integration` (defined in `pytest.ini`).
- **Pre-existing deprecation warnings (`3`):**
  1. `main.py:1166` — FastAPI `@app.on_event("startup")` deprecated in favor of lifespan handlers.
  2. `.venv\Lib\site-packages\fastapi\applications.py:4656` — FastAPI `router.on_event` deprecation propagation.
  3. `.venv\Lib\site-packages\starlette\testclient.py:53` — `anyio.abc.BlockingPortal` alias deprecated.
- **Optional research tests:** `research/tests/test_categorization_models.py` and the `statsmodels`-dependent test in `research/tests/test_forecasting_research.py` skip cleanly in `.venv` because optional research dependencies (`requirements-research.txt`: `scikit-learn`, `lime`, `statsmodels`, `scipy`) are intentionally not installed in production `requirements.txt`. `research/tests/test_research_evaluation.py` runs using the application's development environment (importing `main.categorize` and `analytics.detect_unusual_spending`) without depending on ML packages installed in another worktree.

### 2. Isolated Research Test Suite (`feature/security-hardening`)

Executed using `.venv-research` (`Python 3.11.9`) with the optional research dependencies listed in [`../requirements-research.txt`](../requirements-research.txt) (no packages installed into production `requirements.txt`, no `PYTHONPATH` override):

```text
34 passed, 2 warnings in 130.39s (0:02:10)
```

- **Exit code:** `0` (`0` failures)

Covers `research/tests/test_categorization_models.py`, `research/tests/test_forecasting_research.py`, and `research/tests/test_research_evaluation.py`. For independent `.venv-research` setup, see [`../research/README.md`](../research/README.md).

### 3. PostgreSQL Integration Suite (`49` tests — Pending Disposable Loopback Run)

GitHub Actions provisions a disposable PostgreSQL instance on the runner and creates only the explicitly named `expense_intelligence_test` database. The workflow sets `RUN_POSTGRES_INTEGRATION=1`, `ALLOW_TEST_DB_DESTRUCTIVE_SETUP=1`, and `TEST_DATABASE_URL` for that job only.

The integration-test connector independently verifies the exact database name, port `5432`, and loopback server address before connecting (and supports an explicit opt-in `ALLOW_NEON_DEV_SCHEMA_TESTS=1` direct-DEV guard tested by `test/test_integration_db_guard.py`). **The CI integration job never connects to Neon or any deployed application database.**

- **Status for `feature/security-hardening`:** **BLOCKED / not yet executed locally** (`TEST_DATABASE_URL` unset across Process/User/Machine; do not run destructive setup on Neon DEV `public` or Neon PROD). Must pass all `49` tests on GitHub Actions CI or local loopback `expense_intelligence_test` before release.
- **Prior recorded run (before migration `006`):** `44 passed` against an isolated local PostgreSQL test database using uniquely named temporary schemas.
- **Integration modules in `test/`:**
  - `test_db_integration.py`
  - `test_migration_rehearsal_integration.py`
  - `test_account_currency_migration_integration.py`
  - `test_merchant_rules_migration_integration.py`
  - `test_statement_coverage_migration_integration.py`
  - `test_login_rate_limits_migration_integration.py`
- **Note:** `test_transaction_ownership_migration.py` is also marked `@pytest.mark.integration` and uses `RUN_POSTGRES_INTEGRATION=1`.

### 4. Manual / Visual Status Note (Phase 9D.5)

- Phase 9D.5 verified the updated coverage-aware monthly average (`41,067 INR` across 5 complete covered months including confirmed zero-transaction June 2026) and Settings delete-alert contrast in live browser checks, and validated the final HTML chip donut legend via automated unit tests (`test_dashboard_overview.py`).
- Live browser visual verification of the **final** HTML chip donut legend (`970x722` and `1440x900`) was blocked by browser-subagent quota exhaustion (`HTTP 429`) and remains a manual visual check item.
