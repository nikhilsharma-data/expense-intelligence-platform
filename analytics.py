"""Deterministic forecasting and unusual-spending explanations."""
from __future__ import annotations

from bisect import bisect_right, insort
import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta
from math import isfinite, sqrt


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _month_bounds(year, month):
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _iter_months(start_month, end_month):
    year, month = start_month
    while (year, month) <= end_month:
        yield year, month
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1


def merge_coverage_intervals(intervals):
    """Return sorted, non-overlapping coverage intervals merging adjacent days."""
    parsed = []
    for item in intervals or ():
        if not item or len(item) < 2:
            continue
        start = _as_date(item[0])
        end = _as_date(item[1])
        if start is None or end is None or end < start:
            continue
        parsed.append((start, end))
    if not parsed:
        return []
    parsed.sort()
    merged = [parsed[0]]
    for start, end in parsed[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + timedelta(days=1):
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _month_coverage_detail(year, month, merged_intervals):
    month_start, month_end = _month_bounds(year, month)
    days_in_month = (month_end - month_start).days + 1
    covered_ranges = []
    covered_days = 0
    for start, end in merged_intervals:
        if end < month_start or start > month_end:
            continue
        clipped_start = max(start, month_start)
        clipped_end = min(end, month_end)
        covered_ranges.append((clipped_start, clipped_end))
        covered_days += (clipped_end - clipped_start).days + 1

    missing_ranges = []
    cursor = month_start
    for start, end in covered_ranges:
        if cursor < start:
            missing_ranges.append((cursor, start - timedelta(days=1)))
        cursor = max(cursor, end + timedelta(days=1))
    if cursor <= month_end:
        missing_ranges.append((cursor, month_end))

    if covered_days == days_in_month:
        status = "complete"
    elif covered_days > 0:
        status = "partial"
    else:
        status = "uncovered"

    return {
        "month": f"{year:04d}-{month:02d}",
        "status": status,
        "covered_days": covered_days,
        "days_in_month": days_in_month,
        "covered_ranges": [
            {"start": start.isoformat(), "end": end.isoformat()}
            for start, end in covered_ranges
        ],
        "missing_ranges": [
            {"start": start.isoformat(), "end": end.isoformat()}
            for start, end in missing_ranges
        ],
    }


def _next_month_tuple(year, month):
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _trailing_consecutive_complete_months(complete_month_keys):
    """Return the latest consecutive run of complete (year, month) tuples."""
    if not complete_month_keys:
        return []
    ordered = sorted(set(complete_month_keys))
    run = [ordered[-1]]
    for prev_key in reversed(ordered[:-1]):
        if _next_month_tuple(*prev_key) == run[-1]:
            run.append(prev_key)
        else:
            break
    run.reverse()
    return run


def summarize_statement_coverage(coverage_intervals=None, transaction_dates=()):
    """Classify calendar months as complete, partial, or uncovered.

    Coverage is derived solely from explicit ``coverage_intervals``. Transaction
    dates never imply coverage; they only ensure months containing imported data
    appear honestly as ``uncovered`` (or ``partial``) until covered.
    """
    raw_valid_count = 0
    for item in coverage_intervals or ():
        if not item or len(item) < 2:
            continue
        start = _as_date(item[0])
        end = _as_date(item[1])
        if start is not None and end is not None and end >= start:
            raw_valid_count += 1

    merged = merge_coverage_intervals(coverage_intervals)
    tx_dates = [parsed for value in (transaction_dates or ()) if (parsed := _as_date(value)) is not None]
    span_dates = []
    for start, end in merged:
        span_dates.extend((start, end))
    span_dates.extend(tx_dates)

    if not span_dates:
        return {
            "has_coverage": False,
            "intervals": [],
            "raw_interval_count": 0,
            "complete_months": [],
            "partial_months": [],
            "uncovered_months": [],
            "trailing_consecutive_complete_months": [],
            "months": [],
        }

    first_date = min(span_dates)
    last_date = max(span_dates)
    months = []
    complete_keys = []
    complete_months = []
    partial_months = []
    uncovered_months = []
    for year, month in _iter_months((first_date.year, first_date.month), (last_date.year, last_date.month)):
        detail = _month_coverage_detail(year, month, merged)
        months.append(detail)
        if detail["status"] == "complete":
            complete_keys.append((year, month))
            complete_months.append(detail["month"])
        elif detail["status"] == "partial":
            partial_months.append(detail["month"])
        else:
            uncovered_months.append(detail["month"])

    trailing_keys = _trailing_consecutive_complete_months(complete_keys)
    return {
        "has_coverage": bool(merged),
        "intervals": [
            {"period_start": start.isoformat(), "period_end": end.isoformat()}
            for start, end in merged
        ],
        "raw_interval_count": raw_valid_count,
        "complete_months": complete_months,
        "partial_months": partial_months,
        "uncovered_months": uncovered_months,
        "trailing_consecutive_complete_months": [
            f"{year:04d}-{month:02d}" for year, month in trailing_keys
        ],
        "months": months,
    }


def _monthly_expense_totals(rows):
    totals = defaultdict(float)
    transaction_counts = defaultdict(int)
    observed_dates = []
    for txn_date, amount in rows:
        txn_date = _as_date(txn_date)
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            continue
        if txn_date is None or not isfinite(amount) or amount >= 0:
            continue
        key = (txn_date.year, txn_date.month)
        totals[key] += abs(amount)
        transaction_counts[key] += 1
        observed_dates.append(txn_date)
    return totals, transaction_counts, observed_dates


def evaluate_monthly_forecast(months, values, window=3, minimum_periods=2):
    """Compare rolling means to the last-month baseline at chronological origins.

    Each target month is predicted using earlier observed calendar months only.
    Missing calendar months must already be represented as zero in ``values``.
    Metrics are withheld until there are at least ``minimum_periods`` holdouts.
    """
    predictions = []
    baseline_predictions = []
    actuals = []
    splits = []
    for target_index in range(2, len(values)):
        train_start = max(0, target_index - window)
        train_values = values[train_start:target_index]
        if not train_values:
            continue
        predicted = sum(train_values) / len(train_values)
        baseline = values[target_index - 1]
        actual = values[target_index]
        predictions.append(predicted)
        baseline_predictions.append(baseline)
        actuals.append(actual)
        splits.append({
            "train_through": months[target_index - 1],
            "test_month": months[target_index],
            "forecast": round(predicted, 2),
            "baseline_forecast": round(baseline, 2),
            "actual": round(actual, 2),
        })

    result = {
        "available": len(actuals) >= minimum_periods,
        "periods": len(actuals),
        "minimum_periods": minimum_periods,
        "method": "Chronological expanding-origin evaluation; each target uses earlier months only.",
        "splits": splits,
        "mae": None,
        "rmse": None,
        "baseline_mae": None,
        "baseline_rmse": None,
        "reason": None,
    }
    if not result["available"]:
        result["reason"] = (
            f"At least {minimum_periods} held-out months are required to report metrics; "
            f"{len(actuals)} available."
        )
        return result

    def errors(predicted):
        residuals = [actual - estimate for actual, estimate in zip(actuals, predicted)]
        mae = sum(abs(value) for value in residuals) / len(residuals)
        rmse = sqrt(sum(value * value for value in residuals) / len(residuals))
        return round(mae, 2), round(rmse, 2)

    result["mae"], result["rmse"] = errors(predictions)
    result["baseline_mae"], result["baseline_rmse"] = errors(baseline_predictions)
    return result


def monthly_spending_forecast(
    rows,
    minimum_history=3,
    window=3,
    minimum_evaluation_periods=2,
    *,
    coverage_intervals=None,
):
    """Forecast next month's expense total from consecutive complete covered months.

    Amounts follow the app's signed convention: expenses are negative. Missing
    or uncovered calendar months are never treated as zero spending, and
    coverage is never inferred from transaction dates. A transaction-free month
    counts as zero spending only when confirmed statement coverage covers the
    entire calendar month.
    """
    totals, transaction_counts, observed_dates = _monthly_expense_totals(rows)
    coverage = summarize_statement_coverage(coverage_intervals, observed_dates)
    history = []
    for item in coverage["months"]:
        year, month = map(int, item["month"].split("-"))
        key = (year, month)
        tx_count = transaction_counts.get(key, 0)
        status = item["status"]
        if status == "complete":
            total_value = round(totals.get(key, 0.0), 2)
        elif tx_count > 0:
            total_value = round(totals.get(key, 0.0), 2)
        else:
            # Missing coverage with no imported rows is unknown, never zero.
            total_value = None
        history.append({
            "month": item["month"],
            "total": total_value,
            "transactions": tx_count,
            "coverage_status": status,
        })

    trailing_months = coverage["trailing_consecutive_complete_months"]
    complete_values = []
    complete_tx_count = 0
    for month_label in trailing_months:
        year, month = map(int, month_label.split("-"))
        key = (year, month)
        complete_values.append(totals.get(key, 0.0))
        complete_tx_count += transaction_counts.get(key, 0)

    excluded_months = [
        item["month"] for item in coverage["months"]
        if item["status"] in {"partial", "uncovered"}
    ]
    evaluation = evaluate_monthly_forecast(
        trailing_months,
        complete_values,
        window=window,
        minimum_periods=minimum_evaluation_periods,
    )
    base = {
        "horizon_months": 1,
        "history_months": len(trailing_months),
        "history_transactions": complete_tx_count,
        "total_imported_expense_transactions": sum(transaction_counts.values()),
        "historical_actuals": history,
        "coverage": coverage,
        "excluded_months": excluded_months,
        "currency": "Unknown; amounts are shown in imported units.",
        "evaluation": evaluation,
    }
    if not coverage["has_coverage"]:
        base.update({
            "available": False,
            "reason": (
                f"Statement coverage must be confirmed for at least {minimum_history} "
                "consecutive complete calendar months before forecasting is enabled. "
                "Coverage is never inferred from transaction dates."
            ),
            "method": (
                f"A one-month forecast uses the arithmetic mean of up to the latest "
                f"{window} consecutive complete calendar months."
            ),
            "forecast_month": None,
            "forecast_amount": None,
            "baseline_amount": None,
        })
        return base

    if len(trailing_months) < minimum_history:
        gap_notes = []
        if coverage["partial_months"]:
            gap_notes.append(f"partial: {', '.join(coverage['partial_months'])}")
        if coverage["uncovered_months"]:
            gap_notes.append(f"uncovered: {', '.join(coverage['uncovered_months'])}")
        gap_suffix = f" Incomplete/missing months ({'; '.join(gap_notes)}) are excluded and never treated as zero." if gap_notes else ""
        base.update({
            "available": False,
            "reason": (
                f"A forecast needs at least {minimum_history} consecutive complete calendar "
                f"months of confirmed statement coverage; {len(trailing_months)} available.{gap_suffix}"
            ),
            "method": (
                f"A one-month forecast uses the arithmetic mean of up to the latest "
                f"{window} consecutive complete calendar months."
            ),
            "forecast_month": None,
            "forecast_amount": None,
            "baseline_amount": None,
        })
        return base

    recent = complete_values[-window:]
    last_year, last_month = map(int, trailing_months[-1].split("-"))
    next_year, next_month_num = _next_month_tuple(last_year, last_month)
    next_month = f"{next_year:04d}-{next_month_num:02d}"
    exclusion_note = (
        f" Partial or uncovered month(s) excluded from the calculation: {', '.join(excluded_months)}."
        if excluded_months
        else ""
    )
    base.update({
        "available": True,
        "reason": None,
        "forecast_month": next_month,
        "forecast_amount": round(sum(recent) / len(recent), 2),
        "baseline_amount": round(complete_values[-1], 2),
        "method": (
            f"One month ahead: arithmetic mean of the latest {len(recent)} consecutive "
            "complete calendar months of confirmed statement coverage (transaction-free "
            "covered months count as zero). The baseline uses the latest complete month."
            f"{exclusion_note}"
        ),
        "limitations": "Small-sample historical estimate. It has no confidence interval or accuracy guarantee.",
    })
    return base


def _median_sorted(values):
    middle = len(values) // 2
    if len(values) % 2:
        return values[middle]
    return (values[middle - 1] + values[middle]) / 2


def _median_absolute_deviation_sorted(values, center):
    """Select the median of absolute deviations from two sorted value halves."""
    left_count = bisect_right(values, center)
    left_length = left_count
    right_length = len(values) - left_count

    def left_distance(index):
        return center - values[left_count - index - 1]

    def right_distance(index):
        return values[left_count + index] - center

    def kth_distance(k):
        # Find the (k+1)-sized partition of the two ascending distance lists.
        target_size = k + 1
        low = max(0, target_size - right_length)
        high = min(target_size, left_length)
        while low <= high:
            left_size = (low + high) // 2
            right_size = target_size - left_size
            if (
                left_size > 0
                and right_size < right_length
                and left_distance(left_size - 1) > right_distance(right_size)
            ):
                high = left_size - 1
            elif (
                right_size > 0
                and left_size < left_length
                and right_distance(right_size - 1) > left_distance(left_size)
            ):
                low = left_size + 1
            else:
                if left_size == 0:
                    return right_distance(right_size - 1)
                if right_size == 0:
                    return left_distance(left_size - 1)
                return max(
                    left_distance(left_size - 1),
                    right_distance(right_size - 1),
                )
        raise RuntimeError("Could not select historical deviation")

    middle = len(values) // 2
    if len(values) % 2:
        return kth_distance(middle)
    return (kth_distance(middle - 1) + kth_distance(middle)) / 2


def detect_unusual_spending(rows, minimum_history=3, threshold=3.5):
    """Flag unusually high transaction amounts against earlier same-category data."""
    transactions = []
    for txn_date, description, category, amount in rows:
        txn_date = _as_date(txn_date)
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            continue
        if txn_date is None or not isfinite(amount) or amount >= 0:
            continue
        transactions.append({
            "date": txn_date.isoformat(),
            "description": str(description or ""),
            "category": str(category or "Others"),
            "amount": abs(amount),
        })
    transactions.sort(key=lambda item: item["date"])

    flags = []
    histories = defaultdict(list)
    assessed_set = set()
    pending = []
    active_date = None

    def add_pending_to_history():
        for category, amount in pending:
            insort(histories[category], amount)
        pending.clear()

    for txn in transactions:
        if active_date is not None and txn["date"] != active_date:
            add_pending_to_history()
        active_date = txn["date"]
        history = histories[txn["category"]]
        if len(history) < minimum_history:
            pending.append((txn["category"], txn["amount"]))
            continue
        assessed_set.add(txn["category"])

        center = _median_sorted(history)
        mad = _median_absolute_deviation_sorted(history, center)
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
        pending.append((txn["category"], txn["amount"]))

    add_pending_to_history()
    category_history_counts = {
        category: len(values)
        for category, values in sorted(histories.items())
    }
    # A category needs strictly more than minimum_history transactions for at
    # least one transaction to be evaluated against minimum_history earlier rows
    # (same-day rows do not enter history until the next date).
    assessed_categories = sorted(
        category
        for category in histories
        if category in assessed_set
    )
    insufficient_history_categories = sorted(
        category
        for category in histories
        if category not in assessed_set
    )
    return {
        "flags": flags,
        "minimum_history": minimum_history,
        "label": "Possible unusual spending only; flags are not confirmed fraud.",
        "sparse_history_message": f"At least {minimum_history} earlier same-category transactions are required before a flag can be considered.",
        "category_history_counts": category_history_counts,
        "assessed_categories": assessed_categories,
        "insufficient_history_categories": insufficient_history_categories,
        "assessment_complete": bool(assessed_categories) and not insufficient_history_categories,
    }
