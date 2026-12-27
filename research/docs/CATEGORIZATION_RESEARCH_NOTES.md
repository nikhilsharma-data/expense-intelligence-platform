# Categorization Research Notes

## Scope and production boundary

The existing keyword rules remain the production transaction categorizer. Multinomial Naive Bayes and Logistic Regression are research candidates only. The fixed synthetic experiment is returned by the administrator-only research endpoint; its examples and metrics are not customer transaction data and do not establish real-world performance.

## Dataset and split design

The deterministic dataset uses seed `41032`, 912 generated descriptions, and 19 supported labels with 48 examples per label. Each category has 24 training examples, 12 validation examples, and 12 held-out challenge examples. Four of eight synthetic merchant groups per category are assigned to training, two to validation, and two to challenge. There are 76, 38, and 38 merchant groups in those splits. `CountVectorizer` word unigrams and bigrams and both ML estimators are fit on training descriptions only. Validation macro-F1, then accuracy, selects the ML candidate. Challenge labels are not used for fitting or selection.

Each split has distinct template families and the generated descriptions have no exact cross-split duplicates. The audit found zero cross-split exact merchant-name, merchant-group, template-family, and exact-description overlaps; it found zero cross-split template-signature pairs at or above 0.90 character similarity and zero near-duplicate description pairs at or above 0.90 character-trigram Jaccard after normalizing the random reference.

## Results from the fixed-seed run

| Method | Validation accuracy | Validation macro-F1 | Challenge accuracy | Challenge macro-F1 |
|---|---:|---:|---:|---:|
| Keyword rules | 0.1535 | 0.1452 | 0.1623 | 0.1528 |
| Multinomial Naive Bayes | 0.3947 | 0.4229 | 0.6272 | 0.6691 |
| Logistic Regression | 0.4605 | 0.4856 | 0.6930 | 0.7241 |

Logistic Regression is the selected research candidate by validation macro-F1. The original overall challenge result (macro-F1 0.7241) is retained. Per-category precision, recall, F1, support, and confusion matrices are available in the evaluation payload.

## Ambiguity and split-difficulty review

An example is marked ambiguous when it consists only of the split's generic statement/reference narration and has no merchant or category context. The evaluation knows the synthetic source label, but a reader cannot reasonably infer it from the description. These examples should be reviewed manually rather than automatically assigned a category. Counts are 76 train, 38 validation, and 38 challenge; each set has two such examples per category in validation/challenge and four per category in training.

On the challenge split, Logistic Regression scored 0.0526 accuracy and 0.0053 macro-F1 on 38 ambiguous examples, and 0.8211 accuracy and 0.8185 macro-F1 on 190 non-ambiguous examples. The non-ambiguous validation macro-F1 was 0.5458, compared with 0.8185 on challenge. Category counts are balanced identically across validation/challenge, so class distribution does not explain this difference. The generated challenge contexts are easier to interpret, and exact target-category words occur in some inputs. A single synthetic run cannot establish the relative causal contribution of these effects.

The audit found exact target-category wording in 12 training, 5 validation, and 9 challenge descriptions. Training matches are 4 Fuel and 8 Vehicle; validation matches are 5 Fuel; challenge matches are 2 Food, 2 Fuel, and 5 Vehicle. These are authored semantic cues, not copied records or a label column, but exact label words in model inputs are target-word leakage and may inflate challenge results. The challenge score must therefore be reported with this limitation.

## Validation-only manual-review analysis

A score-review curve enumerates distinct maximum `predict_proba` scores observed in validation (plus zero). Its displayed point maximizes retained validation macro-F1, breaking ties by coverage: score cutoff 0.077262, 206/228 accepted (90.35% coverage), retained accuracy 0.5049, retained macro-F1 0.5297. At that point it referred 0 of 38 known ambiguous validation rows and also referred 22 non-ambiguous rows. This analysis is selected and measured on the same small validation split, is optimistic, and does not support a useful manual-review rule. The scores are not calibrated confidence. No operational cutoff is recommended; the selected policy should be manual review for generic/insufficient descriptions until evaluated on a separate, independently labeled dataset.

## LIME

LIME uses the fitted model's own `predict_proba`, class ordering, and fixed random seed. For “INDIAN OIL PETROL PUMP,” both models predict Fuel. Logistic Regression gives a Fuel model score of 0.149425; `PETROL` is its strongest positive local contribution (+0.090073), while `OIL` (-0.000280), `INDIAN` (-0.000277), and `PUMP` (-0.000268) are small opposing contributions. The retained Naive Bayes explanation has Fuel score 0.490104 and `PETROL` contribution +0.432873. These are model scores and local surrogate weights, not calibrated confidence or correctness guarantees. LIME explains these fitted candidates, not the production keyword rules.

### Held-out explanation fidelity and stability

A separate fixed-seed explanation evaluation uses 38 descriptions from the held-out challenge split: the first generated contextual description and the first manually marked ambiguous description for each of the 19 source categories. Selection depends on the deterministic challenge-row order and the source category/ambiguity stratum, not on model predictions or measured explanation results. Both fitted classifiers are evaluated on the same descriptions; Logistic Regression remains selected by validation macro-F1. The classifier training, validation/test predictions, and validation-based model selection are unchanged.

Each model/example/seed has 400 LIME perturbation rows. The rows are grouped by their exact binary word-mask vector before splitting, so **all occurrences of a mask stay in one fold**. The original all-words row is always in fitting. For other mask groups, a deterministic shuffle seeded from the LIME seed plus offset `7919` chooses a prefix whose total row multiplicity is nearest a 20% holdout target, while keeping at least two distinct masks in each fold. If that cannot be done, fidelity is marked unavailable for that seed; the explanation can still be returned. No classifier output or source label participates in fold assignment.

Duplicate rows are retained in their assigned fold. This preserves the generated row frequency and each row's LIME kernel weight; the split is by mask group, not by deduplicating observations. LIME's `LimeBase` applies its original kernel weights to the fitting rows. The same kernel function is applied to holdout distances. Fidelity is weighted R² for the original model's predicted-class probability: the baseline is the holdout weighted mean `sum(w*y)/sum(w)`, the denominator is `sum(w*(y-weighted_mean)^2)`, and the numerator is `sum(w*(y-surrogate)^2)`. The score is `1 - numerator/denominator`; negative values are retained. If weighted target variance is at most `1e-12`, the score is undefined and reported as unavailable. Per-description scores are averaged across valid seeds, then macro-averaged across the 38 descriptions without rounding intermediate R² values.

Stability is reported as **signed top-word set overlap (Jaccard)**: for each seed, take the top eight nonzero word contributions by absolute weight, include all features tied at the eighth-feature cutoff (within `1e-12`), then compare the signed word sets pairwise across the three seeds. A feature missing from one set lowers overlap; a sign change does not match. An empty/empty pair is undefined and omitted rather than counted as perfect agreement. This set metric does not measure rank or contribution-magnitude stability.

| Model | Descriptions | Mask-disjoint holdout weighted R² | Signed top-word set overlap (Jaccard) | Contextual R² / overlap (n=19) | Ambiguous R² / overlap (n=19) | Negative / undefined R² seeds |
|---|---:|---:|---:|---:|---:|---:|
| Multinomial Naive Bayes | 38 | 0.947886 | 0.588162 | 0.904247 / 0.589022 | 0.991525 / 0.587302 | 0 / 0 |
| Logistic Regression | 38 | 0.977222 | 0.602581 | 0.962918 / 0.617859 | 0.991525 / 0.587302 | 0 / 0 |

Across the 114 description/seed neighborhoods (38 × 3; same splits for both classifiers), all 114 formed mask-disjoint folds, all original masks were fitted, and cross-fold duplicate-mask count was zero. Unique masks ranged from 32 to 285 per neighborhood (mean 124.246); fitting folds had 25–226 unique masks and 315–335 rows, while holdouts had 6–62 unique masks and 65–85 rows. No neighborhood had insufficient masks; neither model had a negative or undefined R² seed. The API and admin page include exact per-description/per-seed unique, fitting, holdout, row and overlap counts.

The table lists exact unique-mask counts by source category and description group for each seed. Each cell shows `total unique (fitting/holdout unique)`; the source category/group identifies the deterministic selected description.

| Source category | Group | Seed 41032 | Seed 41033 | Seed 41034 |
|---|---|---:|---:|---:|
| Income | Contextual | 254 (196/58) | 258 (196/62) | 250 (192/58) |
| Income | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Rent | Contextual | 254 (196/58) | 258 (196/62) | 250 (192/58) |
| Rent | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Food | Contextual | 277 (226/51) | 285 (224/61) | 274 (222/52) |
| Food | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Groceries | Contextual | 208 (182/26) | 218 (170/48) | 198 (157/41) |
| Groceries | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Transport | Contextual | 159 (147/12) | 176 (128/48) | 163 (129/34) |
| Transport | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Fuel | Contextual | 208 (182/26) | 218 (170/48) | 198 (157/41) |
| Fuel | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Utilities | Contextual | 208 (182/26) | 218 (170/48) | 198 (157/41) |
| Utilities | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Healthcare | Contextual | 159 (147/12) | 176 (128/48) | 163 (129/34) |
| Healthcare | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Insurance | Contextual | 208 (182/26) | 218 (170/48) | 198 (157/41) |
| Insurance | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Investments | Contextual | 159 (147/12) | 176 (128/48) | 163 (129/34) |
| Investments | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Subscriptions | Contextual | 254 (196/58) | 258 (196/62) | 250 (192/58) |
| Subscriptions | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Shopping | Contextual | 208 (182/26) | 218 (170/48) | 198 (157/41) |
| Shopping | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| EMI & Loans | Contextual | 159 (147/12) | 176 (128/48) | 163 (129/34) |
| EMI & Loans | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Credit Card Payment | Contextual | 277 (226/51) | 285 (224/61) | 274 (222/52) |
| Credit Card Payment | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Cash Withdrawal | Contextual | 208 (182/26) | 218 (170/48) | 198 (157/41) |
| Cash Withdrawal | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Vehicle | Contextual | 254 (196/58) | 258 (196/62) | 250 (192/58) |
| Vehicle | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Transfers | Contextual | 208 (182/26) | 218 (170/48) | 198 (157/41) |
| Transfers | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Bank Charges | Contextual | 159 (147/12) | 176 (128/48) | 163 (129/34) |
| Bank Charges | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |
| Others | Contextual | 254 (196/58) | 258 (196/62) | 250 (192/58) |
| Others | Ambiguous | 32 (25/7) | 32 (26/6) | 32 (26/6) |

These figures measure agreement between a local surrogate and the classifier on perturbed inputs, plus seed-to-seed signed word-set overlap. They do **not** measure classifier prediction accuracy, whether an explanation is correct, or semantic usefulness to a person. The ambiguous group remains particularly limited: its latent source category is not inferable from generic narration, even when the surrogate closely matches the classifier. The evaluation is synthetic, uses only three seeds and one description per category per group, and LIME's independent word masking can create implausible text. The classifier's unigram/bigram features are correlated while the explainer masks tokens, so attribution remains representation-dependent. The reported validation/challenge accuracy and Macro-F1 tables remain separate and unchanged.

**Withdrawn prior explanation metrics:** the earlier row-index split results (Naive Bayes R² 0.960940 / overlap 0.772971; Logistic Regression R² 0.984789 / overlap 0.777702, with the associated group scores) must not be cited. Identical masks crossed that old fit/holdout boundary, making those R² values optimistically contaminated. The stability figures are also superseded by explicit tie-inclusive top-word selection and undefined empty-set handling. The corrected results above use a different mask-level protocol and are not directly comparable to those earlier values.

The evaluation is separate from classifier accuracy. It uses synthetic challenge descriptions only and does not alter either classifier. LIME's text masking treats words as independently removable and can generate implausible descriptions. The classifier uses correlated unigram and bigram counts, while the explainer masks text tokens, so attribution depends on this representation mismatch. The 38 examples are a small, hand-authored synthetic subset; scores should not be generalized to real transaction descriptions or interpreted as explanation correctness.

## Limitations and next research steps

The templates and category contexts are hand-authored, the challenge set remains synthetic and small, some exact category words occur in inputs, and ambiguous labels are latent source labels. Results are preliminary synthetic-data results. Do not deploy either ML model based on these scores. A future study should use independently human-labeled, privacy-reviewed descriptions from varied sources, keep merchant entities and source templates separated, remove direct category-name cues, report per-category support and errors, and evaluate any review policy on a holdout that was not used to choose its cutoff. A future forecasting evaluation still requires a representative time-indexed dataset with enough history per user/category, strictly chronological rolling-origin splits, explicit missing-period treatment, and comparison to simple baselines without future-data leakage.

## Phase 3 forecasting research boundary

The separate ARIMA research module evaluates synthetic monthly expense profiles only. It compares ARIMA with last-month and three-month-average baselines on shared rolling origins; it does not alter the user-facing production forecast. The fixed synthetic study uses 20 profiles of 60 complete months, with 36 initial training months followed by 12 validation and 12 final test months. Model order selection and the overall method selection use only the history at each origin and validation results respectively. The final test period remains for reporting. Three-month totals are evaluated on both overlapping and non-overlapping windows, with the individual monthly steps also reported. ARIMA scores are reported only when the same valid windows are available for all three methods. No real-user accuracy claim follows from this synthetic design.

The current production aggregation treats a calendar month without recorded expenses as a zero total. The synthetic series deliberately have no missing months, so this experiment cannot validate that production assumption or infer statement coverage. A future deployment of a more complex forecasting method requires representative, time-indexed data with independently confirmed month coverage and a separate approval; the research implementation is not a production model selector.
