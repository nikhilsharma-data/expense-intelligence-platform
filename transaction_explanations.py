"""Build and format transparent explanations for keyword-categorized transactions."""


def build_transaction_categorization_explanation(
    description,
    assigned_category,
    categorizer,
    *,
    categorization_source=None,
    merchant_rule_name=None,
):
    """Build a transparent, provenance-aware rationale without inventing history."""
    assigned = str(assigned_category or "Others")
    source = (
        str(categorization_source).strip()
        if categorization_source is not None
        else None
    )
    base = {
        "assigned_category": assigned,
        "explanation_method": "unavailable",
        "matched_keyword": None,
        "matched_rule": None,
        "current_rule_category": None,
        "basis": (
            "The explanation reflects the recorded categorization source for this transaction."
        ),
    }

    if not source:
        base["explanation"] = (
            "No categorization provenance was recorded for this historical transaction, "
            "so the original rationale cannot be verified."
        )
        return base

    if source == "merchant_rule":
        label = str(merchant_rule_name).strip() if merchant_rule_name else ""
        base.update({
            "explanation_method": "merchant_rule",
            "matched_rule": f"Merchant rule: {label}" if label else "Saved account merchant rule",
            "explanation": (
                f"Assigned {assigned} using your saved merchant rule ({label})."
                if label
                else f"Assigned {assigned} using your saved merchant rule."
            ),
            "basis": "Applied from your account-specific merchant rule during import.",
        })
        return base

    if source == "manual":
        base.update({
            "explanation_method": "manual",
            "matched_rule": "Manual category assignment",
            "explanation": f"Assigned {assigned} manually for this transaction.",
            "basis": "Set directly by an account user.",
        })
        return base

    if source not in {"keyword_rule", "fallback"}:
        base["explanation"] = (
            "The recorded categorization source is not recognized, "
            "so the original rationale cannot be verified."
        )
        return base

    current = categorizer(description, explain=True)
    current_category = str(current.get("category") or "Others")
    base["current_rule_category"] = current_category
    base["basis"] = (
        "The explanation is derived by applying the current keyword rules. "
        "The rule version used when older rows were stored is not recorded."
    )

    if current_category != assigned:
        base["explanation"] = (
            f"The stored category is {assigned}, but current rules would assign "
            f"{current_category}. The historical rule rationale cannot be verified."
        )
        return base

    matched_keywords = current.get("matched_keywords") or []
    matched_keyword = current.get("matched_keyword") or (
        matched_keywords[0] if matched_keywords else None
    )
    if source == "fallback":
        if current_category == "Others" and matched_keyword is None:
            base.update({
                "explanation_method": "fallback",
                "matched_rule": None,
                "explanation": (
                    "No configured keyword rule or saved merchant rule matched this description; "
                    "assigned to Others for review."
                ),
            })
            return base
        base["explanation"] = (
            "The transaction was recorded as a fallback assignment, but current rules "
            "no longer match that rationale."
        )
        return base

    if not matched_keyword:
        base["explanation"] = (
            "The current rule match could not be identified for this stored category."
        )
        return base

    base.update({
        "explanation_method": "keyword_rule",
        "matched_keyword": matched_keyword,
        "matched_rule": f"{current_category} category rule",
        "explanation": (
            f"Assigned {assigned} using the {current_category} category rule; "
            f"the description matched the keyword {matched_keyword!r}."
        ),
    })
    return base


def format_categorization_explanation(explanation):
    """Return compact, plain-text labels for the transaction detail UI."""
    if not isinstance(explanation, dict):
        explanation = {}
    labels = {
        "keyword_rule": "Keyword rule",
        "merchant_rule": "Merchant rule",
        "manual": "Manual assignment",
        "fallback": "Needs review (fallback)",
        "unavailable": "Historical rationale unavailable",
    }
    method = explanation.get("explanation_method", "unavailable")
    return {
        "method_label": labels.get(method, labels["unavailable"]),
        "message": (
            explanation.get("explanation")
            or "Categorization rationale is unavailable for this transaction."
        ),
    }
