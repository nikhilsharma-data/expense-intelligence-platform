"""Leakage-controlled synthetic text classification study; never used in production."""
from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import combinations
import math
import random
import re

from lime.lime_text import LimeTextExplainer
import numpy as np
from sklearn.feature_extraction.text import CountVectorizer
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import confusion_matrix, precision_recall_fscore_support, accuracy_score
from sklearn.naive_bayes import MultinomialNB
from sklearn.pipeline import Pipeline

from research.research_evaluation import CATEGORIES

DATASET_SEED = 41032
EXPLANATION_TEXT = "INDIAN OIL PETROL PUMP"
EXPLANATION_SAMPLES = 1200
LIME_EVALUATION_SEEDS = (41032, 41033, 41034)
LIME_EVALUATION_SAMPLES = 400
LIME_EVALUATION_TOP_K = 8
LIME_MASK_SPLIT_SEED_OFFSET = 7919
LIME_FEATURE_TIE_TOLERANCE = 1e-12
DATASET_VERSION = "synthetic-merchant-grouped-v1"

# Merchant groups are split by index within each category: 0-3 train, 4-5
# validation, and 6-7 independent challenge. Names are synthetic labels, not
# scraped records or customer transactions.
MERCHANTS = {
    "Income": ("Northstar Workforce", "Aster Compensation", "Bluehaven Payroll", "Meridian Staff Services", "Cedarline Wages", "Westbridge PeoplePay", "Silverfern Employer Services", "Brightpath Payroll"),
    "Rent": ("Maple Street Residences", "Harborview Leasing", "Cedar Court Homes", "Parklane Property Group", "Riverton Occupancy", "Northgate Estates", "Willow Residential", "Stonebridge Lettings"),
    "Food": ("Juniper Table", "Copper Spoon Kitchen", "Harbor Plate", "Saffron Yard", "Oak and Ember", "Cobalt Bistro", "Market Lane Canteen", "Riverbend Meals"),
    "Groceries": ("Freshfield Provisions", "Green Basket Market", "Daily Pantry Co", "Harvest Cart", "Cornerstone Staples", "Meadow Foods", "Orchard Basket", "Common Table Market"),
    "Transport": ("Metroline Mobility", "CityLoop Transit", "NorthRoute Travel", "UrbanWay Pass", "CommuterLink", "BlueLine Journeys", "Central Transit Co", "RapidRoute Mobility"),
    "Fuel": ("Indigo Forecourt", "Redwood Energy Stop", "Axis Fuel Point", "Summit Octane", "Cobalt Service Station", "Harbor Fuel Mart", "Eastern Pump House", "Northlane Refuel"),
    "Utilities": ("Clearwater Service", "BrightGrid Utility", "UrbanMeter Services", "BlueCurrent Energy", "NorthCounty Water", "Everline Connectivity", "Metro Utility Co", "Oakridge Services"),
    "Healthcare": ("WellSpring Care", "Aster Clinic Services", "Northstar Medical", "Cedar Health Network", "ClearPath Diagnostics", "Harborview Care", "Pinecrest Wellness", "Meridian Patient Services"),
    "Insurance": ("Granite Cover Co", "Pioneer Risk Services", "Cedar Shield Mutual", "Harbor Assurance", "BluePeak Cover", "Northfield Protection", "Westgate Underwriters", "Silverline Assurance"),
    "Investments": ("Summit Portfolio Services", "Cedar Capital Desk", "Northstar Securities", "Bluehaven Funds", "Meridian Wealth", "Pioneer Asset Desk", "Harbor Investment Co", "Silvercrest Portfolio"),
    "Subscriptions": ("StreamBox Digital", "CloudNote Services", "SoundLane Media", "BrightLearn Online", "CineHouse Plus", "DailyPress Access", "PhotoVault Cloud", "Playfield Digital"),
    "Shopping": ("Northgate Outfitters", "Elm Street Retail", "Aster Home Goods", "Cedar Market House", "Harborline Apparel", "Trailhead Supply", "Bluebird Department Store", "Westward Merchandise"),
    "EMI & Loans": ("Pioneer Finance", "Northstar Lending", "Harbor Credit Services", "Cedarline Finance", "Meridian Repayment Co", "BluePeak Credit", "Stonefield Lending", "Westbridge Finance"),
    "Credit Card Payment": ("Aster Card Services", "Cedar Card Account", "Northstar Issuer Desk", "Bluehaven Card Services", "Meridian Card Account", "Harbor Card Settlement", "Westgate Card Co", "Pioneer Issuer Services"),
    "Cash Withdrawal": ("Metro Cash Point", "Harbor Branch Services", "Northstar Cash Desk", "Cedar ATM Network", "BlueLine Teller", "Central Cash Services", "Westgate Branch", "Meridian Cash Access"),
    "Vehicle": ("Northstar Auto Works", "Cedar Garage", "Harbor Motoring", "Pioneer Service Bay", "BluePeak Auto Care", "Westbridge Repairs", "Aster Vehicle Shop", "Meridian Tyre Works"),
    "Transfers": ("Oakridge Beneficiary Services", "Northstar Remittance", "Harbor Pay Network", "Cedar Peer Ledger", "Bluehaven Transfer Desk", "Meridian Payments", "Westgate Beneficiary", "Pioneer Remit Services"),
    "Bank Charges": ("Aster Account Services", "Northstar Ledger Desk", "Cedar Financial Services", "Harbor Bank Operations", "BluePeak Account Admin", "Meridian Service Desk", "Westbridge Banking", "Pioneer Account Care"),
    "Others": ("City Arts Pavilion", "Greenway Community Trust", "Harbor Museum Society", "Northfield Civic Centre", "Cedar Learning House", "Riverside Ticketing", "Aster Local Giving", "Bluehaven Cultural Group"),
}

# Contexts were written per category and split. They describe the same intended
# transaction class in different language, so challenge evaluation tests both
# unfamiliar merchant groups and phrasing variation.
CONTEXTS = {
    "Income": (("workplace remuneration", "employee funds", "recurring compensation"), ("employer remittance", "staff earnings", "monthly disbursement"), ("workplace proceeds", "compensation advice", "employee allocation")),
    "Rent": (("residential occupancy", "dwelling agreement", "home lease amount"), ("apartment tenancy", "property use payment", "monthly dwelling cost"), ("residence allocation", "living space agreement", "housing occupancy")),
    "Food": (("prepared meal", "table service", "kitchen order"), ("cuisine purchase", "canteen bill", "catering service"), ("evening meal order", "bistro service", "prepared food counter")),
    "Groceries": (("household provisions", "pantry restock", "weekly staples"), ("kitchen supplies", "home food basket", "domestic provisions"), ("household essentials", "fresh pantry items", "weekly food supplies")),
    "Transport": (("commuter journey", "passenger fare", "city route charge"), ("transit trip", "travel passage", "commute service"), ("urban journey", "route access", "passenger movement")),
    "Fuel": (("motor refuelling", "petrol purchase", "octane supply"), ("diesel fill", "forecourt energy", "vehicle fuel"), ("engine energy purchase", "petrol station receipt", "motor fuel supply")),
    "Utilities": (("metered home service", "household connection", "monthly service usage"), ("residential account usage", "network connection cost", "home supply charge"), ("meter reading settlement", "domestic service access", "utility account usage")),
    "Healthcare": (("outpatient care", "prescription supply", "clinical appointment"), ("patient consultation", "medicine fulfillment", "diagnostic service"), ("care visit", "treatment supplies", "medical assessment")),
    "Insurance": (("risk cover premium", "policy protection", "coverage installment"), ("renewal protection plan", "insured asset cover", "risk agreement"), ("coverage continuation", "policy contribution", "protection renewal")),
    "Investments": (("portfolio contribution", "securities allocation", "retirement reserve"), ("capital allocation", "fund units", "long term asset purchase"), ("investment reserve", "equity allotment", "portfolio funding")),
    "Subscriptions": (("recurring digital access", "media plan", "member service renewal"), ("monthly content access", "online membership", "recurring platform plan"), ("digital service term", "media access period", "online plan renewal")),
    "Shopping": (("apparel order", "household merchandise", "retail goods purchase"), ("clothing selection", "home article order", "consumer merchandise"), ("personal goods order", "household item purchase", "retail product")),
    "EMI & Loans": (("scheduled finance installment", "loan repayment due", "credit agreement payment"), ("monthly borrowing obligation", "financing schedule", "repayment installment"), ("lending agreement due", "scheduled credit amount", "finance repayment")),
    "Credit Card Payment": (("issuer statement balance", "card account settlement", "revolving balance payment"), ("monthly card obligation", "issuer account amount", "statement liability"), ("card balance remittance", "issuer settlement amount", "account statement payment")),
    "Cash Withdrawal": (("cash dispenser payout", "branch counter cash", "cash access transaction"), ("teller cash issue", "cash machine payout", "counter currency release"), ("cash amount dispensed", "branch currency issue", "cash access service")),
    "Vehicle": (("workshop repair invoice", "vehicle maintenance work", "wheel alignment service"), ("engine service work", "tyre fitting", "automobile repair"), ("garage labor", "motor repair invoice", "vehicle inspection work")),
    "Transfers": (("beneficiary remittance", "peer account movement", "bank to bank instruction"), ("recipient funds movement", "person to person payment", "external account instruction"), ("counterparty remittance", "beneficiary account movement", "funds transfer instruction")),
    "Bank Charges": (("account servicing fee", "ledger maintenance cost", "service assessment charge"), ("account administration cost", "statement service amount", "banking facility charge"), ("account upkeep cost", "financial service assessment", "ledger service amount")),
    "Others": (("museum admission", "community contribution", "event ticket"), ("civic venue entry", "local giving", "public event access"), ("cultural visit", "community support", "public gathering ticket")),
}

TEMPLATES = {
    "train": (
        "{merchant} {context} POS PURCHASE TRACE {reference}",
        "CARD ENTRY AT {merchant} FOR {context} AUTH {reference}",
        "UPI PAYMENT {merchant} {context} ORDER {reference}",
        "{context} SETTLED TO {merchant} LOCATION REF {reference}",
        "BANK NARRATION {merchant} | {context} | ROUTE {reference}",
        "STATEMENT LINE REFERENCE {reference}",
    ),
    "validation": (
        "ACCOUNT POSTING {reference}: {context} THROUGH {merchant}",
        "ELECTRONIC INSTRUCTION {merchant} / {context} / CODE {reference}",
        "SETTLEMENT RECORD {context}; NAME {merchant}; {reference}",
        "PAYMENT ORIGIN {reference}: {merchant} | PURPOSE {context}",
        "INSTRUCTION COMPLETED FOR {context} AT {merchant} / {reference}",
        "ACCOUNT SERVICING NOTICE REFERENCE {reference}",
    ),
    "challenge": (
        "ENTRY ADVICE {reference} {merchant} CONTEXT {context}",
        "NETWORK MESSAGE {context} VIA {merchant} ID {reference}",
        "{merchant} :: {context} :: AUTHORIZED EVENT {reference}",
        "PAYMENT MEMO {reference} FOR {context} SOURCE {merchant}",
        "LEDGER ITEM {context} | COUNTERPARTY {merchant} | {reference}",
        "FINANCIAL REGISTER RECORD CODE {reference}",
    ),
}

SPLIT_BY_MERCHANT_INDEX = {**{index: "train" for index in range(4)}, **{index: "validation" for index in range(4, 6)}, **{index: "challenge" for index in range(6, 8)}}


def _merchant_variant(name: str, variant_index: int) -> str:
    """Add controlled abbreviation and common spelling variants within a group."""
    words = name.split()
    if variant_index == 0 or not words:
        return name
    if variant_index == 1:
        words[0] = words[0][:4] + "."
    elif variant_index == 2:
        token = words[0]
        vowel_index = next((i for i in range(1, len(token) - 1) if token[i].lower() in "aeiou"), None)
        if vowel_index is not None:
            words[0] = token[:vowel_index] + token[vowel_index + 1:]
    elif variant_index == 3:
        abbreviations = {"Services": "Svc", "Company": "Co", "Center": "Ctr", "Network": "Net", "Department": "Dept", "Group": "Grp"}
        words[-1] = abbreviations.get(words[-1], words[-1][:4] + ".")
    else:
        words[0] = words[0] + (words[1][:2] if len(words) > 1 else "X")
        if len(words) > 1:
            words.pop(1)
    return " ".join(words)

def generate_categorization_dataset(seed: int = DATASET_SEED) -> list[dict]:
    """Generate 912 fixed-seed, manually labelled synthetic descriptions."""
    rng = random.Random(seed)
    rows = []
    used_references = set()
    for category in CATEGORIES:
        merchants = MERCHANTS[category]
        if len(merchants) != 8 or len(CONTEXTS[category]) != 3:
            raise RuntimeError(f"Synthetic dataset definition is incomplete for {category}.")
        for merchant_index, merchant in enumerate(merchants):
            split = SPLIT_BY_MERCHANT_INDEX[merchant_index]
            split_index = {"train": 0, "validation": 1, "challenge": 2}[split]
            for template_index, template in enumerate(TEMPLATES[split]):
                reference = rng.randrange(100000, 999999)
                while reference in used_references:
                    reference = rng.randrange(100000, 999999)
                used_references.add(reference)
                context = CONTEXTS[category][split_index][template_index % 3]
                generic = template_index == 5
                description = template.format(
                    merchant="" if generic else _merchant_variant(merchant, template_index),
                    context="" if generic else context,
                    reference=f"{reference:06d}",
                )
                description = " ".join(description.split())
                rows.append({
                    "description": description,
                    "label": category,
                    "split": split,
                    "merchant_group": f"{category}::{merchant}",
                    "merchant_name": merchant,
                    "merchant_display": "" if generic else _merchant_variant(merchant, template_index),
                    "template_family": f"{split}:template-{template_index}",
                    "template_signature": template,
                    "manual_review_expected": generic,
                    "label_rationale": (
                        "Intentionally generic bank narration; the synthetic source label is known, "
                        "but the description alone may not support a reliable category."
                        if generic else f"Manually assigned from the synthetic {category} transaction context."
                    ),
                })
    rng.shuffle(rows)
    return rows


def _description_char_ngrams(description: str) -> set[str]:
    normalized = re.sub(r"\b\d{6}\b", "<reference>", description.casefold())
    return {normalized[index:index + 3] for index in range(max(0, len(normalized) - 2))}


def _near_duplicate_description_count(left_rows: list[dict], right_rows: list[dict], threshold: float = 0.90) -> int:
    left_features = [_description_char_ngrams(row["description"]) for row in left_rows]
    right_features = [_description_char_ngrams(row["description"]) for row in right_rows]
    count = 0
    for left in left_features:
        for right in right_features:
            union = left | right
            similarity = len(left & right) / len(union) if union else 1.0
            if similarity >= threshold:
                count += 1
    return count


def _validate_dataset(rows: list[dict]) -> None:
    if len(rows) != 912 or len({row["description"] for row in rows}) != len(rows):
        raise RuntimeError("Synthetic categorization dataset has an invalid size or duplicate descriptions.")
    if any(row["label"] not in CATEGORIES or row["split"] not in TEMPLATES for row in rows):
        raise RuntimeError("Synthetic categorization dataset has an unsupported label or split.")
    split_rows = {split: [row for row in rows if row["split"] == split] for split in TEMPLATES}
    merchant_groups = {split: {row["merchant_group"] for row in subset} for split, subset in split_rows.items()}
    template_families = {split: {row["template_family"] for row in subset} for split, subset in split_rows.items()}
    template_signatures = {split: set(TEMPLATES[split]) for split in TEMPLATES}
    for left, right in (("train", "validation"), ("train", "challenge"), ("validation", "challenge")):
        if merchant_groups[left] & merchant_groups[right] or template_families[left] & template_families[right]:
            raise RuntimeError("Synthetic categorization split has shared merchant or template groups.")
        if template_signatures[left] & template_signatures[right]:
            raise RuntimeError("Synthetic categorization split has shared description templates.")
        for first in template_signatures[left]:
            for second in template_signatures[right]:
                if SequenceMatcher(None, first.casefold(), second.casefold(), autojunk=False).ratio() >= 0.9:
                    raise RuntimeError("Synthetic categorization splits have near-duplicate template families.")
    text_by_split = {name: {row["description"] for row in subset} for name, subset in split_rows.items()}
    if any(text_by_split[left] & text_by_split[right] for left, right in (("train", "validation"), ("train", "challenge"), ("validation", "challenge"))):
        raise RuntimeError("Synthetic categorization split has duplicate descriptions.")
    if any(
        _near_duplicate_description_count(split_rows[left], split_rows[right])
        for left, right in (("train", "validation"), ("train", "challenge"), ("validation", "challenge"))
    ):
        raise RuntimeError("Synthetic categorization split has near-duplicate descriptions.")

def _metrics(actual: list[str], predicted: list[str]) -> dict:
    precision, recall, f1, support = precision_recall_fscore_support(
        actual, predicted, labels=list(CATEGORIES), average=None, zero_division=0,
    )
    matrix = confusion_matrix(actual, predicted, labels=list(CATEGORIES))
    per_category = {
        category: {
            "precision": round(float(precision[index]), 4),
            "recall": round(float(recall[index]), 4),
            "f1": round(float(f1[index]), 4),
            "support": int(support[index]),
        }
        for index, category in enumerate(CATEGORIES)
    }
    return {
        "sample_count": len(actual),
        "accuracy": round(float(accuracy_score(actual, predicted)), 4) if actual else None,
        "precision_macro": round(float(sum(precision) / len(CATEGORIES)), 4),
        "recall_macro": round(float(sum(recall) / len(CATEGORIES)), 4),
        "f1_macro": round(float(sum(f1) / len(CATEGORIES)), 4),
        "per_category": per_category,
        "confusion_matrix": {
            actual_label: {predicted_label: int(matrix[i, j]) for j, predicted_label in enumerate(CATEGORIES)}
            for i, actual_label in enumerate(CATEGORIES)
        },
    }


def _model_pipeline(classifier) -> Pipeline:
    return Pipeline([
        ("vectorizer", CountVectorizer(
            lowercase=True, strip_accents="unicode", ngram_range=(1, 2), min_df=1,
            token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z0-9]+\b",
        )),
        ("classifier", classifier),
    ])


@lru_cache(maxsize=1)
def _fit_research_models():
    rows = generate_categorization_dataset()
    _validate_dataset(rows)
    splits = {name: [row for row in rows if row["split"] == name] for name in TEMPLATES}
    train_texts = [row["description"] for row in splits["train"]]
    train_labels = [row["label"] for row in splits["train"]]
    models = {
        "multinomial_naive_bayes": _model_pipeline(MultinomialNB(alpha=0.5)),
        "logistic_regression": _model_pipeline(LogisticRegression(
            max_iter=2000, random_state=DATASET_SEED, solver="lbfgs",
        )),
    }
    for model in models.values():
        model.fit(train_texts, train_labels)
    return rows, splits, models


def select_model(validation_metrics: dict) -> str:
    """Choose the ML candidate using validation macro F1, then accuracy.

    Challenge labels are deliberately not accepted by this function.
    """
    candidates = ("multinomial_naive_bayes", "logistic_regression")
    return max(
        candidates,
        key=lambda name: (
            validation_metrics[name]["f1_macro"],
            validation_metrics[name]["accuracy"],
            name == "multinomial_naive_bayes",
        ),
    )


def explain_model_example(model, model_name: str) -> dict:
    """Explain a fitted model using its own probability function and fixed LIME seed."""
    classes = [str(label) for label in model.named_steps["classifier"].classes_]
    probabilities = model.predict_proba([EXPLANATION_TEXT])[0]
    class_index = max(range(len(classes)), key=lambda index: probabilities[index])
    predicted = classes[class_index]
    explainer = LimeTextExplainer(
        class_names=classes,
        random_state=DATASET_SEED,
        bow=True,
        feature_selection="auto",
    )
    explanation = explainer.explain_instance(
        EXPLANATION_TEXT,
        model.predict_proba,
        labels=(class_index,),
        num_features=8,
        num_samples=EXPLANATION_SAMPLES,
    )
    contributions = [
        {"word": str(word), "weight": round(float(weight), 6)}
        for word, weight in explanation.as_list(label=class_index)
    ]
    return {
        "text": EXPLANATION_TEXT,
        "model": model_name,
        "predicted_category": predicted,
        "predicted_class_index": class_index,
        "class_names": classes,
        "model_scores": [
            {"category": category, "score": round(float(probabilities[index]), 6)}
            for index, category in enumerate(classes)
        ],
        "score_label": "Model probability scores from predict_proba; not calibrated confidence or a correctness guarantee.",
        "word_contributions": contributions,
        "top_positive": sorted((item for item in contributions if item["weight"] > 0), key=lambda item: item["weight"], reverse=True),
        "top_negative": sorted((item for item in contributions if item["weight"] < 0), key=lambda item: item["weight"]),
        "explanation_method": f"LimeTextExplainer using the fitted {model_name} pipeline predict_proba function.",
        "limitations": "LIME is a local approximation of this model for this synthetic description; it does not establish correctness or explain the production keyword rules.",
    }


def explain_nb_example(model=None) -> dict:
    """Retain the Naive Bayes comparison explanation."""
    if model is None:
        _rows, _splits, models = _fit_research_models()
        model = models["multinomial_naive_bayes"]
    return explain_model_example(model, "Multinomial Naive Bayes")


def explain_logistic_regression_example(model=None) -> dict:
    """Explain the fitted Logistic Regression candidate with its own probabilities."""
    if model is None:
        _rows, _splits, models = _fit_research_models()
        model = models["logistic_regression"]
    return explain_model_example(model, "Logistic Regression")


def _select_lime_evaluation_examples(challenge_rows: list[dict]) -> list[dict]:
    """Select the first fixed-order challenge description for each source class.

    Selection uses only the deterministic challenge split and category ordering,
    never predictions, explanation scores, or observed results.
    """
    first_by_stratum = {}
    for row in challenge_rows:
        category = row.get("label")
        description = row.get("description")
        if category in CATEGORIES and isinstance(description, str) and description.strip():
            is_ambiguous = bool(row.get("manual_review_expected"))
            first_by_stratum.setdefault((category, is_ambiguous), description.strip())
    return [
        {
            "source_category": category,
            "evaluation_group": "ambiguous" if is_ambiguous else "contextual",
            "description": first_by_stratum[(category, is_ambiguous)],
        }
        for category in CATEGORIES
        for is_ambiguous in (False, True)
        if (category, is_ambiguous) in first_by_stratum
    ]


def _split_perturbation_masks(neighborhood_data, test_fraction: float, split_seed: int) -> dict:
    """Split mask groups, keeping every duplicate occurrence in one fold.

    All row occurrences are retained, so kernel weighting and the sampled mask
    frequency are preserved within each fold. Fold assignment uses only masks,
    their multiplicities, and a fixed random seed; classifier outputs are not
    involved. The all-words original instance is always fitted, never scored.
    """
    data = np.asarray(neighborhood_data)
    if data.ndim != 2 or not len(data) or not data.shape[1]:
        return {"status": "insufficient_unique_masks", "reason": "Perturbation mask matrix is empty or invalid."}
    try:
        valid_binary_data = np.isfinite(data).all() and np.isin(data, (0, 1)).all()
    except (TypeError, ValueError):
        valid_binary_data = False
    if not valid_binary_data:
        return {"status": "insufficient_unique_masks", "reason": "Perturbation rows are not finite binary word masks."}
    if not 0 < test_fraction < 1:
        raise ValueError("test_fraction must be between 0 and 1")
    groups = {}
    for row_index, row in enumerate(data):
        key = tuple(np.asarray(row, dtype=np.uint8).tolist())
        groups.setdefault(key, []).append(row_index)
    original_mask = tuple([1] * data.shape[1])
    if original_mask not in groups:
        return {
            "status": "insufficient_unique_masks",
            "reason": "The all-words original mask is missing from the perturbation matrix.",
            "unique_mask_count": len(groups),
        }
    if len(groups) < 4:
        return {
            "status": "insufficient_unique_masks",
            "reason": "At least four unique masks are required to retain two fitting masks and two holdout masks.",
            "unique_mask_count": len(groups),
            "cross_split_mask_count": 0,
        }

    candidates = [key for key in groups if key != original_mask]
    rng = np.random.RandomState((int(split_seed) + LIME_MASK_SPLIT_SEED_OFFSET) % (2 ** 32))
    rng.shuffle(candidates)
    target_holdout_rows = max(2, int(round(len(data) * test_fraction)))
    row_totals = np.cumsum([len(groups[key]) for key in candidates])
    split_options = range(2, len(candidates))  # at least 2 unique masks in both folds
    if not split_options:
        return {
            "status": "insufficient_unique_masks",
            "reason": "Not enough unique masks remain after reserving the original mask for fitting.",
            "unique_mask_count": len(groups),
            "cross_split_mask_count": 0,
        }
    prefix_length = min(
        split_options,
        key=lambda count: (abs(int(row_totals[count - 1]) - target_holdout_rows), int(row_totals[count - 1]) > target_holdout_rows, count),
    )
    holdout_keys = set(candidates[:prefix_length])
    fitting_keys = set(groups) - holdout_keys
    fitting_indices = np.asarray(sorted(index for key in fitting_keys for index in groups[key]), dtype=int)
    holdout_indices = np.asarray(sorted(index for key in holdout_keys for index in groups[key]), dtype=int)
    cross_split_count = len(fitting_keys & holdout_keys)
    if len(fitting_keys) < 2 or len(holdout_keys) < 2 or cross_split_count:
        return {
            "status": "insufficient_unique_masks",
            "reason": "A disjoint split with at least two unique masks in each fold could not be formed.",
            "unique_mask_count": len(groups),
            "cross_split_mask_count": cross_split_count,
        }
    return {
        "status": "complete",
        "fitting_indices": fitting_indices,
        "holdout_indices": holdout_indices,
        "unique_mask_count": len(groups),
        "fitting_unique_mask_count": len(fitting_keys),
        "holdout_unique_mask_count": len(holdout_keys),
        "fitting_row_count": len(fitting_indices),
        "holdout_row_count": len(holdout_indices),
        "duplicate_row_count": len(data) - len(groups),
        "cross_split_mask_count": cross_split_count,
        "holdout_fraction_by_rows": len(holdout_indices) / len(data),
        "original_mask_in_fitting": original_mask in fitting_keys,
    }


def _select_features_including_cutoff_ties(feature_scores, num_features: int) -> np.ndarray:
    """Stable descending absolute ranking, including nonzero cutoff ties."""
    scores = np.asarray(feature_scores, dtype=float).reshape(-1)
    order = sorted(range(len(scores)), key=lambda index: (-abs(float(scores[index])), index))
    if not order or num_features <= 0:
        return np.asarray([], dtype=int)
    if len(order) <= num_features:
        return np.asarray(order, dtype=int)
    cutoff = abs(float(scores[order[num_features - 1]]))
    if cutoff <= LIME_FEATURE_TIE_TOLERANCE:
        # Zero-effect features are not meaningful stability features; retain
        # the ordinary fixed-size selection in this degenerate case.
        return np.asarray(order[:num_features], dtype=int)
    selected = [index for index in order if abs(float(scores[index])) >= cutoff - LIME_FEATURE_TIE_TOLERANCE]
    return np.asarray(selected, dtype=int)


def _signed_top_feature_set(explanation, label: int) -> set[tuple[str, int]]:
    contributions = explanation.as_list(label=label)
    nonzero = [
        (str(word).casefold(), float(weight))
        for word, weight in contributions
        if math.isfinite(float(weight)) and float(weight) != 0
    ]
    ordered = sorted(nonzero, key=lambda item: (-abs(item[1]), item[0]))
    if not ordered:
        return set()
    cutoff = abs(ordered[min(LIME_EVALUATION_TOP_K, len(ordered)) - 1][1])
    selected = [item for item in ordered if abs(item[1]) >= cutoff - LIME_FEATURE_TIE_TOLERANCE]
    return {(word, 1 if weight > 0 else -1) for word, weight in selected}


def _pairwise_signed_jaccard(feature_sets: list[set[tuple[str, int]]]) -> float | None:
    scores = []
    for left, right in combinations(feature_sets, 2):
        union = left | right
        if union:
            scores.append(len(left & right) / len(union))
    # An empty/empty comparison has no features to compare, so it is undefined,
    # not perfect agreement.
    return float(np.mean(scores)) if scores else None


def _weighted_holdout_r2(actual, predicted, weights) -> float | None:
    """Weighted R-squared on perturbations withheld from surrogate fitting."""
    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    weights = np.asarray(weights, dtype=float)
    if actual.shape != predicted.shape or actual.shape != weights.shape:
        return None
    if not np.isfinite(actual).all() or not np.isfinite(predicted).all() or not np.isfinite(weights).all():
        return None
    weight_sum = float(weights.sum())
    if not len(actual) or weight_sum <= 0 or not np.isfinite(weight_sum):
        return None
    mean = float(np.average(actual, weights=weights))
    total = float(np.sum(weights * (actual - mean) ** 2))
    if total <= 1e-12:
        return None
    residual = float(np.sum(weights * (actual - predicted) ** 2))
    return 1.0 - residual / total


def _locality_weighted_holdout_r2(actual, predicted, distances, kernel_fn) -> float | None:
    """Apply the LIME kernel to holdout distances before computing weighted R²."""
    return _weighted_holdout_r2(actual, predicted, kernel_fn(np.asarray(distances)))


def evaluate_lime_explanations(
    models: dict,
    examples: list[dict],
    seeds: tuple[int, ...] = LIME_EVALUATION_SEEDS,
    num_samples: int = LIME_EVALUATION_SAMPLES,
) -> dict:
    """Evaluate local fidelity and explanation stability without fitting models.

    LIME perturbations are grouped by exact binary word mask, then mask groups
    are deterministically assigned to fitting or holdout. All duplicate rows
    stay together, preserving their occurrence frequency and locality weights.
    The model's predicted-class probability is the fidelity target.
    """
    expected_models = (
        ("multinomial_naive_bayes", "Multinomial Naive Bayes"),
        ("logistic_regression", "Logistic Regression"),
    )
    if not isinstance(models, dict):
        return {"status": "unavailable", "reason": "Fitted model mapping is unavailable.", "evaluated_examples": 0}
    missing_models = [name for name, _label in expected_models if name not in models]
    if missing_models:
        return {
            "status": "unavailable", "reason": "Required fitted research models are missing.",
            "missing_models": missing_models, "evaluated_examples": 0,
        }
    if not isinstance(examples, list):
        return {"status": "unavailable", "reason": "Evaluation examples must be a list.", "evaluated_examples": 0}
    if not isinstance(seeds, (tuple, list)) or not seeds or any(
        not isinstance(seed, int) or isinstance(seed, bool) for seed in seeds
    ) or len(set(seeds)) != len(seeds):
        raise ValueError("LIME evaluation seeds must be a non-empty sequence of unique integers")
    if not isinstance(num_samples, int) or isinstance(num_samples, bool) or num_samples < 20:
        raise ValueError("LIME evaluation requires at least 20 perturbation samples")

    valid_examples = [
        {
            "description": item["description"].strip(),
            "source_category": item.get("source_category"),
            "evaluation_group": item.get("evaluation_group"),
        }
        for item in examples
        if isinstance(item, dict) and isinstance(item.get("description"), str) and item["description"].strip()
    ]
    if not valid_examples:
        return {
            "status": "unavailable", "reason": "No non-empty synthetic challenge descriptions were supplied.",
            "evaluated_examples": 0, "excluded_invalid_examples": len(examples),
        }

    model_results = {}
    for model_key, model_label in expected_models:
        model = models[model_key]
        classes = [str(value) for value in model.named_steps["classifier"].classes_]
        per_example = []
        for item in valid_examples:
            description = item["description"]
            original_scores = np.asarray(model.predict_proba([description])[0], dtype=float)
            predicted_index = int(np.argmax(original_scores))
            predicted_category = classes[predicted_index]
            fidelities = []
            feature_sets = []
            seed_mask_diagnostics = []
            for seed in seeds:
                explainer = LimeTextExplainer(
                    class_names=classes, random_state=seed, bow=True, feature_selection="auto",
                )
                captured = {}
                base = explainer.base
                fit_surrogate = base.explain_instance_with_data
                select_features = base.feature_selection

                def select_features_with_stable_ties(data, labels, weights, num_features, method):
                    highest_weights = method == "highest_weights" or (method == "auto" and num_features > 6)
                    if not highest_weights:
                        return select_features(data, labels, weights, num_features, method)
                    ranker = Ridge(alpha=0.01, fit_intercept=True, random_state=base.random_state)
                    ranker.fit(data, labels, sample_weight=weights)
                    scores = np.asarray(ranker.coef_, dtype=float).reshape(-1) * np.asarray(data[0], dtype=float).reshape(-1)
                    return _select_features_including_cutoff_ties(scores, num_features)

                # Match LIME's highest_weights ranking and Ridge settings, but
                # include all nonzero features tied at the top-eight boundary.
                base.feature_selection = select_features_with_stable_ties

                def fit_on_training_perturbations(
                    neighborhood_data, neighborhood_labels, distances, label,
                    num_features, feature_selection="auto", model_regressor=None,
                ):
                    split = _split_perturbation_masks(neighborhood_data, 0.20, seed)
                    captured["mask_split"] = {key: value for key, value in split.items() if key not in {"fitting_indices", "holdout_indices"}}
                    if split["status"] == "complete":
                        fitting = split["fitting_indices"]
                        holdout = split["holdout_indices"]
                        captured["data"] = np.asarray(neighborhood_data[holdout])
                        captured["labels"] = np.asarray(neighborhood_labels[holdout])
                        captured["distances"] = np.asarray(distances[holdout])
                        result = fit_surrogate(
                            neighborhood_data[fitting], neighborhood_labels[fitting],
                            distances[fitting], label, num_features,
                            feature_selection=feature_selection, model_regressor=model_regressor,
                        )
                    else:
                        # Keep the LIME explanation available, but mark fidelity
                        # unavailable instead of pretending a holdout exists.
                        result = fit_surrogate(
                            neighborhood_data, neighborhood_labels, distances, label, num_features,
                            feature_selection=feature_selection, model_regressor=model_regressor,
                        )
                    captured["surrogate"] = result
                    return result

                # Patch only this explainer instance; no classifier or global LIME state changes.
                base.explain_instance_with_data = fit_on_training_perturbations
                explanation = explainer.explain_instance(
                    description, model.predict_proba, labels=(predicted_index,),
                    num_features=LIME_EVALUATION_TOP_K, num_samples=num_samples,
                )
                intercept, local_exp, _training_score, _local_prediction = captured["surrogate"]
                split_diagnostics = captured["mask_split"]
                if split_diagnostics["status"] == "complete":
                    holdout = captured["data"]
                    surrogate_predictions = np.full(len(holdout), float(intercept), dtype=float)
                    for feature_id, coefficient in local_exp:
                        surrogate_predictions += holdout[:, feature_id] * float(coefficient)
                    actual_probabilities = captured["labels"][:, predicted_index]
                    fidelity = _locality_weighted_holdout_r2(
                        actual_probabilities, surrogate_predictions,
                        captured["distances"], base.kernel_fn,
                    )
                    fidelities.append(fidelity)
                    split_diagnostics["fidelity_status"] = "complete" if fidelity is not None else "undefined_weighted_target_variance"
                else:
                    fidelity = None
                    fidelities.append(None)
                    split_diagnostics["fidelity_status"] = "insufficient_unique_masks"
                seed_mask_diagnostics.append({"seed": seed, **split_diagnostics})
                feature_sets.append(_signed_top_feature_set(explanation, predicted_index))

            valid_fidelities = [score for score in fidelities if score is not None and math.isfinite(score)]
            stability_score = _pairwise_signed_jaccard(feature_sets)
            per_example.append({
                "description": description,
                "source_category": item.get("source_category"),
                "evaluation_group": item.get("evaluation_group"),
                "predicted_category": predicted_category,
                "fidelity_by_seed": [None if score is None else float(score) for score in fidelities],
                "mean_holdout_weighted_r2": float(np.mean(valid_fidelities)) if valid_fidelities else None,
                "signed_top_feature_jaccard": round(stability_score, 6) if stability_score is not None else None,
                "mask_split_by_seed": seed_mask_diagnostics,
                "evaluation_status": (
                    "complete" if len(valid_fidelities) == len(seeds)
                    else "partial" if valid_fidelities
                    else "unavailable"
                ),
            })
        fidelity_values = [row["mean_holdout_weighted_r2"] for row in per_example if row["mean_holdout_weighted_r2"] is not None]
        stability_values = [row["signed_top_feature_jaccard"] for row in per_example if row["signed_top_feature_jaccard"] is not None]
        all_seed_scores = [score for row in per_example for score in row["fidelity_by_seed"]]
        negative_r2_count = sum(score is not None and score < 0 for score in all_seed_scores)
        undefined_r2_count = sum(score is None for score in all_seed_scores)
        group_metrics = {}
        for group_name in sorted({row.get("evaluation_group") for row in per_example if row.get("evaluation_group")}):
            group_rows = [row for row in per_example if row.get("evaluation_group") == group_name]
            group_fidelity = [row["mean_holdout_weighted_r2"] for row in group_rows if row["mean_holdout_weighted_r2"] is not None]
            group_stability = [row["signed_top_feature_jaccard"] for row in group_rows if row["signed_top_feature_jaccard"] is not None]
            group_metrics[group_name] = {
                "evaluated_examples": len(group_rows),
                "macro_mean_holdout_weighted_r2": float(np.mean(group_fidelity)) if group_fidelity else None,
                "macro_signed_top_feature_jaccard": round(float(np.mean(group_stability)), 6) if group_stability else None,
            }
        model_results[model_key] = {
            "model": model_label,
            "evaluated_examples": len(per_example),
            "fidelity_evaluable_examples": len(fidelity_values),
            "stability_evaluable_examples": len(stability_values),
            "predicted_category_counts": dict(Counter(row["predicted_category"] for row in per_example)),
            "evaluation_group_counts": dict(Counter(row["evaluation_group"] for row in per_example)),
            "evaluation_group_metrics": group_metrics,
            "negative_r2_seed_count": negative_r2_count,
            "undefined_r2_seed_count": undefined_r2_count,
            "undefined_stability_example_count": sum(row["signed_top_feature_jaccard"] is None for row in per_example),
            "insufficient_unique_mask_seed_count": sum(
                diagnostic["status"] == "insufficient_unique_masks"
                for row in per_example for diagnostic in row["mask_split_by_seed"]
            ),
            "macro_mean_holdout_weighted_r2": float(np.mean(fidelity_values)) if fidelity_values else None,
            "macro_signed_top_feature_jaccard": round(float(np.mean(stability_values)), 6) if stability_values else None,
            "examples": per_example,
        }
    reference_examples = model_results["multinomial_naive_bayes"]["examples"]
    mask_split_diagnostics = [
        {
            "description": row["description"],
            "source_category": row.get("source_category"),
            "evaluation_group": row["evaluation_group"],
            "by_seed": row["mask_split_by_seed"],
        }
        for row in reference_examples
    ]
    complete_mask_splits = [
        seed_result
        for row in mask_split_diagnostics
        for seed_result in row["by_seed"]
        if seed_result["status"] == "complete"
    ]
    all_mask_counts = [row["unique_mask_count"] for row in complete_mask_splits]
    overall_status = "complete" if all(
        row["evaluation_status"] == "complete"
        for result in model_results.values() for row in result["examples"]
    ) else "partial"
    return {
        "status": overall_status,
        "dataset_version": DATASET_VERSION,
        "dataset_seed": DATASET_SEED,
        "evaluation_set_method": "Fixed first challenge-split description per source category and ambiguity stratum (one contextual and one ambiguous per category).",
        "evaluated_examples": len(valid_examples),
        "excluded_invalid_examples": len(examples) - len(valid_examples),
        "random_seeds": list(seeds),
        "perturbation_samples_per_seed": num_samples,
        "fidelity_metric": "Mask-disjoint locality-weighted holdout R-squared between the LIME surrogate and the original model's predicted-class probability.",
        "stability_metric": "Signed top-word set overlap (Jaccard): mean pairwise overlap of signed top-eight word sets across seeds. Ties at the cutoff are all included; missing features reduce overlap; an empty/empty pair is undefined and excluded.",
        "aggregation_method": (
            "For each description, average valid mask-disjoint fidelity R-squared values across seeds and compute mean pairwise signed top-word set overlap; "
            "each model result is the unweighted macro mean across descriptions. Duplicate mask rows remain in their assigned fold, preserving their occurrence frequency and individual LIME kernel weights. The challenge set contains one fixed-order contextual and one ambiguous description per source category; source labels do not enter either metric."
        ),
        "protocol": (
            "Exact binary word masks are grouped so every occurrence of a mask stays in one fold. The all-words original row is forced into fitting; other mask groups are shuffled using the LIME seed plus a fixed split-seed offset, then a prefix is selected whose total row multiplicity is closest to a 20% holdout target while retaining at least two unique masks per fold. The same mask split is used for both models. All rows and their original distances are retained; LIME kernel weights are applied to fitting rows by LimeBase and to holdout rows by the same explainer kernel. Classifiers are frozen and only predict_proba is called."
        ),
        "limitations": (
            "This is a synthetic challenge-set explanation study, not explanation correctness or classifier accuracy. LIME's text perturbation assumes "
            "independent feature masking that may create implausible descriptions. CountVectorizer uses correlated unigram and bigram features while "
            "LIME masks text tokens; attributions are therefore representation-dependent. Stability is only across the listed seeds and signed top-word set overlap; it is not semantic usefulness."
        ),
        "mask_split_summary": {
            "neighborhood_count": len(mask_split_diagnostics) * len(seeds),
            "complete_neighborhood_count": len(complete_mask_splits),
            "insufficient_unique_mask_neighborhood_count": len(mask_split_diagnostics) * len(seeds) - len(complete_mask_splits),
            "unique_mask_count_min": min(all_mask_counts) if all_mask_counts else None,
            "unique_mask_count_max": max(all_mask_counts) if all_mask_counts else None,
            "unique_mask_count_mean": float(np.mean(all_mask_counts)) if all_mask_counts else None,
            "fitting_unique_mask_count_min": min(row["fitting_unique_mask_count"] for row in complete_mask_splits) if complete_mask_splits else None,
            "fitting_unique_mask_count_max": max(row["fitting_unique_mask_count"] for row in complete_mask_splits) if complete_mask_splits else None,
            "holdout_unique_mask_count_min": min(row["holdout_unique_mask_count"] for row in complete_mask_splits) if complete_mask_splits else None,
            "holdout_unique_mask_count_max": max(row["holdout_unique_mask_count"] for row in complete_mask_splits) if complete_mask_splits else None,
            "fitting_row_count_min": min(row["fitting_row_count"] for row in complete_mask_splits) if complete_mask_splits else None,
            "fitting_row_count_max": max(row["fitting_row_count"] for row in complete_mask_splits) if complete_mask_splits else None,
            "holdout_row_count_min": min(row["holdout_row_count"] for row in complete_mask_splits) if complete_mask_splits else None,
            "holdout_row_count_max": max(row["holdout_row_count"] for row in complete_mask_splits) if complete_mask_splits else None,
            "cross_split_mask_count": sum(row["cross_split_mask_count"] for row in complete_mask_splits),
            "original_mask_in_fitting_for_all_complete_neighborhoods": all(row["original_mask_in_fitting"] for row in complete_mask_splits),
            "diagnostics_by_description_and_seed": mask_split_diagnostics,
        },
        "models": model_results,
    }


def _category_name_matches(description: str, category: str) -> bool:
    normalized_description = " ".join(re.findall(r"[a-z0-9]+", description.casefold()))
    normalized_category = " ".join(re.findall(r"[a-z0-9]+", category.casefold()))
    return f" {normalized_category} " in f" {normalized_description} "


def _data_leakage_audit(rows: list[dict], splits: dict[str, list[dict]]) -> dict:
    split_names = tuple(splits)
    groups = {name: {row["merchant_group"] for row in splits[name]} for name in split_names}
    merchants = {name: {row["merchant_name"] for row in splits[name]} for name in split_names}
    families = {name: {row["template_family"] for row in splits[name]} for name in split_names}
    descriptions = {name: {row["description"] for row in splits[name]} for name in split_names}
    pairs = (("train", "validation"), ("train", "challenge"), ("validation", "challenge"))
    overlap_key = lambda left, right: f"{left}_vs_{right}"
    template_near_duplicates = sum(
        SequenceMatcher(None, first.casefold(), second.casefold(), autojunk=False).ratio() >= 0.9
        for left, right in pairs
        for first in TEMPLATES[left]
        for second in TEMPLATES[right]
    )
    label_matches = {
        split: {
            category: sum(
                row["label"] == category and _category_name_matches(row["description"], category)
                for row in rows if row["split"] == split
            )
            for category in CATEGORIES
        }
        for split in split_names
    }
    return {
        "merchant_group_counts": {name: len(groups[name]) for name in split_names},
        "exact_merchant_name_overlap_counts": {
            overlap_key(left, right): len(merchants[left] & merchants[right]) for left, right in pairs
        },
        "merchant_group_overlap_counts": {
            overlap_key(left, right): len(groups[left] & groups[right]) for left, right in pairs
        },
        "template_family_overlap_counts": {
            overlap_key(left, right): len(families[left] & families[right]) for left, right in pairs
        },
        "exact_description_overlap_counts": {
            overlap_key(left, right): len(descriptions[left] & descriptions[right]) for left, right in pairs
        },
        "near_duplicate_description_pairs_at_or_above_0_90_char_trigram_jaccard": {
            overlap_key(left, right): _near_duplicate_description_count(splits[left], splits[right]) for left, right in pairs
        },
        "near_duplicate_template_pairs_at_or_above_0_90": int(template_near_duplicates),
        "target_category_name_matches_by_split": label_matches,
        "assessment": (
            "No exact merchant, merchant-group, template-family, template-signature (>=0.90), or description overlap crosses splits. "
            "However, some generated descriptions contain the exact name of their assigned category. This is a lexical target cue "
            "in the authored synthetic context, not reuse of held-out labels or records; it can make challenge performance optimistic."
        ),
    }


def _validation_review_analysis(labels: list[str], predictions: list[str], probability_rows, manual_review_expected: list[bool]) -> dict:
    """Show validation-only selective metrics over observed model-score cutoffs."""
    maximum_scores = [float(max(row)) for row in probability_rows]
    thresholds = sorted({0.0, *maximum_scores})
    curve = []
    for threshold in thresholds:
        accepted = [index for index, score in enumerate(maximum_scores) if score >= threshold]
        if not accepted:
            continue
        metrics = _metrics(
            [labels[index] for index in accepted],
            [predictions[index] for index in accepted],
        )
        curve.append({
            "score_cutoff": round(float(threshold), 6),
            "accepted_count": len(accepted),
            "coverage": round(len(accepted) / len(labels), 4),
            "accuracy": metrics["accuracy"],
            "macro_f1": metrics["f1_macro"],
        })
    operating_point = max(curve, key=lambda item: (item["macro_f1"], item["coverage"]))
    accepted = [index for index, score in enumerate(maximum_scores) if score >= operating_point["score_cutoff"]]
    accepted_set = set(accepted)
    ambiguous_count = sum(manual_review_expected)
    ambiguous_accepted = sum(flag and index in accepted_set for index, flag in enumerate(manual_review_expected))
    non_ambiguous_referred = sum(not flag and index not in accepted_set for index, flag in enumerate(manual_review_expected))
    return {
        "evaluated_split": "validation",
        "score_definition": "Maximum uncalibrated predict_proba model score across classes; not a calibrated confidence estimate.",
        "cutoff_method": "All distinct observed validation maximum-score values plus zero; displayed operating point maximizes retained validation macro-F1, breaking ties by higher coverage.",
        "displayed_operating_point": operating_point,
        "validation_manual_review_counts": {
            "ambiguous_total": ambiguous_count,
            "ambiguous_accepted_by_score_cutoff": ambiguous_accepted,
            "ambiguous_referred_by_score_cutoff": ambiguous_count - ambiguous_accepted,
            "non_ambiguous_referred_by_score_cutoff": non_ambiguous_referred,
        },
        "curve": curve,
        "limitations": "This cutoff is selected and evaluated on the same small validation split, so its performance is optimistic and exploratory. It is not a production threshold; test any review policy on a separate, independently labeled dataset.",
    }


def evaluate_categorization_models(rule_categorizer) -> dict:
    rows, splits, models = _fit_research_models()
    labels = [row["label"] for row in splits["validation"]]
    validation_texts = [row["description"] for row in splits["validation"]]
    challenge_labels = [row["label"] for row in splits["challenge"]]
    challenge_texts = [row["description"] for row in splits["challenge"]]
    validation_metrics = {
        "keyword_rules_baseline": _metrics(labels, [rule_categorizer(text) for text in validation_texts]),
        **{name: _metrics(labels, model.predict(validation_texts).tolist()) for name, model in models.items()},
    }
    selected_model = select_model(validation_metrics)
    # The challenge labels are not used for fitting, feature selection, or choosing
    # the model. These scores are computed only after selection is finalized.
    challenge_metrics = {
        "keyword_rules_baseline": _metrics(challenge_labels, [rule_categorizer(text) for text in challenge_texts]),
        **{name: _metrics(challenge_labels, model.predict(challenge_texts).tolist()) for name, model in models.items()},
    }
    selected_pipeline = models[selected_model]
    challenge_predictions = selected_pipeline.predict(challenge_texts).tolist()
    incorrect = [
        {
            "description": row["description"],
            "expected_category": row["label"],
            "predicted_category": prediction,
            "manual_review_expected": row["manual_review_expected"],
        }
        for row, prediction in zip(splits["challenge"], challenge_predictions)
        if row["label"] != prediction
    ]
    challenge_by_ambiguity = {}
    for ambiguity_name, is_ambiguous in (("ambiguous", True), ("non_ambiguous", False)):
        selected = [
            (row, prediction)
            for row, prediction in zip(splits["challenge"], challenge_predictions)
            if row["manual_review_expected"] is is_ambiguous
        ]
        challenge_by_ambiguity[ambiguity_name] = _metrics(
            [row["label"] for row, _prediction in selected],
            [prediction for _row, prediction in selected],
        )
    split_sizes = {name: len(values) for name, values in splits.items()}
    category_counts = Counter(row["label"] for row in rows)
    split_category_counts = {
        name: dict(Counter(row["label"] for row in values))
        for name, values in splits.items()
    }
    manual_review_counts = {
        name: sum(row["manual_review_expected"] for row in values)
        for name, values in splits.items()
    }
    validation_probabilities = selected_pipeline.predict_proba(validation_texts)
    validation_review = _validation_review_analysis(
        labels,
        selected_pipeline.predict(validation_texts).tolist(),
        validation_probabilities,
        [row["manual_review_expected"] for row in splits["validation"]],
    )
    model_names = {
        "multinomial_naive_bayes": "Multinomial Naive Bayes",
        "logistic_regression": "Logistic Regression",
    }
    lime_explanation_evaluation = evaluate_lime_explanations(
        models,
        _select_lime_evaluation_examples(splits["challenge"]),
    )
    lime_explanation_evaluation["validation_selected_model"] = selected_model
    return {
        "data_origin": "Fixed-seed synthetic descriptions with manually assigned category labels; no real-user or bank transaction text is used.",
        "dataset_version": DATASET_VERSION,
        "seed": DATASET_SEED,
        "dataset_size": len(rows),
        "split_sizes": split_sizes,
        "category_distribution": dict(category_counts),
        "split_category_distribution": split_category_counts,
        "manual_review_expected_by_split": manual_review_counts,
        "ambiguity_definition": (
            "A row is marked ambiguous when it uses the generic bank-narration template with a random reference and no merchant or category context. "
            "Its synthetic source label is known to the evaluator but is not reasonably inferable from the displayed description alone; such cases should go to manual review."
        ),
        "data_leakage_audit": _data_leakage_audit(rows, splits),
        "challenge_metrics_by_ambiguity": challenge_by_ambiguity,
        "validation_manual_review_analysis": validation_review,
        "split_methodology": (
            "Merchant-grouped, deterministic split. Four of eight synthetic merchant groups per category are train, "
            "two validation, and two held-out challenge. Six split-specific description families are generated "
            "per merchant. Merchant groups and template families do not cross splits; text and structural similarity "
            "checks reject duplicate or near-duplicate cross-split descriptions."
        ),
        "feature_methodology": (
            "CountVectorizer word unigrams and bigrams (ngram_range=(1, 2)); vocabulary and counts are fit on the "
            "456 training descriptions only. No stemming, external pretrained embeddings, or held-out text fitting."
        ),
        "validation_metrics": validation_metrics,
        "challenge_metrics": challenge_metrics,
        "selected_model": selected_model,
        "selection_basis": "Validation macro F1, then validation accuracy; ties prefer Multinomial Naive Bayes. Challenge labels are not used for model selection.",
        "models": {
            "multinomial_naive_bayes": "Generative count-based baseline suited to sparse word-count features; Laplace-smoothed MultinomialNB.",
            "logistic_regression": "Discriminative linear alternative using the same CountVectorizer features and training split.",
            "linear_svm": "Not evaluated. Consider only after collecting a larger, independently labelled and merchant-diverse dataset; any margin score would need a separate calibration and manual-review policy.",
        },
        "challenge_incorrect_predictions": incorrect[:30],
        "challenge_incorrect_count": len(incorrect),
        "nb_lime_example": explain_nb_example(models["multinomial_naive_bayes"]),
        "selected_model_lime_example": explain_model_example(selected_pipeline, model_names[selected_model]),
        "lime_explanation_evaluation": lime_explanation_evaluation,
        "limitations": (
            "Synthetic labels and merchants do not represent real bank statements or population performance. The challenge "
            "set tests unseen synthetic merchant groups and wording, but remains small and generated. Exact target-category words "
            "occur in some descriptions and may inflate challenge results. Generic narration rows are intentionally ambiguous and "
            "should be reviewed. Model probability scores are not guaranteed confidence; explanations cannot compensate for inaccurate predictions."
        ),
        "manual_review_policy": "Treat generic narration rows and weak or ambiguous model outputs as review candidates; do not automatically change the production category from this experiment.",
    }

