"""Synthetic-only ARIMA research, isolated from production forecasts."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
from math import isfinite, sqrt
import warnings

import numpy as np

DATASET_SEED = 73921
PROFILE_COUNT = 20
OBSERVATIONS_PER_PROFILE = 60
INITIAL_TRAIN_MONTHS = 36
ARIMA_MINIMUM_HISTORY = 24
ARIMA_CANDIDATE_ORDERS = ((0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 0, 1))
METHODS = ("last_month_baseline", "three_month_moving_average", "arima")
METHOD_NAMES = {
    "last_month_baseline": "Last-month baseline",
    "three_month_moving_average": "Three-month moving average",
    "arima": "ARIMA",
}
def _load_arima_api():
    from statsmodels.tools.sm_exceptions import ConvergenceWarning
    from statsmodels.tsa.arima.model import ARIMA
    return ARIMA, ConvergenceWarning


_PROFILE_PATTERNS = (
    "stable", "stable", "stable",
    "gradual_upward_trend", "gradual_upward_trend", "gradual_upward_trend",
    "gradual_downward_trend", "gradual_downward_trend", "gradual_downward_trend",
    "seasonal", "seasonal", "seasonal",
    "high_variability", "high_variability",
    "occasional_spikes", "occasional_spikes",
    "irregular", "irregular",
    "low_intermittent", "low_intermittent",
)


def _month_at(index: int, start_year: int = 2018) -> str:
    return f"{start_year + index // 12:04d}-{index % 12 + 1:02d}"


def generate_synthetic_profiles(seed: int = DATASET_SEED) -> list[dict]:
    """Create 20 independent, reproducible profiles with regular monthly periods."""
    profiles = []
    for index, pattern in enumerate(_PROFILE_PATTERNS):
        rng = np.random.default_rng(np.random.SeedSequence([seed, index]))
        base = float(rng.uniform(650, 1900))
        time = np.arange(OBSERVATIONS_PER_PROFILE, dtype=float)
        if pattern == "stable":
            values = rng.normal(base, base * 0.06, OBSERVATIONS_PER_PROFILE)
        elif pattern == "gradual_upward_trend":
            slope = float(rng.uniform(5, 15))
            values = base + slope * time + rng.normal(0, base * 0.07, OBSERVATIONS_PER_PROFILE)
        elif pattern == "gradual_downward_trend":
            slope = float(rng.uniform(4, 12))
            values = base - slope * time + rng.normal(0, base * 0.07, OBSERVATIONS_PER_PROFILE)
        elif pattern == "seasonal":
            phase = float(rng.uniform(0, 2 * np.pi))
            amplitude = base * float(rng.uniform(0.18, 0.38))
            values = base + amplitude * np.sin(2 * np.pi * time / 12 + phase) + rng.normal(0, base * 0.06, OBSERVATIONS_PER_PROFILE)
        elif pattern == "high_variability":
            values = rng.lognormal(mean=np.log(base), sigma=0.58, size=OBSERVATIONS_PER_PROFILE)
        elif pattern == "occasional_spikes":
            values = rng.normal(base, base * 0.09, OBSERVATIONS_PER_PROFILE)
            spikes = rng.random(OBSERVATIONS_PER_PROFILE) < 0.08
            values[spikes] += base * rng.uniform(2.0, 4.0, int(spikes.sum()))
        elif pattern == "irregular":
            values = rng.gamma(shape=2.1, scale=base / 2.1, size=OBSERVATIONS_PER_PROFILE)
        else:  # low, intermittent expenditure
            active = rng.random(OBSERVATIONS_PER_PROFILE) < 0.32
            values = np.where(active, rng.uniform(35, 320, OBSERVATIONS_PER_PROFILE), 0.0)
        values = np.maximum(np.round(values, 2), 0.0).tolist()
        profiles.append({
            "profile_id": f"synthetic-profile-{index + 1:02d}",
            "pattern": pattern,
            "months": [_month_at(month) for month in range(OBSERVATIONS_PER_PROFILE)],
            "values": values,
        })
    return profiles


def forecast_arima(
    history,
    horizon: int = 1,
    candidate_orders=ARIMA_CANDIDATE_ORDERS,
    minimum_history: int = ARIMA_MINIMUM_HISTORY,
) -> dict:
    """Select an order by AIC using only ``history`` and return nonnegative forecasts."""
    if horizon not in (1, 2, 3):
        return {"available": False, "reason": "Forecast horizon must be one, two, or three months.", "predictions": [], "selected_order": None, "candidate_failures": [], "failed_fit_count": 0}
    try:
        values = np.asarray(list(history), dtype=float)
    except (TypeError, ValueError):
        values = np.asarray([], dtype=float)
    if values.ndim != 1 or not np.all(np.isfinite(values)) or np.any(values < 0):
        return {"available": False, "reason": "Training history must contain finite, nonnegative monthly expenses.", "predictions": [], "selected_order": None, "candidate_failures": [], "failed_fit_count": 0}
    if len(values) < minimum_history:
        return {
            "available": False,
            "reason": f"ARIMA needs at least {minimum_history} regular monthly observations; {len(values)} are available.",
            "predictions": [], "selected_order": None, "candidate_failures": [], "failed_fit_count": 0,
            "insufficient_history": True,
        }

    try:
        arima_class, convergence_warning_type = _load_arima_api()
    except ImportError:
        return {
            "available": False,
            "reason": "The statsmodels dependency is unavailable; ARIMA cannot be evaluated.",
            "predictions": [], "selected_order": None, "candidate_failures": [],
            "failed_fit_count": 0, "insufficient_history": False,
            "dependency_missing": True,
        }
    fitted_candidates = []
    failures = []
    for candidate in candidate_orders:
        order = tuple(int(value) for value in candidate)
        if len(order) != 3 or any(value < 0 for value in order):
            failures.append({"order": list(order), "reason": "InvalidCandidateOrder"})
            continue
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                fitted = arima_class(
                    values,
                    order=order,
                    enforce_stationarity=False,
                    enforce_invertibility=False,
                ).fit()
            converged = getattr(fitted, "mle_retvals", {}).get("converged", True)
            convergence_warning = any(issubclass(item.category, convergence_warning_type) for item in caught)
            if not converged or convergence_warning:
                raise RuntimeError("ConvergenceWarning")
            aic = float(fitted.aic)
            if not isfinite(aic):
                raise ValueError("InvalidAIC")
            raw = np.asarray(fitted.forecast(steps=horizon), dtype=float).reshape(-1)
            if len(raw) != horizon or not np.all(np.isfinite(raw)):
                raise ValueError("InvalidForecast")
            predictions = [round(max(0.0, float(value)), 2) for value in raw]
            clipped_count = sum(float(value) < 0 for value in raw)
            fitted_candidates.append((aic, order, predictions, [float(value) for value in raw], clipped_count))
        except Exception as exc:
            reason = "ConvergenceWarning" if str(exc) == "ConvergenceWarning" else type(exc).__name__
            failures.append({"order": list(order), "reason": reason})
    if not fitted_candidates:
        return {
            "available": False,
            "reason": "No candidate ARIMA order produced a converged, finite forecast.",
            "predictions": [], "selected_order": None,
            "candidate_failures": failures, "failed_fit_count": len(failures),
            "insufficient_history": False,
        }
    aic, order, predictions, raw_predictions, clipped_count = min(
        fitted_candidates, key=lambda item: (item[0], item[1])
    )
    return {
        "available": True,
        "reason": None,
        "selected_order": list(order),
        "aic": round(aic, 4),
        "predictions": predictions,
        "raw_predictions": [round(value, 4) for value in raw_predictions],
        "negative_forecasts_clipped": clipped_count,
        "candidate_failures": failures,
        "failed_fit_count": len(failures),
        "insufficient_history": False,
    }


def forecast_at_origin(history, method: str, horizon: int = 1) -> dict:
    """Forecast using a history prefix only; future actuals are not accepted here."""
    values = list(history)
    if not values:
        return {"available": False, "reason": "No historical monthly observations are available.", "predictions": []}
    if method == "last_month_baseline":
        prediction = float(values[-1])
        return {"available": True, "reason": None, "predictions": [prediction] * horizon, "selected_order": None}
    if method == "three_month_moving_average":
        if len(values) < 3:
            return {"available": False, "reason": "Three observations are required for the moving average.", "predictions": []}
        prediction = sum(float(value) for value in values[-3:]) / 3
        return {"available": True, "reason": None, "predictions": [prediction] * horizon, "selected_order": None}
    if method == "arima":
        return forecast_arima(values, horizon=horizon)
    return {"available": False, "reason": "Unknown forecasting method.", "predictions": []}


def _forecast_errors(actuals, predictions) -> dict:
    errors = [float(prediction) - float(actual) for actual, prediction in zip(actuals, predictions)]
    if not errors:
        return {"mae": None, "rmse": None, "count": 0}
    return {
        "mae": round(sum(abs(error) for error in errors) / len(errors), 4),
        "rmse": round(sqrt(sum(error * error for error in errors) / len(errors)), 4),
        "count": len(errors),
    }


def _evaluate_split(profiles: list[dict], start: int, end: int, forecast_function=forecast_at_origin) -> dict:
    rows = []
    candidate_failures = 0
    failed_origins = 0
    insufficient_origins = 0
    missing_dependency_origins = 0
    clipped_predictions = 0
    failure_reasons = Counter()
    selected_orders = Counter()
    for profile in profiles:
        for origin in range(start, end):
            history = profile["values"][:origin]
            horizon_results = {}
            if origin + 3 <= end:
                # A single 3-step fit supplies the first-step estimate too, so
                # both horizons share the same origin and fitted order.
                forecasts_3 = {
                    method: forecast_function(history, method, 3)
                    for method in METHODS
                }
                forecasts_1 = {
                    method: {
                        **result,
                        "predictions": result.get("predictions", [])[:1],
                    }
                    for method, result in forecasts_3.items()
                }
                horizon_results["1"] = {
                    "actuals": profile["values"][origin:origin + 1],
                    "forecasts": forecasts_1,
                }
                horizon_results["3"] = {
                    "actuals": profile["values"][origin:origin + 3],
                    "forecasts": forecasts_3,
                }
            else:
                forecasts_1 = {
                    method: forecast_function(history, method, 1)
                    for method in METHODS
                }
                horizon_results["1"] = {
                    "actuals": profile["values"][origin:origin + 1],
                    "forecasts": forecasts_1,
                }

            arima = (
                horizon_results.get("3", horizon_results["1"])["forecasts"]["arima"]
            )
            candidate_failures += arima.get("failed_fit_count", 0)
            clipped_predictions += arima.get("negative_forecasts_clipped", 0)
            if arima.get("insufficient_history"):
                insufficient_origins += 1
            if arima.get("dependency_missing"):
                missing_dependency_origins += 1
            for item in arima.get("candidate_failures", []):
                failure_reasons[item["reason"]] += 1
            if arima.get("available"):
                selected_orders[tuple(arima["selected_order"])] += 1
            else:
                failed_origins += 1
            rows.append({
                "profile_id": profile["profile_id"],
                "profile_type": profile["pattern"],
                "origin_index": origin,
                "origin_month": profile["months"][origin - 1],
                "history_months": len(history),
                "history_through": profile["months"][origin - 1],
                "horizon_results": {
                    key: {
                        "actuals": result["actuals"],
                        "target_months": profile["months"][origin:origin + int(key)],
                        "forecasts": {
                            method: result["forecasts"][method].get("predictions", [])
                            for method in METHODS
                        },
                        "available": {
                            method: bool(result["forecasts"][method].get("available"))
                            for method in METHODS
                        },
                    }
                    for key, result in horizon_results.items()
                },
                "arima_order": arima.get("selected_order"),
            })
    return {
        "rows": rows,
        "origins_attempted": len(profiles) * (end - start),
        "failed_arima_origins": failed_origins,
        "candidate_fit_failures": candidate_failures,
        "insufficient_history_origins": insufficient_origins,
        "dependency_missing_origins": missing_dependency_origins,
        "negative_prediction_clips": clipped_predictions,
        "failure_reasons": dict(failure_reasons),
        "selected_order_counts": {"-".join(map(str, order)): count for order, count in sorted(selected_orders.items())},
    }


def _summarize_horizon(rows: list[dict], horizon: int, non_overlapping: bool = False, start: int = 0) -> dict:
    horizon_key = str(horizon)
    horizon_rows = [row for row in rows if horizon_key in row["horizon_results"]]
    eligible = horizon_rows
    if non_overlapping:
        eligible = [row for row in eligible if (row["origin_index"] - start) % horizon == 0]
    common = [
        row for row in eligible
        if all(
            row["horizon_results"][horizon_key]["available"].get(method)
            and len(row["horizon_results"][horizon_key]["forecasts"].get(method, [])) >= horizon
            for method in METHODS
        )
    ]
    metrics_by_method = {}
    for method in METHODS:
        profile_metrics = []
        all_total_actuals = []
        all_total_forecasts = []
        step_actuals = [[] for _ in range(horizon)]
        step_forecasts = [[] for _ in range(horizon)]
        for profile_id in sorted({row["profile_id"] for row in common}):
            subset = [row for row in common if row["profile_id"] == profile_id]
            errors = []
            for row in subset:
                horizon_result = row["horizon_results"][horizon_key]
                actual = horizon_result["actuals"][:horizon]
                prediction = horizon_result["forecasts"][method][:horizon]
                actual_total = sum(actual)
                prediction_total = sum(prediction)
                all_total_actuals.append(actual_total)
                all_total_forecasts.append(prediction_total)
                errors.append(prediction_total - actual_total)
                for step in range(horizon):
                    step_actuals[step].append(actual[step])
                    step_forecasts[step].append(prediction[step])
            if errors:
                profile_metrics.append({
                    "profile_id": profile_id,
                    "profile_type": subset[0]["profile_type"],
                    "windows": len(errors),
                    "mae": sum(abs(error) for error in errors) / len(errors),
                    "rmse": sqrt(sum(error * error for error in errors) / len(errors)),
                })
        average_profile_mae = (
            sum(item["mae"] for item in profile_metrics) / len(profile_metrics) if profile_metrics else None
        )
        average_profile_rmse = (
            sum(item["rmse"] for item in profile_metrics) / len(profile_metrics) if profile_metrics else None
        )
        method_metrics = {
            "available": bool(common),
            "common_windows": len(common),
            "profiles_evaluated": len(profile_metrics),
            "average_per_profile_mae": round(average_profile_mae, 4) if average_profile_mae is not None else None,
            "average_per_profile_rmse": round(average_profile_rmse, 4) if average_profile_rmse is not None else None,
            "profile_metrics": [
                {**item, "mae": round(item["mae"], 4), "rmse": round(item["rmse"], 4)}
                for item in profile_metrics
            ],
        }
        if horizon == 3:
            method_metrics["monthly_step_metrics"] = [
                {"step": step + 1, **_forecast_errors(step_actuals[step], step_forecasts[step])}
                for step in range(horizon)
            ]
            method_metrics["three_month_total"] = _forecast_errors(all_total_actuals, all_total_forecasts)
        metrics_by_method[method] = method_metrics
    return {
        "available": bool(common),
        "horizon_months": horizon,
        "overlapping_windows": len(horizon_rows),
        "evaluation_windows": len(eligible),
        "common_windows_across_all_methods": len(common),
        "dropped_windows_due_to_arima_failure": len(eligible) - len(common),
        "method_metrics": metrics_by_method,
        "selection_rule": "Average per-profile MAE, then average per-profile RMSE; selection is performed on validation only.",
    }


def _select_method(validation_summary: dict) -> str | None:
    eligible = [
        (name, metrics)
        for name, metrics in validation_summary["method_metrics"].items()
        if metrics["available"] and metrics["average_per_profile_mae"] is not None
    ]
    if not eligible:
        return None
    return min(eligible, key=lambda pair: (
        pair[1]["average_per_profile_mae"],
        pair[1]["average_per_profile_rmse"],
        METHODS.index(pair[0]),
    ))[0]


def _profile_validation_winners(validation_summary: dict) -> list[dict]:
    per_method = validation_summary["method_metrics"]
    profile_ids = sorted({
        item["profile_id"]
        for metrics in per_method.values()
        for item in metrics["profile_metrics"]
    })
    winners = []
    for profile_id in profile_ids:
        candidates = []
        profile_type = None
        for method in METHODS:
            match = next((item for item in per_method[method]["profile_metrics"] if item["profile_id"] == profile_id), None)
            if match:
                profile_type = match["profile_type"]
                candidates.append((method, match))
        winner = min(candidates, key=lambda pair: (
            pair[1]["mae"], pair[1]["rmse"], METHODS.index(pair[0])
        ))[0] if candidates else None
        winners.append({"profile_id": profile_id, "profile_type": profile_type, "validation_winner": winner})
    return winners


def _horizon_report(validation_data: dict, test_data: dict, horizon: int, non_overlapping: bool = False) -> dict:
    validation = _summarize_horizon(
        validation_data["rows"], horizon, non_overlapping=non_overlapping, start=INITIAL_TRAIN_MONTHS
    )
    test_start = 48
    test = _summarize_horizon(test_data["rows"], horizon, non_overlapping=non_overlapping, start=test_start)
    selected = _select_method(validation)
    return {
        "horizon_months": horizon,
        "validation": validation,
        "test": test,
        "selected_method_by_validation": selected,
        "selected_method_test_metrics": test["method_metrics"].get(selected) if selected else None,
        "profile_level_validation_winners": _profile_validation_winners(validation),
    }


@lru_cache(maxsize=1)
def evaluate_synthetic_forecasting() -> dict:
    """Evaluate three methods on fixed, synthetic, chronological monthly profiles."""
    profiles = generate_synthetic_profiles()
    validation_data = _evaluate_split(profiles, 36, 48)
    test_data = _evaluate_split(profiles, 48, 60)
    validation_three_month_nonoverlap = _horizon_report(validation_data, test_data, 3, non_overlapping=True)
    validation_one_month = _horizon_report(validation_data, test_data, 1)
    validation_three_month = _horizon_report(validation_data, test_data, 3)
    profile_type_counts = dict(Counter(profile["pattern"] for profile in profiles))
    return {
        "data_origin": "Synthetic monthly expenditure profiles only; no user transactions or production database are read.",
        "dataset_seed": DATASET_SEED,
        "profile_count": len(profiles),
        "observations_per_profile": OBSERVATIONS_PER_PROFILE,
        "total_observations": len(profiles) * OBSERVATIONS_PER_PROFILE,
        "profile_type_counts": profile_type_counts,
        "profile_patterns": [
            "stable expenditure", "gradual upward trend", "gradual downward trend", "annual seasonality",
            "high variability", "occasional spikes", "irregular expenditure", "low/intermittent expenditure",
        ],
        "dataset_methodology": "Twenty profiles are generated independently using NumPy SeedSequence([fixed_seed, profile_index]); each has 60 regular monthly observations from 2018-01 through 2022-12. Values represent nonnegative expense totals in synthetic units.",
        "protocol": {
            "initial_training_months": INITIAL_TRAIN_MONTHS,
            "validation_period": {"first_month": profiles[0]["months"][36], "last_month": profiles[0]["months"][47], "months": 12},
            "final_test_period": {"first_month": profiles[0]["months"][48], "last_month": profiles[0]["months"][59], "months": 12},
            "validation_one_month_origins": 12,
            "validation_three_month_overlapping_origins": 10,
            "validation_three_month_non_overlapping_origins_per_profile": 4,
            "test_one_month_origins": 12,
            "test_three_month_overlapping_origins": 10,
            "test_three_month_non_overlapping_origins_per_profile": 4,
            "origin_rule": "At origin index t, each method receives exactly values[:t]. Targets begin at t; order selection uses only that history. Test outcomes never select the global method.",
        },
        "candidate_orders": [list(order) for order in ARIMA_CANDIDATE_ORDERS],
        "arima_order_selection": "For each origin, candidate (p,d,q) orders are compared by AIC fitted only to observations available before that origin. Lowest finite AIC wins; convergence and finite-value checks are mandatory.",
        "methods": {
            "last_month_baseline": "Repeat the latest observed month for each forecast step.",
            "three_month_moving_average": "Repeat the arithmetic mean of the latest three observed months for each future step.",
            "arima": "Refit each origin and select an order by training-history AIC; negative predictions are clipped to zero and the clip count is reported.",
        },
        "horizons": {
            "30_day": validation_one_month,
            "90_day": validation_three_month,
            "90_day_non_overlapping": validation_three_month_nonoverlap,
        },
        "fit_diagnostics": {
            "validation": {key: value for key, value in validation_data.items() if key != "rows"},
            "final_test": {key: value for key, value in test_data.items() if key != "rows"},
        },
        "limitations": (
            "These are preliminary synthetic-data comparisons, not estimates of performance on real users. Monthly histories are complete and regular by construction; real statement coverage cannot be inferred from a missing transaction month. "
            "Overlapping 90-day windows reuse target months, so non-overlapping 3-month metrics are also reported. ARIMA order selection and global method selection are restricted to historical/validation data, while final test metrics remain untouched until reporting. "
            "The production forecast remains the existing simple baseline comparison and is not changed by this research module."
        ),
    }
