from difflib import SequenceMatcher
from pathlib import Path
import sys

import numpy as np
import pytest

_RESEARCH_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _RESEARCH_DIR.parent
for _path in (str(_REPO_ROOT), str(_RESEARCH_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

pytest.importorskip("sklearn")
LimeTextExplainer = pytest.importorskip("lime.lime_text").LimeTextExplainer

import main
from transaction_explanations import (
    build_transaction_categorization_explanation,
    format_categorization_explanation,
)
from categorization_research import (
    CATEGORIES,
    DATASET_SEED,
    EXPLANATION_TEXT,
    MERCHANTS,
    TEMPLATES,
    _fit_research_models,
    _metrics,
    _pairwise_signed_jaccard,
    _select_features_including_cutoff_ties,
    _signed_top_feature_set,
    _split_perturbation_masks,
    _weighted_holdout_r2,
    _locality_weighted_holdout_r2,
    evaluate_categorization_models,
    explain_logistic_regression_example,
    explain_nb_example,
    evaluate_lime_explanations,
    generate_categorization_dataset,
    _select_lime_evaluation_examples,
    select_model,
)


@pytest.fixture(scope="module")
def study():
    return evaluate_categorization_models(main.categorize)


def test_synthetic_dataset_is_fixed_size_balanced_and_reproducible():
    first = generate_categorization_dataset(DATASET_SEED)
    second = generate_categorization_dataset(DATASET_SEED)

    assert first == second
    assert len(first) == 912
    assert len({row["description"] for row in first}) == 912
    counts = {category: sum(row["label"] == category for row in first) for category in CATEGORIES}
    assert set(counts.values()) == {48}
    assert all(row["label"] in CATEGORIES for row in first)
    assert sum(row["manual_review_expected"] for row in first) == 152
    assert len({row["merchant_display"] for row in first if row["merchant_display"]}) > 700
    assert all("@" not in row["description"] for row in first)


def test_merchant_groups_templates_and_descriptions_do_not_leak_across_splits():
    rows = generate_categorization_dataset()
    splits = {name: [row for row in rows if row["split"] == name] for name in TEMPLATES}
    assert {name: len(values) for name, values in splits.items()} == {
        "train": 456, "validation": 228, "challenge": 228,
    }
    merchant_groups = {name: {row["merchant_group"] for row in values} for name, values in splits.items()}
    template_families = {name: {row["template_family"] for row in values} for name, values in splits.items()}
    descriptions = {name: {row["description"] for row in values} for name, values in splits.items()}
    for left, right in (("train", "validation"), ("train", "challenge"), ("validation", "challenge")):
        assert merchant_groups[left].isdisjoint(merchant_groups[right])
        assert template_families[left].isdisjoint(template_families[right])
        assert descriptions[left].isdisjoint(descriptions[right])
        assert all(
            SequenceMatcher(None, a.casefold(), b.casefold(), autojunk=False).ratio() < 0.9
            for a in TEMPLATES[left]
            for b in TEMPLATES[right]
        )
    for category in CATEGORIES:
        assert set(MERCHANTS[category][:4]).isdisjoint(MERCHANTS[category][4:])


def test_vectorizer_and_models_are_fitted_on_training_descriptions_only():
    rows, splits, models = _fit_research_models()
    training_texts = {row["description"] for row in splits["train"]}
    validation_texts = {row["description"] for row in splits["validation"]}
    challenge_texts = {row["description"] for row in splits["challenge"]}
    assert training_texts.isdisjoint(validation_texts | challenge_texts)
    challenge_merchant = next(row["merchant_name"] for row in splits["challenge"] if row["merchant_name"] == "Willow Residential")
    challenge_only_token = challenge_merchant.split()[0].casefold()
    for model in models.values():
        vocabulary = model.named_steps["vectorizer"].vocabulary_
        assert challenge_only_token not in vocabulary
        assert set(model.named_steps["classifier"].classes_) == set(CATEGORIES)
        probabilities = model.predict_proba(["synthetic unknown merchant entry"])
        assert probabilities.shape == (1, len(CATEGORIES))
        assert np.isclose(probabilities.sum(), 1.0)
    assert len(rows) == 912


def test_metrics_and_validation_only_selection_are_correct(study):
    known = _metrics(["Food", "Food", "Fuel", "Fuel"], ["Food", "Fuel", "Fuel", "Food"])
    assert known["accuracy"] == 0.5
    assert known["per_category"]["Food"]["precision"] == 0.5
    assert known["per_category"]["Food"]["recall"] == 0.5
    assert known["confusion_matrix"]["Food"]["Fuel"] == 1
    assert study["dataset_size"] == 912
    assert study["split_sizes"] == {"train": 456, "validation": 228, "challenge": 228}
    assert set(study["validation_metrics"]) == {
        "keyword_rules_baseline", "multinomial_naive_bayes", "logistic_regression",
    }
    assert set(study["challenge_metrics"]) == set(study["validation_metrics"])
    assert study["selected_model"] == select_model(study["validation_metrics"])
    assert study["selection_basis"].startswith("Validation macro F1")
    assert study["challenge_incorrect_count"] > 0
    assert len(study["challenge_incorrect_predictions"]) == min(study["challenge_incorrect_count"], 30)
    assert study["challenge_incorrect_count"] > 0
    assert study["manual_review_expected_by_split"] == {"train": 76, "validation": 38, "challenge": 38}


def test_lime_uses_the_trained_naive_bayes_probability_function(monkeypatch):
    _rows, _splits, models = _fit_research_models()
    model = models["multinomial_naive_bayes"]
    original = LimeTextExplainer.explain_instance
    observed = {}

    def capture(self, text, classifier_fn, **kwargs):
        observed["text"] = text
        observed["probabilities"] = classifier_fn([text])[0]
        observed["labels"] = kwargs.get("labels")
        observed["num_samples"] = kwargs.get("num_samples")
        return original(self, text, classifier_fn, **kwargs)

    monkeypatch.setattr(LimeTextExplainer, "explain_instance", capture)
    explanation = explain_nb_example(model)
    expected = model.predict_proba([EXPLANATION_TEXT])[0]
    names = [str(label) for label in model.named_steps["classifier"].classes_]

    assert observed["text"] == EXPLANATION_TEXT
    assert np.allclose(observed["probabilities"], expected)
    assert observed["labels"] == (explanation["predicted_class_index"],)
    assert observed["num_samples"] == 1200
    assert explanation["model"] == "Multinomial Naive Bayes"
    assert explanation["class_names"] == names
    assert len(explanation["model_scores"]) == len(CATEGORIES)
    assert sum(score["score"] for score in explanation["model_scores"]) == pytest.approx(1.0, abs=1e-5)
    assert explanation["word_contributions"]
    assert explanation["predicted_category"] == "Fuel"
    assert all(isinstance(item["weight"], float) for item in explanation["word_contributions"])
    assert "not calibrated confidence" in explanation["score_label"]
    assert "real" not in explanation["text"].lower()


def test_selected_logistic_lime_uses_its_probability_function_and_is_reproducible(monkeypatch):
    _rows, _splits, models = _fit_research_models()
    model = models["logistic_regression"]
    original = LimeTextExplainer.explain_instance
    observed = []

    def capture(self, text, classifier_fn, **kwargs):
        observed.append({
            "text": text,
            "probabilities": classifier_fn([text])[0],
            "labels": kwargs.get("labels"),
            "num_samples": kwargs.get("num_samples"),
        })
        return original(self, text, classifier_fn, **kwargs)

    monkeypatch.setattr(LimeTextExplainer, "explain_instance", capture)
    first = explain_logistic_regression_example(model)
    second = explain_logistic_regression_example(model)
    expected = model.predict_proba([EXPLANATION_TEXT])[0]
    class_names = [str(label) for label in model.named_steps["classifier"].classes_]

    assert first == second
    assert observed[0]["text"] == EXPLANATION_TEXT
    assert np.allclose(observed[0]["probabilities"], expected)
    assert observed[0]["labels"] == (first["predicted_class_index"],)
    assert observed[0]["num_samples"] == 1200
    assert first["model"] == "Logistic Regression"
    assert first["class_names"] == class_names
    assert first["predicted_category"] == class_names[first["predicted_class_index"]]
    assert first["word_contributions"]
    assert "not calibrated confidence" in first["score_label"]


def test_lime_evaluation_uses_fixed_heldout_category_balanced_examples():
    _rows, splits, _models = _fit_research_models()
    selected = _select_lime_evaluation_examples(splits["challenge"])

    assert len(selected) == len(CATEGORIES) * 2
    assert [row["source_category"] for row in selected] == [category for category in CATEGORIES for _ in (0, 1)]
    assert {row["evaluation_group"] for row in selected} == {"contextual", "ambiguous"}
    assert all(sum(row["source_category"] == category and row["evaluation_group"] == group for row in selected) == 1 for category in CATEGORIES for group in ("contextual", "ambiguous"))
    challenge_descriptions = {row["description"] for row in splits["challenge"]}
    assert all(row["description"] in challenge_descriptions for row in selected)
    assert not any(row["description"] in {r["description"] for r in splits["train"] + splits["validation"]} for row in selected)
    assert _select_lime_evaluation_examples(splits["challenge"]) == selected


def test_lime_evaluation_is_reproducible_for_both_models_and_does_not_mutate_them():
    _rows, _splits, models = _fit_research_models()
    example = [{"description": "synthetic commuter journey charge", "source_category": "Transport"}]
    texts = [example[0]["description"]]

    def fitted_weights(model):
        classifier = model.named_steps["classifier"]
        return (classifier.coef_ if hasattr(classifier, "coef_") else classifier.feature_log_prob_).copy()

    before = {
        name: (
            model.predict(texts).copy(),
            model.predict_proba(texts).copy(),
            fitted_weights(model),
        )
        for name, model in models.items()
    }

    first = evaluate_lime_explanations(models, example, seeds=(23, 41), num_samples=80)
    second = evaluate_lime_explanations(models, example, seeds=(23, 41), num_samples=80)

    assert first == second
    assert set(first["models"]) == {"multinomial_naive_bayes", "logistic_regression"}
    assert all(result["evaluated_examples"] == 1 for result in first["models"].values())
    assert all(result["examples"][0]["mean_holdout_weighted_r2"] is not None for result in first["models"].values())
    assert all(result["examples"][0]["signed_top_feature_jaccard"] is not None for result in first["models"].values())
    for name, model in models.items():
        assert np.array_equal(model.predict(texts), before[name][0])
        assert np.allclose(model.predict_proba(texts), before[name][1])
        assert np.array_equal(fitted_weights(model), before[name][2])


def test_lime_evaluation_handles_empty_and_invalid_examples_and_configuration():
    _rows, _splits, models = _fit_research_models()
    empty = evaluate_lime_explanations(models, [])
    invalid = evaluate_lime_explanations(models, [{"description": " "}, None, {"text": "missing description"}])

    assert empty["status"] == "unavailable"
    assert empty["evaluated_examples"] == 0
    assert invalid["status"] == "unavailable"
    assert invalid["excluded_invalid_examples"] == 3
    with pytest.raises(ValueError, match="unique integers"):
        evaluate_lime_explanations(models, [{"description": "valid synthetic description"}], seeds=(1, 1))
    with pytest.raises(ValueError, match="at least 20"):
        evaluate_lime_explanations(models, [{"description": "valid synthetic description"}], num_samples=10)


def test_lime_metric_aggregation_is_macro_by_description_and_backward_compatible(study):
    evaluation = study["lime_explanation_evaluation"]
    assert evaluation["status"] == "complete"
    assert evaluation["dataset_seed"] == DATASET_SEED
    assert evaluation["random_seeds"] == [41032, 41033, 41034]
    assert evaluation["evaluated_examples"] == len(CATEGORIES) * 2
    assert evaluation["validation_selected_model"] == study["selected_model"]
    assert set(evaluation["models"]) == {"multinomial_naive_bayes", "logistic_regression"}
    split_summary = evaluation["mask_split_summary"]
    assert split_summary["neighborhood_count"] == 38 * 3
    assert split_summary["complete_neighborhood_count"] == 38 * 3
    assert split_summary["cross_split_mask_count"] == 0
    assert split_summary["original_mask_in_fitting_for_all_complete_neighborhoods"] is True
    assert len(split_summary["diagnostics_by_description_and_seed"]) == 38
    for result in evaluation["models"].values():
        fidelity = [row["mean_holdout_weighted_r2"] for row in result["examples"]]
        stability = [row["signed_top_feature_jaccard"] for row in result["examples"]]
        assert result["macro_mean_holdout_weighted_r2"] == pytest.approx(np.mean(fidelity))
        assert result["macro_signed_top_feature_jaccard"] == pytest.approx(np.mean(stability))
        assert result["evaluated_examples"] == len(CATEGORIES) * 2
        assert result["evaluation_group_counts"] == {"contextual": len(CATEGORIES), "ambiguous": len(CATEGORIES)}
        assert result["negative_r2_seed_count"] == sum(
            score is not None and score < 0 for row in result["examples"] for score in row["fidelity_by_seed"]
        )
        assert result["undefined_r2_seed_count"] == sum(
            score is None for row in result["examples"] for score in row["fidelity_by_seed"]
        )
        for row in result["examples"]:
            for split in row["mask_split_by_seed"]:
                assert split["status"] == "complete"
                assert split["cross_split_mask_count"] == 0
                assert split["unique_mask_count"] == split["fitting_unique_mask_count"] + split["holdout_unique_mask_count"]
                assert split["original_mask_in_fitting"] is True
        for group, group_metrics in result["evaluation_group_metrics"].items():
            group_examples = [row for row in result["examples"] if row["evaluation_group"] == group]
            assert group_metrics["evaluated_examples"] == len(group_examples)
            assert group_metrics["macro_mean_holdout_weighted_r2"] == pytest.approx(
                np.mean([row["mean_holdout_weighted_r2"] for row in group_examples])
            )
            assert group_metrics["macro_signed_top_feature_jaccard"] == pytest.approx(
                np.mean([row["signed_top_feature_jaccard"] for row in group_examples])
            )
        assert len(result["predicted_category_counts"]) > 1
    nb_rows = evaluation["models"]["multinomial_naive_bayes"]["examples"]
    lr_rows = evaluation["models"]["logistic_regression"]["examples"]
    assert [row["mask_split_by_seed"] for row in nb_rows] == [row["mask_split_by_seed"] for row in lr_rows]

    # Existing research contract fields remain available alongside the new, additive evaluation.
    assert {"validation_metrics", "challenge_metrics", "selected_model", "nb_lime_example", "selected_model_lime_example"} <= set(study)


def test_mask_split_is_disjoint_keeps_duplicates_together_and_is_reproducible():
    masks = np.array(
        [[1, 1, 1]]
        + [[1, 0, 1]] * 5
        + [[0, 1, 1]] * 4
        + [[0, 0, 1]] * 3
        + [[1, 1, 0]] * 2
        + [[0, 1, 0]] * 2,
        dtype=np.uint8,
    )
    first = _split_perturbation_masks(masks, 0.2, 41032)
    repeated = _split_perturbation_masks(masks, 0.2, 41032)

    assert first["status"] == "complete"
    assert np.array_equal(first["fitting_indices"], repeated["fitting_indices"])
    assert np.array_equal(first["holdout_indices"], repeated["holdout_indices"])
    assert first["original_mask_in_fitting"] is True
    assert first["cross_split_mask_count"] == 0
    fitting_masks = {tuple(row) for row in masks[first["fitting_indices"]]}
    holdout_masks = {tuple(row) for row in masks[first["holdout_indices"]]}
    assert fitting_masks.isdisjoint(holdout_masks)
    for mask in {tuple(row) for row in masks}:
        membership = [tuple(row) == mask for row in masks]
        assigned_folds = {
            "fit" if index in set(first["fitting_indices"]) else "holdout"
            for index, present in enumerate(membership) if present
        }
        assert len(assigned_folds) == 1
    assert first["fitting_row_count"] + first["holdout_row_count"] == len(masks)
    assert first["duplicate_row_count"] == len(masks) - first["unique_mask_count"]


def test_mask_split_reports_insufficient_unique_masks():
    masks = np.array([[1, 1], [0, 1], [1, 0]], dtype=np.uint8)
    result = _split_perturbation_masks(masks, 0.2, 123)
    assert result["status"] == "insufficient_unique_masks"
    assert result["unique_mask_count"] == 3


def test_holdout_r2_uses_locality_weights_and_preserves_negative_near_zero_and_undefined():
    actual = np.array([0.0, 1.0, 1.0])
    predicted = np.array([0.2, 0.7, 0.9])
    distances = np.array([0.0, 1.0, 2.0])
    observed_weights = {}

    def kernel(values):
        observed_weights["values"] = values.copy()
        return np.array([1.0, 0.5, 0.25])

    weighted = _locality_weighted_holdout_r2(actual, predicted, distances, kernel)
    assert np.array_equal(observed_weights["values"], distances)
    assert weighted == pytest.approx(_weighted_holdout_r2(actual, predicted, [1.0, 0.5, 0.25]))
    assert weighted != pytest.approx(_weighted_holdout_r2(actual, predicted, [1.0, 1.0, 1.0]))

    negative = _weighted_holdout_r2([0, 1], [0.5, 0.499999], [1, 1])
    near_zero_positive = _weighted_holdout_r2([0, 1], [0.5, 0.500001], [1, 1])
    assert negative < 0
    assert negative == pytest.approx(-2e-6, abs=1e-10)
    assert near_zero_positive > 0
    assert near_zero_positive == pytest.approx(2e-6, abs=1e-10)
    assert _weighted_holdout_r2([0.5, 0.5], [0.5, 0.7], [1, 1]) is None


def test_signed_top_word_overlap_has_deterministic_ties_and_explicit_empty_handling():
    selected = _select_features_including_cutoff_ties([0.9, 0.8, -0.8, 0.3], 2)
    assert selected.tolist() == [0, 1, 2]

    class ExplanationStub:
        def as_list(self, label):
            return [
                ("a", 0.9), ("b", 0.8), ("c", 0.7), ("d", 0.6),
                ("e", 0.5), ("f", 0.4), ("g", 0.3), ("h", 0.2),
                ("i", -0.2), ("j", 0.1),
            ]

    features = _signed_top_feature_set(ExplanationStub(), 0)
    assert len(features) == 9  # both words tied at the eighth-feature boundary
    assert ("h", 1) in features and ("i", -1) in features
    assert _pairwise_signed_jaccard([set(), set()]) is None
    assert _pairwise_signed_jaccard([{("word", 1)}, {("word", 1), ("other", 1)}]) == pytest.approx(0.5)
    assert _pairwise_signed_jaccard([{("word", 1)}, {("word", -1)}]) == 0.0


def test_split_diagnostics_report_ambiguity_leakage_and_preserved_scores(study):
    assert study["split_category_distribution"]["train"] == {category: 24 for category in CATEGORIES}
    assert study["split_category_distribution"]["validation"] == {category: 12 for category in CATEGORIES}
    assert study["split_category_distribution"]["challenge"] == {category: 12 for category in CATEGORIES}
    assert study["manual_review_expected_by_split"] == {"train": 76, "validation": 38, "challenge": 38}
    assert study["challenge_metrics_by_ambiguity"]["ambiguous"]["sample_count"] == 38
    assert study["challenge_metrics_by_ambiguity"]["ambiguous"]["accuracy"] == 0.0526
    assert study["challenge_metrics_by_ambiguity"]["non_ambiguous"]["sample_count"] == 190
    assert study["challenge_metrics_by_ambiguity"]["non_ambiguous"]["accuracy"] == 0.8211
    assert study["validation_metrics"]["logistic_regression"]["f1_macro"] == 0.4856
    assert study["challenge_metrics"]["logistic_regression"]["f1_macro"] == 0.7241
    audit = study["data_leakage_audit"]
    assert set(audit["merchant_group_overlap_counts"].values()) == {0}
    assert set(audit["exact_merchant_name_overlap_counts"].values()) == {0}
    assert set(audit["template_family_overlap_counts"].values()) == {0}
    assert set(audit["exact_description_overlap_counts"].values()) == {0}
    assert set(audit["near_duplicate_description_pairs_at_or_above_0_90_char_trigram_jaccard"].values()) == {0}
    assert audit["near_duplicate_template_pairs_at_or_above_0_90"] == 0
    assert sum(audit["target_category_name_matches_by_split"]["train"].values()) == 12
    assert sum(audit["target_category_name_matches_by_split"]["validation"].values()) == 5
    assert sum(audit["target_category_name_matches_by_split"]["challenge"].values()) == 9
    review = study["validation_manual_review_analysis"]
    assert review["evaluated_split"] == "validation"
    assert review["displayed_operating_point"]["score_cutoff"] in {
        point["score_cutoff"] for point in review["curve"]
    }
    assert "not a production threshold" in review["limitations"]
    assert review["validation_manual_review_counts"] == {
        "ambiguous_total": 38,
        "ambiguous_accepted_by_score_cutoff": 38,
        "ambiguous_referred_by_score_cutoff": 0,
        "non_ambiguous_referred_by_score_cutoff": 22,
    }

# Production keyword, merchant-rule, manual, fallback, and historical-provenance
# explanation behavior is verified in test/test_transaction_explanations.py.
# This research test module focuses strictly on the isolated ML/LIME studies.


def test_transaction_explanation_presentation_helper_returns_compact_plain_text():
    presentation = format_categorization_explanation({
        "explanation_method": "keyword_rule",
        "explanation": "Assigned Fuel using the Fuel category rule; matched PETROL.",
    })
    assert presentation == {
        "method_label": "Keyword rule",
        "message": "Assigned Fuel using the Fuel category rule; matched PETROL.",
    }


def test_challenge_is_independent_of_rule_vocabulary_for_existing_coverage_check():
    from research.research_evaluation import CATEGORIZATION_INDEPENDENT_DATA

    assert all(main.categorize(text) == "Others" for text, _label in CATEGORIZATION_INDEPENDENT_DATA)
