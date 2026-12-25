from datetime import date, timedelta
import random
from statistics import median

from analytics import (
    detect_unusual_spending,
    evaluate_monthly_forecast,
    merge_coverage_intervals,
    monthly_spending_forecast,
    summarize_statement_coverage,
)


def test_chronological_rolling_origins_compare_both_methods():
    result = evaluate_monthly_forecast(
        ["2026-01", "2026-02", "2026-03", "2026-04"],
        [0, 0, 10, 0],
    )
    assert result["available"] is True
    assert result["periods"] == 2
    assert result["splits"][0]["train_through"] == "2026-02"
    assert result["splits"][0]["test_month"] == "2026-03"
    assert result["splits"][0]["forecast"] == 0
    assert result["splits"][0]["actual"] == 10
    assert result["splits"][1]["train_through"] == "2026-03"
    assert result["splits"][1]["test_month"] == "2026-04"
    assert result["mae"] == 6.67
    assert result["rmse"] == 7.45
    assert result["baseline_mae"] == 10
    assert result["baseline_rmse"] == 10


def test_metrics_are_withheld_when_too_few_holdouts_exist():
    result = evaluate_monthly_forecast(["2026-01", "2026-02", "2026-03"], [10, 20, 0])
    assert result["available"] is False
    assert result["periods"] == 1
    assert result["mae"] is None
    assert result["baseline_rmse"] is None
    assert "At least 2 held-out months" in result["reason"]


def test_forecast_suppresses_when_coverage_is_omitted_or_incomplete():
    empty = monthly_spending_forecast([])
    assert empty["available"] is False
    assert empty["history_months"] == 0
    assert empty["evaluation"]["available"] is False

    # Even 4 months of transactions MUST NOT infer complete coverage.
    tx_only = [
        (date(2026, 1, 1), -100),
        (date(2026, 2, 1), -200),
        (date(2026, 3, 1), -300),
        (date(2026, 4, 1), -400),
    ]
    inferred_blocked = monthly_spending_forecast(tx_only)
    assert inferred_blocked["available"] is False
    assert inferred_blocked["forecast_amount"] is None
    assert "never inferred from transaction dates" in inferred_blocked["reason"]
    assert inferred_blocked["history_months"] == 0
    assert inferred_blocked["coverage"]["complete_months"] == []
    assert inferred_blocked["coverage"]["uncovered_months"] == [
        "2026-01", "2026-02", "2026-03", "2026-04"
    ]

    sparse = monthly_spending_forecast(
        [(date(2026, 1, 1), -20)],
        coverage_intervals=[(date(2026, 1, 1), date(2026, 1, 31))],
    )
    assert sparse["available"] is False
    assert "at least 3 consecutive complete calendar months" in sparse["reason"]
    assert sparse["forecast_amount"] is None


def test_coverage_intervals_merge_adjacent_days_and_flag_gaps():
    merged = merge_coverage_intervals([
        (date(2026, 1, 1), date(2026, 1, 15)),
        (date(2026, 1, 16), date(2026, 1, 31)),
        (date(2026, 2, 1), date(2026, 2, 14)),
        (date(2026, 2, 16), date(2026, 2, 28)),
    ])
    # Jan 31 and Feb 1 are adjacent calendar days, so they merge seamlessly while Feb 15 remains a gap.
    assert merged == [
        (date(2026, 1, 1), date(2026, 2, 14)),
        (date(2026, 2, 16), date(2026, 2, 28)),
    ]
    summary = summarize_statement_coverage(merged, transaction_dates=[date(2026, 4, 5)])
    assert summary["complete_months"] == ["2026-01"]
    assert summary["partial_months"] == ["2026-02"]
    assert summary["uncovered_months"] == ["2026-03", "2026-04"]
    feb = next(item for item in summary["months"] if item["month"] == "2026-02")
    assert feb["missing_ranges"] == [{"start": "2026-02-15", "end": "2026-02-15"}]


def test_forecast_distinguishes_confirmed_zero_month_from_missing_coverage():
    # Complete Jan, transaction-free complete Feb, complete Mar -> enabled with Feb = 0.0.
    confirmed_zero = monthly_spending_forecast(
        [(date(2026, 1, 1), -100), (date(2026, 3, 1), -200)],
        coverage_intervals=[
            (date(2026, 1, 1), date(2026, 1, 31)),
            (date(2026, 2, 1), date(2026, 2, 28)),
            (date(2026, 3, 1), date(2026, 3, 31)),
        ],
    )
    assert confirmed_zero["available"] is True
    assert confirmed_zero["history_months"] == 3
    assert confirmed_zero["historical_actuals"][1] == {
        "month": "2026-02",
        "total": 0.0,
        "transactions": 0,
        "coverage_status": "complete",
    }
    assert confirmed_zero["forecast_month"] == "2026-04"
    assert confirmed_zero["forecast_amount"] == 100.0
    assert confirmed_zero["baseline_amount"] == 200.0

    # Missing Feb (uncovered) breaks consecutiveness and stays None, never 0.0.
    missing_feb = monthly_spending_forecast(
        [(date(2026, 1, 1), -100), (date(2026, 3, 1), -200), (date(2026, 4, 1), -300)],
        coverage_intervals=[
            (date(2026, 1, 1), date(2026, 1, 31)),
            (date(2026, 3, 1), date(2026, 3, 31)),
            (date(2026, 4, 1), date(2026, 4, 30)),
        ],
    )
    assert missing_feb["available"] is False
    assert missing_feb["historical_actuals"][1] == {
        "month": "2026-02",
        "total": None,
        "transactions": 0,
        "coverage_status": "uncovered",
    }
    assert "2026-02" in missing_feb["reason"]

    # Partial Feb between complete months also suppresses forecast.
    partial_feb = monthly_spending_forecast(
        [(date(2026, 1, 1), -100), (date(2026, 3, 1), -200), (date(2026, 4, 1), -300)],
        coverage_intervals=[
            (date(2026, 1, 1), date(2026, 1, 31)),
            (date(2026, 2, 1), date(2026, 2, 15)),
            (date(2026, 3, 1), date(2026, 3, 31)),
            (date(2026, 4, 1), date(2026, 4, 30)),
        ],
    )
    assert partial_feb["available"] is False
    assert "partial: 2026-02" in partial_feb["reason"]


def test_forecast_excludes_trailing_partial_month_and_reports_complete_run():
    rows = [
        (date(2026, 1, 1), -100),
        (date(2026, 3, 1), -300),
        (date(2026, 4, 1), -500),
        (date(2026, 5, 1), -400),
        (date(2026, 6, 3), -999),  # partial June must be excluded
    ]
    result = monthly_spending_forecast(
        rows,
        coverage_intervals=[
            (date(2026, 1, 1), date(2026, 5, 31)),
            (date(2026, 6, 1), date(2026, 6, 10)),
        ],
    )
    assert result["available"] is True
    assert result["horizon_months"] == 1
    assert result["history_months"] == 5
    assert result["history_transactions"] == 4
    assert result["historical_actuals"][1] == {
        "month": "2026-02",
        "total": 0.0,
        "transactions": 0,
        "coverage_status": "complete",
    }
    assert result["forecast_month"] == "2026-06"
    assert result["forecast_amount"] == 400
    assert result["excluded_months"] == ["2026-06"]
    assert "2026-06" in result["method"]
    assert result["evaluation"]["periods"] == 3
    assert result["currency"].startswith("Unknown")


def test_anomaly_detection_handles_empty_and_sparse_history_without_claims():
    empty = detect_unusual_spending([])
    assert empty["flags"] == []
    assert empty["assessed_categories"] == []
    assert empty["insufficient_history_categories"] == []
    assert empty["assessment_complete"] is False

    rows = [(date(2026, 1, i), "shop", "Shopping", -10) for i in range(1, 4)]
    result = detect_unusual_spending(rows)
    assert result["flags"] == []
    assert result["insufficient_history_categories"] == ["Shopping"]
    assert result["assessed_categories"] == []
    assert result["assessment_complete"] is False
    assert "At least 3 earlier" in result["sparse_history_message"]
    assert "fraud" in result["label"]

    # Same-day rows cannot build earlier-date history.
    same_day = [(date(2026, 1, 1), f"shop-{i}", "Shopping", -10) for i in range(5)]
    same_day_result = detect_unusual_spending(same_day)
    assert same_day_result["assessed_categories"] == []
    assert same_day_result["insufficient_history_categories"] == ["Shopping"]


def test_anomaly_explanation_includes_historical_reference_and_threshold():
    rows = [(date(2026, 1, i), "shop", "Shopping", -10) for i in range(1, 4)]
    rows.append((date(2026, 1, 4), "large shop", "Shopping", -1000))
    result = detect_unusual_spending(rows)
    assert len(result["flags"]) == 1
    flag = result["flags"][0]
    assert flag["historical_sample_size"] == 3
    assert flag["historical_median"] == 10
    assert flag["threshold_amount"] == 110
    assert "3 earlier same-category transactions" in flag["reason"]
    assert "not confirmed fraud" in flag["reason"]


def test_optimized_anomaly_results_match_reference_median_mad_method():
    generator = random.Random(20261031)
    rows = []
    for index in range(160):
        category = ("Food", "Travel", "Food", "Shopping")[index % 4]
        amount = -generator.choice((5, 10, 10, 12, 20, 35, 120, 400))
        rows.append((date(2026, 1, 1) + timedelta(days=index // 4), f"synthetic-{index}", category, amount))

    expected = _reference_anomaly_result(rows)

    assert detect_unusual_spending(rows) == expected


def _reference_anomaly_result(rows, minimum_history=3, threshold=3.5):
    transactions = []
    for txn_date, description, category, amount in rows:
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            continue
        if amount >= 0:
            continue
        transactions.append({
            "date": txn_date.isoformat(),
            "description": str(description or ""),
            "category": str(category or "Others"),
            "amount": abs(amount),
        })
    transactions.sort(key=lambda item: item["date"])
    flags = []
    histories_by_cat = {}
    assessed = set()
    for txn in transactions:
        cat = txn["category"]
        histories_by_cat[cat] = histories_by_cat.get(cat, 0) + 1
        history = [
            prior["amount"] for prior in transactions
            if prior["category"] == cat and prior["date"] < txn["date"]
        ]
        if len(history) < minimum_history:
            continue
        assessed.add(cat)
        center = median(history)
        mad = median([abs(value - center) for value in history])
        scale = 1.4826 * mad
        if scale == 0:
            threshold_amount = max(center * 2, center + 100)
            score = None
            unusual = txn["amount"] > threshold_amount
            threshold_reason = f"amount above {threshold_amount:.2f} (zero historical MAD rule)"
        else:
            threshold_amount = center + threshold * scale
            score = (txn["amount"] - center) / scale
            unusual = score >= threshold
            threshold_reason = f"robust deviation at least {threshold:.1f}"
        if unusual:
            flags.append({
                **txn,
                "possible_anomaly": True,
                "historical_sample_size": len(history),
                "historical_median": round(center, 2),
                "historical_mad": round(mad, 2),
                "threshold_amount": round(threshold_amount, 2),
                "robust_deviation": None if score is None else round(score, 2),
                "reason": (f"{txn['category']} amount {txn['amount']:.2f} exceeds the {threshold_reason}; "
                           f"reference: {len(history)} earlier same-category transactions, "
                           f"median {center:.2f}, MAD {mad:.2f}. This is a possible unusual expense, not confirmed fraud."),
            })
    assessed_sorted = sorted(assessed)
    insufficient_sorted = sorted(cat for cat in histories_by_cat if cat not in assessed)
    return {
        "flags": flags,
        "minimum_history": minimum_history,
        "label": "Possible unusual spending only; flags are not confirmed fraud.",
        "sparse_history_message": f"At least {minimum_history} earlier same-category transactions are required before a flag can be considered.",
        "category_history_counts": dict(sorted(histories_by_cat.items())),
        "assessed_categories": assessed_sorted,
        "insufficient_history_categories": insufficient_sorted,
        "assessment_complete": bool(assessed_sorted) and not insufficient_sorted,
    }


def test_evaluate_forecast_cli_requires_explicit_coverage_and_validates_intervals(tmp_path, capsys):
    import json
    import pytest

    from scripts import evaluate_forecast

    csv_file = tmp_path / "tx.csv"
    csv_file.write_text(
        "date,amount\n"
        "2026-01-10,-100\n"
        "2026-02-12,-200\n"
        "2026-03-15,-300\n",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as missing_exc:
        evaluate_forecast.main([str(csv_file)])
    assert missing_exc.value.code == 2
    assert "--coverage START:END" in capsys.readouterr().err

    for bad_interval in ("2026-01-01", "2026-02-01:2026-01-01", "2026-02-30:2026-03-01"):
        with pytest.raises(SystemExit) as bad_exc:
            evaluate_forecast.main([str(csv_file), "--coverage", bad_interval])
        assert bad_exc.value.code == 2

    # Full 3-month explicit coverage enables the forecast.
    evaluate_forecast.main([str(csv_file), "--coverage", "2026-01-01:2026-03-31"])
    complete_out = json.loads(capsys.readouterr().out)
    assert complete_out["available"] is True
    assert complete_out["history_months"] == 3
    assert complete_out["forecast_month"] == "2026-04"
    assert complete_out["forecast_amount"] == 200.0

    # Partial coverage must still withhold the forecast.
    evaluate_forecast.main([str(csv_file), "--coverage", "2026-01-01:2026-03-15"])
    partial_out = json.loads(capsys.readouterr().out)
    assert partial_out["available"] is False
    assert partial_out["forecast_amount"] is None
