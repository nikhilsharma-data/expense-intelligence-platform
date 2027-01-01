# Academic Research Consolidation (`research/`)

This directory preserves the M.Tech Software Systems experimental research artifacts for the Expense Intelligence Platform, isolated from production application code (`main.py`, `dashboard.py`, `analytics.py`, `transaction_explanations.py`, and database migrations).

## Production vs. Research Boundary

- **Production transaction categorization** uses deterministic keyword rules, user-saved merchant rules (`user_merchant_rules`), and manual category assignment. Production explanations (`transaction_explanations.py`) report only those real provenance sources (`keyword_rule`, `merchant_rule`, `manual`, `fallback`, or unavailable for historical `NULL` provenance).
- **LIME, Multinomial Naive Bayes, and Logistic Regression** (`categorization_research.py`) are **not** integrated into production categorization or user-facing transaction explanations.
- **ARIMA forecasting** (`forecasting_research.py`) is **not** integrated into production forecasting. Production forecasting (`analytics.py`) uses coverage-gated arithmetic mean over consecutive complete covered months (minimum 3 months).
- Research dependencies (`scikit-learn`, `lime`, `statsmodels`, `scipy`) are intentionally **not** added to production `requirements.txt`.

## Consolidated Inventory and Deduplication

Source worktrees remain untouched as backups (`Expense_Tracker-ux` and `Expense_Tracker-ux-integration`).

| Canonical DEV path | Origin | SHA-256 | Notes |
|---|---|---|---|
| `research/__init__.py` | New package marker | `5BD018A16D9AB9987CBB56233BEA7EF6AC4B34FAA207A0003F93F72D42904B6B` | Keeps research modules grouped under `research/` |
| `research/categorization_research.py` | `Expense_Tracker-ux/categorization_research.py` | `1DC06C026D5E2DBD0AC4D260E949CDBFE2A958659305C88EC343E6C411B4E71C` *(original import)* | Import updated to `from research.research_evaluation import CATEGORIES` during viva cleanup (methodology unchanged) |
| `research/research_evaluation.py` | Relocated from root `research_evaluation.py` | — | Synthetic keyword-vs-NB and median/MAD anomaly benchmarks; no longer exposed by production API or dashboard |
| `research/docs/CATEGORIZATION_RESEARCH_NOTES.md` | `Expense_Tracker-ux/docs/CATEGORIZATION_RESEARCH_NOTES.md` | `0A87B2D822AA2A6627FBCDAA105F84535EBE4C556B7CA59C6E495DBB262B9689` | Byte-identical copy |
| `research/forecasting_research.py` | `Expense_Tracker-ux` / `ux-integration` | `9AE6424B06F39BE5382920FBC7294515D1A50FE00A6DD6E53910E15FBFD6E440` | Verified byte-identical across both UX worktrees; single copy retained |
| `research/docs/ARIMA_SYNTHETIC_EXPERIMENT_REPORT.md` | `Expense_Tracker-ux` / `ux-integration` | `AF4DD7979F10B90D0CB03A1E38A8148C0F82ABA53DA48C330377FD51D3833254` | Verified byte-identical across both UX worktrees; single copy retained |
| `research/tests/test_categorization_models.py` | Adapted from `Expense_Tracker-ux/test/test_categorization_models.py` | `F425B4ECB756C2E66C2965B8EBD6C3D390B9D583030CB693FEFBD0C7D6C2DB31` *(prior to import update)* | Added `sys.path` setup + `pytest.importorskip` guards for `sklearn`/`lime`; removed 4 stale `ux` production-explanation tests superseded by `test/test_transaction_explanations.py`; updated import to `research.research_evaluation` |
| `research/tests/test_research_evaluation.py` | Relocated from `test/test_research_evaluation.py` | — | Preserves all 5 synthetic evaluation tests; removed only the deleted `main.get_research_evaluation_payload` cache test |
| `research/tests/test_forecasting_research.py` | Adapted from `Expense_Tracker-ux/test/test_forecasting_research.py` | `D9E9C101F57DE93F4BD200AC48E4998B30B9974A08DF8B8EAE27F41572D36AAD` | Added `sys.path` setup + explicit `coverage_intervals=[(date(2024, 1, 1), date(2024, 4, 30))]` for Phase 7 production baseline check |

Original forecasting test file hash (identical in both UX worktrees prior to adaptation): `D4A81BCA755E48DBD4163CE486000A7FF231E19007BB633990725F7CD094DFD4`.

## Reproduction Environment

Historical reproduction on 2026-12-24 used Python `3.11.9` with optional research dependencies installed separately from production `requirements.txt` (no PostgreSQL connection):

- Python: `3.11.9`
- NumPy: `2.4.6` *(resolved transitively by pandas/scikit-learn/statsmodels)*
- SciPy: `1.17.1`
- scikit-learn: `1.7.2`
- lime: `0.2.0.1`
- statsmodels: `0.15.0`

Exact optional research packages are recorded in [`../requirements-research.txt`](../requirements-research.txt).

---

## Experiment 1: Categorization Classifiers and Mask-Disjoint LIME Evaluation

Full protocol notes: [CATEGORIZATION_RESEARCH_NOTES.md](docs/CATEGORIZATION_RESEARCH_NOTES.md).

### Objectives
- Compare simple bag-of-words ML candidates (`Multinomial Naive Bayes`, `Logistic Regression`) against the production keyword-rule baseline on a merchant-grouped synthetic dataset.
- Measure local surrogate explanation fidelity and seed-to-seed stability for LIME (`LimeTextExplainer`) using a mask-disjoint holdout protocol that prevents duplicate perturbation masks from leaking across fit/holdout folds.

### Dataset and Evaluation Design
- Deterministic dataset `synthetic-merchant-grouped-v1`, seed `41032`.
- `912` synthetic descriptions across `19` supported categories (`48` per category).
- Splits: `456` train (`76` merchant groups), `228` validation (`38` groups), `228` held-out challenge (`38` groups). Distinct template families per split; no exact cross-split duplicates.
- Features: `CountVectorizer` word unigrams/bigrams fit on training data only. Model selection uses validation macro-F1 (then accuracy); challenge labels are never used for fitting or selection.
- Ambiguity subsets: generic reference-only narrations (`76` train, `38` validation, `38` challenge) whose source label cannot be inferred from text alone.
- Target-category wording audit: exact category words appear in `12` train, `5` validation, and `9` challenge descriptions (authored semantic cues constituting target-word leakage that can inflate scores).

### Reproduced Classification Results (Exact Match to Prior Report)

Selected model (by validation macro-F1): **`logistic_regression`**.

| Method | Validation Accuracy | Validation Macro-F1 | Challenge Accuracy | Challenge Macro-F1 |
|---|---:|---:|---:|---:|
| Keyword rules baseline | `0.1535` | `0.1452` | `0.1623` | `0.1528` |
| Multinomial Naive Bayes | `0.3947` | `0.4229` | `0.6272` | `0.6691` |
| Logistic Regression | `0.4605` | `0.4856` | `0.6930` | `0.7241` |

Additional Logistic Regression diagnostics:
- Challenge **ambiguous** (`n=38`): accuracy `0.0526`, macro-F1 `0.0053`.
- Challenge **non-ambiguous** (`n=190`): accuracy `0.8211`, macro-F1 `0.8185`.
- Validation-only score-review curve best point (optimistic; **not recommended for production**): score cutoff `0.077262`, accepted `206/228` (`90.35%` coverage), accuracy `0.5049`, macro-F1 `0.5297`, `0/38` ambiguous rows referred, `22` non-ambiguous rows referred.

### Reproduced LIME Single-Example Explanation (`INDIAN OIL PETROL PUMP`)
- **Multinomial Naive Bayes:** predicted `Fuel` (model score `0.490104`); `PETROL` `+0.432873`, `OIL` `-0.001347`, `INDIAN` `-0.00133`, `PUMP` `-0.001289`.
- **Logistic Regression:** predicted `Fuel` (model score `0.149425`); `PETROL` `+0.090073`, `OIL` `-0.00028`, `INDIAN` `-0.000277`, `PUMP` `-0.000268`.
- Scores come from `predict_proba` and are not calibrated confidence or correctness guarantees.

### Reproduced Mask-Disjoint LIME Evaluation (Exact Match to Prior Report)
- Evaluation set: `38` fixed-order challenge descriptions (`1` contextual + `1` ambiguous per category) × `3` seeds (`41032`, `41033`, `41034`) = `114` neighborhoods, `400` perturbation rows per seed.
- Split protocol: rows grouped by exact binary word-mask vector so every occurrence stays in one fold; original all-words row forced into fitting; `~20%` holdout target by row multiplicity; at least 2 unique masks per fold. Zero cross-split duplicate masks across all `114` neighborhoods (`complete_neighborhood_count = 114`, `0` insufficient-mask seeds).
- Stability metric: signed top-8 word set overlap (Jaccard), including ties at cutoff; missing features lower overlap; sign flips do not match.

| Model | Descriptions | Macro Holdout Weighted R² | Macro Signed Top-Word Jaccard | Contextual R² / Jaccard (`n=19`) | Ambiguous R² / Jaccard (`n=19`) | Negative / Undefined / Insufficient-Mask Seeds |
|---|---:|---:|---:|---:|---:|---:|
| Multinomial Naive Bayes | `38` | `0.947886` | `0.588162` | `0.904247` / `0.589022` | `0.991525` / `0.587302` | `0 / 0 / 0` |
| Logistic Regression | `38` | `0.977222` | `0.602581` | `0.962918` / `0.617859` | `0.991525` / `0.587302` | `0 / 0 / 0` |

> **Withdrawn prior row-index metrics:** Earlier row-index split numbers documented in `CATEGORIZATION_RESEARCH_NOTES.md` (NB R² `0.960940` / overlap `0.772971`; LR R² `0.984789` / overlap `0.777702`) are **withdrawn** due to identical masks crossing fit/holdout folds and earlier tie-handling defects. Do not cite those figures as valid results.

### Interpretation and Limitations
- High mask-disjoint R² indicates local surrogate agreement with the classifier on perturbed synthetic inputs, **not** classifier accuracy, real-world explanation correctness, or human usefulness.
- Challenge descriptions contain synthetic templates, a small fixed sample (`38` examples for LIME), and `9` target-category word matches.
- LIME masks individual tokens independently while `CountVectorizer` uses correlated unigram/bigram features, creating representation mismatch and implausible perturbed phrases.
- Real-user, independently labeled, privacy-reviewed bank narration datasets remain required before considering any ML categorizer or confidence-based review cutoff.

---

## Experiment 2: Synthetic Rolling-Origin ARIMA Forecasting Evaluation

Full protocol and per-profile results: [ARIMA_SYNTHETIC_EXPERIMENT_REPORT.md](docs/ARIMA_SYNTHETIC_EXPERIMENT_REPORT.md).

### Objectives
- Benchmark origin-local AIC-selected `ARIMA` against `last_month_baseline` and `three_month_moving_average` on diverse synthetic monthly expenditure profiles without future-data leakage.

### Dataset and Evaluation Design
- Fixed seed: `73921`, generated via `numpy.random.SeedSequence([73921, profile_index])`.
- `20` profiles × `60` complete monthly observations (`2018-01` through `2022-12`) = `1,200` values in synthetic nonnegative units: `stable` (3), `gradual_upward_trend` (3), `gradual_downward_trend` (3), `seasonal` (3), `high_variability` (2), `occasional_spikes` (2), `irregular` (2), `low_intermittent` (2).
- Splits: `36` initial training months (`2018-01`–`2020-12`), `12` validation months (`2021-01`–`2021-12`, `t=36..47`), `12` independent test months (`2022-01`–`2022-12`, `t=48..59`).
- Candidate orders: `(0,0,0)`, `(1,0,0)`, `(0,1,0)`, `(1,0,1)` fitted only to `values[:t]`; lowest finite AIC wins among converged fits without `ConvergenceWarning`. Negative predictions are clipped to `0`.
- Global method selection per horizon uses lowest validation mean per-profile MAE (then RMSE), frozen before evaluating test metrics.

### Reproduced Aggregate Results (Mean Per-Profile MAE / RMSE, Exact Match)

| Horizon | Split | Windows | Last-Month Baseline | Three-Month Moving Average | ARIMA |
|---|---|---:|---:|---:|---:|
| 1-month | validation | `240` | `338.3676 / 487.0054` | `297.2067 / 396.7115` | **`257.2001 / 355.4719`** |
| 1-month | test | `240` | `222.9450 / 279.6843` | **`191.9655`** / `244.5634` | `195.3634` / **`241.4230`** |
| 3-month overlapping | validation | `200` | `898.1075 / 1200.6627` | `718.5822 / 873.5091` | **`554.0030 / 651.4489`** |
| 3-month overlapping | test | `200` | `540.9749 / 676.0070` | **`437.9173`** / `541.1035` | `446.8146` / **`513.8146`** |
| 3-month non-overlapping | validation | `80` | `879.4670 / 1135.1063` | `678.5055 / 846.1931` | **`514.8314 / 608.4909`** |
| 3-month non-overlapping | test | `80` | `495.7956 / 601.9732` | **`418.3306`** / `517.4110` | `444.7449` / **`503.3863`** |

Pooled `three_month_total` MAE / RMSE:
- 3-month overlapping validation: Last `898.1076 / 1961.1126`, Mean-3 `718.5822 / 1311.1078`, ARIMA `554.0029 / 941.4121`.
- 3-month overlapping test: Last `540.9750 / 928.3489`, Mean-3 `437.9173 / 693.8293`, ARIMA `446.8145 / 618.3098`.
- 3-month non-overlapping validation: Last `879.4670 / 1962.7277`, Mean-3 `678.5055 / 1234.8563`, ARIMA `514.8314 / 867.8909`.
- 3-month non-overlapping test: Last `495.7956 / 780.7705`, Mean-3 `418.3306 / 681.9952`, ARIMA `444.7449 / 615.9623`.

### Fit Diagnostics
- **Validation (`240` origins):** `0` failed ARIMA origins, `40` candidate `ConvergenceWarning` rejections, `0` insufficient-history/missing-dependency origins, `10` negative forecast clips. Selected orders: `(0,0,0)=8`, `(0,1,0)=25`, `(1,0,0)=7`, `(1,0,1)=200`.
- **Independent test (`240` origins):** `0` failed ARIMA origins, `55` candidate `ConvergenceWarning` rejections, `0` insufficient-history/missing-dependency origins, `3` negative forecast clips. Selected orders: `(0,1,0)=41`, `(1,0,0)=14`, `(1,0,1)=185`.

### Interpretation and Limitations
- ARIMA won **validation** on all three horizons, but on the **independent test** split the simpler `three_month_moving_average` achieved lower MAE across all three horizons (while ARIMA had slightly lower RMSE across all three).
- This validation/test reversal is reported faithfully without retuning and reinforces why simple baselines remain competitive for short or shifting spending series.
- Series are complete, regular, and synthetic (zero missing months, no statement gaps, no refunds, no inflation, no real user behavior drift). These results do **not** estimate real-user forecasting accuracy.

---

## Review of `Expense_Tracker-ux/analytics.py` vs. Canonical DEV `analytics.py`

**Decision: Do not overwrite or modify canonical DEV `analytics.py`.**

| Capability | `Expense_Tracker-ux/analytics.py` | Canonical DEV `analytics.py` (Phase 7) | Assessment |
|---|---|---|---|
| Currency handling | Uses `currency_code` parameter | Uses persisted `users.account_currency` via API/DB | `ux` incompatible; rejected |
| Coverage safety | Assumes missing calendar months are zero | Explicit `coverage_intervals`; missing months stay unknown, never zero | DEV strictly safer |
| Chronological MAE/RMSE evaluation | `evaluate_monthly_forecast(..., minimum_periods=2)` | Same `evaluate_monthly_forecast(..., minimum_periods=2)` retained | Already present in DEV |
| Forecast withholding threshold | Withholds forecast until `evaluation.available` (`target_index in range(2, len(values))` with `minimum_periods=2` → requires **≥4** months) | Withholds forecast until **3** consecutive complete covered months (approved Phase 7 rule) | Switching would conflict with Phase 7 contract/UI |
| Anomaly category-history sufficiency | Reports `categories_with_insufficient_history` | Exposes `category_history_counts`, `assessed_categories`, `insufficient_history_categories`, `assessment_complete` | Already covered in DEV |

**Future option:** Once a user has ≥4 consecutive complete covered months, chronological MAE/RMSE-based selection between `three_month_moving_average` and `last_month_baseline` can be evaluated as a separate enhancement without weakening Phase 7 coverage gating.

---

## How to Reproduce (Independent `.venv-research` Environment)

Create a standalone Python 3.11 environment from the repository root (without touching the production runtime `requirements.txt` or connecting to PostgreSQL):

```powershell
# 1. Create and activate an independent Python 3.11 research environment
py -3.11 -m venv .venv-research
.\.venv-research\Scripts\Activate.ps1

# 2. Install application and development test dependencies
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt

# 3. Install optional academic research dependencies
python -m pip install -r requirements-research.txt

# 4. Run all research tests from the repository root
$env:JWT_SECRET_KEY = "local-research-test-only"
python -m pytest research/tests -q
```

To rerun both experiments directly from the repository root inside `.venv-research`:

```powershell
python -c "from research import categorization_research as c, forecasting_research as f; r=c.evaluate_categorization_models(); a=f.evaluate_synthetic_forecasting(); print('CAT_SELECTED', r['selected_model'], 'VAL', r['validation_metrics']); print('ARIMA_SEED', a['dataset_seed'], 'DIAG', a['fit_diagnostics'])"
```

When running the normal application development environment (`requirements-dev.txt` only, without `requirements-research.txt`), `research/tests/test_categorization_models.py` and the `statsmodels`-dependent test in `research/tests/test_forecasting_research.py` skip cleanly via `pytest.importorskip`. `research/tests/test_research_evaluation.py` runs using the application's development environment (it imports `main.categorize` and `analytics.detect_unusual_spending`) without depending on optional ML packages (`scikit-learn`, `lime`, `statsmodels`, `scipy`) from another worktree.

## Remaining Research Gaps
- No real-user, independently human-labeled, privacy-reviewed bank narration dataset exists yet for evaluating ML categorization or confidence-based review cutoffs.
- No multi-year real-user dataset with confirmed complete statement coverage exists yet for evaluating real-world ARIMA vs. simple baselines.
- Optional future work: evaluate ≥4-month coverage-gated baseline selection using `evaluate_monthly_forecast()`.
