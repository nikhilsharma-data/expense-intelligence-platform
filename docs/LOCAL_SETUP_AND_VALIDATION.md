# Local Setup and Validation

Current verified setup and validation record for the canonical DEV repository (`Expense_Tracker`) on branch `viva-release-cleanup` (post-Phase 9D.5 viva cleanup).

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

## Required Schema Readiness and Migrations (`001`–`005`)

`startup_db()` in `main.py` creates base tables if missing (`users` with `token_version`, `password_reset_tokens`, `transactions`), commits them, and runs five fail-closed readiness validators:

1. `validate_transaction_ownership_schema(conn)` — migration `001`
2. `validate_user_role_schema(conn)` — migration `002`
3. `validate_account_currency_schema(conn)` — migration `003`
4. `validate_merchant_rules_schema(conn)` — migration `004`
5. `validate_statement_coverage_schema(conn)` — migration `005`

Startup **does not** execute versioned migrations automatically. When migrating a verified target schema:

- Set `MIGRATION_DATABASE_URL` temporarily in the current PowerShell process using the **direct (non-pooler) Neon endpoint** (SSL required). Migration scripts never read `.env` or `db.py`.
- Run migrations in strict order with `--schema public`:

```powershell
$env:MIGRATION_DATABASE_URL = "<direct non-pooler PostgreSQL URL for the verified target database>"
.\.venv\Scripts\python.exe -m scripts.migrations.001_transaction_ownership --schema public
.\.venv\Scripts\python.exe -m scripts.migrations.002_user_roles --schema public
.\.venv\Scripts\python.exe -m scripts.migrations.003_account_currency --schema public
.\.venv\Scripts\python.exe -m scripts.migrations.004_merchant_rules_and_import_metadata --schema public
.\.venv\Scripts\python.exe -m scripts.migrations.005_statement_coverage --schema public
Remove-Item Env:MIGRATION_DATABASE_URL -ErrorAction SilentlyContinue
```

See the migration table in [`../README.md`](../README.md) for prerequisites and constraints. First-administrator provisioning uses `scripts.bootstrap_admin --schema public` with `ADMIN_BOOTSTRAP_DATABASE_URL`.

## Forecast CLI Check

`scripts/evaluate_forecast.py` requires at least one explicit `--coverage START:END` interval (`YYYY-MM-DD:YYYY-MM-DD`) and never infers coverage from transaction dates:

```powershell
.\.venv\Scripts\python.exe scripts\evaluate_forecast.py path\to\transactions.csv --coverage 2026-08-01:2026-11-30
```

Repeat `--coverage` for multiple non-contiguous statement periods.

## Automated Validation Results

The suites below were executed separately and are intentionally reported separately (do **not** treat them as a single combined run).

### 1. Latest Non-PostgreSQL Safe Suite (Viva Cleanup)

Command:

```powershell
$env:JWT_SECRET_KEY = "local-test-only-not-for-production"
Remove-Item Env:RUN_POSTGRES_INTEGRATION -ErrorAction SilentlyContinue
Remove-Item Env:ALLOW_TEST_DB_DESTRUCTIVE_SETUP -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m pytest -m "not integration" -q
```

Recorded result:

```text
384 passed, 2 skipped, 44 deselected, 3 warnings in 51.60s
```

- **Failures:** `0`
- **Change vs. Phase 9D.5 (`387 passed`):** Three tests targeting the removed `/research-evaluation` endpoint and `main.get_research_evaluation_payload()` cache helper were removed (`2` from `test/test_auth.py`, `1` from relocated `research/tests/test_research_evaluation.py`).
- **Deselected:** `44` tests marked `integration` (defined in `pytest.ini`).
- **Pre-existing deprecation warnings (`3`):**
  1. `main.py:937` — FastAPI `@app.on_event("startup")` deprecated in favor of lifespan handlers.
  2. `.venv\Lib\site-packages\fastapi\applications.py:4656` — FastAPI `router.on_event` deprecation propagation.
  3. `.venv\Lib\site-packages\starlette\testclient.py:53` — `anyio.abc.BlockingPortal` alias deprecated.
- **Optional research tests:** `research/tests/test_categorization_models.py` and the `statsmodels`-dependent test in `research/tests/test_forecasting_research.py` skip cleanly in `.venv` because optional research dependencies (`requirements-research.txt`: `scikit-learn`, `lime`, `statsmodels`, `scipy`) are intentionally not installed in production `requirements.txt`. `research/tests/test_research_evaluation.py` runs using the application's development environment (importing `main.categorize` and `analytics.detect_unusual_spending`) without depending on ML packages installed in another worktree.

### 2. Isolated Research Test Suite (Viva Cleanup)

Executed using Python `3.11.9` with the optional research dependencies listed in [`../requirements-research.txt`](../requirements-research.txt) (no packages installed into production `requirements.txt`):

```text
34 passed, 2 warnings in 83.15s (0:01:23)
```

Covers `research/tests/test_categorization_models.py`, `research/tests/test_forecasting_research.py`, and `research/tests/test_research_evaluation.py`. For independent `.venv-research` setup, see [`../research/README.md`](../research/README.md).

### 3. PostgreSQL Integration Suite

GitHub Actions provisions a disposable PostgreSQL instance on the runner and creates only the explicitly named `expense_intelligence_test` database. The workflow sets `RUN_POSTGRES_INTEGRATION=1`, `ALLOW_TEST_DB_DESTRUCTIVE_SETUP=1`, and `TEST_DATABASE_URL` for that job only.

The integration-test connector independently verifies the exact database name, port `5432`, and loopback server address before connecting. It rejects non-loopback targets, libpq host/service overrides, unexpected schema names, and non-empty public schemas. Test fixtures create uniquely named temporary schemas and drop them without cascading cleanup. **The CI integration job never connects to Neon or any deployed application database.**

Historical local validation recorded:
- **Recorded result:** `44 passed` against an isolated local PostgreSQL test database using uniquely named temporary schemas.
- **Integration modules in `test/`:**
  - `test_db_integration.py`
  - `test_migration_rehearsal_integration.py`
  - `test_account_currency_migration_integration.py`
  - `test_merchant_rules_migration_integration.py`
  - `test_statement_coverage_migration_integration.py`
- **Note:** `test_transaction_ownership_migration.py` is also marked `@pytest.mark.integration` and uses `RUN_POSTGRES_INTEGRATION=1`.

### 4. Manual / Visual Status Note (Phase 9D.5)

- Phase 9D.5 verified the updated coverage-aware monthly average (`41,067 INR` across 5 complete covered months including confirmed zero-transaction June 2026) and Settings delete-alert contrast in live browser checks, and validated the final HTML chip donut legend via automated unit tests (`test_dashboard_overview.py`).
- Live browser visual verification of the **final** HTML chip donut legend (`970x722` and `1440x900`) was blocked by browser-subagent quota exhaustion (`HTTP 429`) and remains a manual visual check item.
