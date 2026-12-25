"""Focused tests for the isolated synthetic forecasting study."""
from __future__ import annotations

import math
from datetime import date
from pathlib import Path
import sys

import pytest

_RESEARCH_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _RESEARCH_DIR.parent
for _path in (str(_REPO_ROOT), str(_RESEARCH_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import forecasting_research as research


def _profile(values, profile_id="p1"):
    return {
        "profile_id": profile_id,
        "pattern": "synthetic",
        "months": [research._month_at(i) for i in range(len(values))],
        "values": list(values),
    }


def _fake_forecast(history, method, horizon):
    value = float(history[-1])
    if method == "three_month_moving_average":
        value = sum(history[-3:]) / 3
    elif method == "arima":
        value = sum(history[-4:]) / min(4, len(history))
    return {"available": True, "predictions": [value] * horizon,
            "selected_order": [1, 0, 0] if method == "arima" else None}


def test_synthetic_profiles_are_reproducible_regular_and_nonnegative():
    first = research.generate_synthetic_profiles()
    second = research.generate_synthetic_profiles()
    assert first == second
    assert len(first) == 20
    assert {len(profile["values"]) for profile in first} == {60}
    assert all(value >= 0 for profile in first for value in profile["values"])
    assert all(len(profile["months"]) == 60 for profile in first)
    assert len({tuple(profile["values"]) for profile in first}) == 20
    assert len({profile["pattern"] for profile in first}) == 8


def test_arima_insufficient_history_is_reported_without_loading_engine(monkeypatch):
    def fail_if_loaded():
        raise AssertionError("ARIMA engine should not load for short history")

    monkeypatch.setattr(research, "_load_arima_api", fail_if_loaded)
    result = research.forecast_arima([100.0] * 12)
    assert not result["available"]
    assert result["insufficient_history"] is True
    assert "at least 24" in result["reason"]


def test_arima_selects_lowest_aic_and_clips_negative_forecasts(monkeypatch):
    seen = []

    class FakeFit:
        mle_retvals = {"converged": True}

        def __init__(self, order):
            self.aic = {(0, 0, 0): 12.0, (1, 0, 0): 5.0}[order]
            self.order = order

        def forecast(self, steps):
            return [-10.0] * steps

    class FakeARIMA:
        def __init__(self, values, order, **kwargs):
            seen.append((tuple(values), order))
            self.order = order

        def fit(self):
            return FakeFit(self.order)

    class FakeWarning(Warning):
        pass

    monkeypatch.setattr(research, "_load_arima_api", lambda: (FakeARIMA, FakeWarning))
    history = list(range(30))
    result = research.forecast_arima(history, horizon=3, candidate_orders=((0, 0, 0), (1, 0, 0)))
    assert result["available"]
    assert result["selected_order"] == [1, 0, 0]
    assert result["predictions"] == [0.0, 0.0, 0.0]
    assert result["negative_forecasts_clipped"] == 3
    assert seen == [(tuple(history), (0, 0, 0)), (tuple(history), (1, 0, 0))]


def test_arima_reports_failed_candidate_and_invalid_output(monkeypatch):
    class FakeWarning(Warning):
        pass

    class FailedFit:
        aic = 1.0
        mle_retvals = {"converged": False}

        def forecast(self, steps):
            return [float("nan")] * steps

    class FakeARIMA:
        def __init__(self, *args, **kwargs):
            pass

        def fit(self):
            return FailedFit()

    monkeypatch.setattr(research, "_load_arima_api", lambda: (FakeARIMA, FakeWarning))
    result = research.forecast_arima([120.0] * 30, candidate_orders=((1, 0, 0),))
    assert not result["available"]
    assert result["failed_fit_count"] == 1
    assert result["candidate_failures"][0]["reason"] == "ConvergenceWarning"

    class InvalidAICFit:
        mle_retvals = {"converged": True}
        aic = float("nan")

        def forecast(self, steps):
            return [1.0] * steps

    class InvalidAICModel(FakeARIMA):
        def fit(self):
            return InvalidAICFit()

    monkeypatch.setattr(research, "_load_arima_api", lambda: (InvalidAICModel, FakeWarning))
    result = research.forecast_arima([120.0] * 30, candidate_orders=((1, 0, 0),))
    assert not result["available"]
    assert result["candidate_failures"][0]["reason"] == "ValueError"

    class InvalidForecastFit:
        mle_retvals = {"converged": True}
        aic = 1.0

        def forecast(self, steps):
            return [float("nan")] * steps

    class InvalidForecastModel(FakeARIMA):
        def fit(self):
            return InvalidForecastFit()

    monkeypatch.setattr(research, "_load_arima_api", lambda: (InvalidForecastModel, FakeWarning))
    result = research.forecast_arima([120.0] * 30, candidate_orders=((1, 0, 0),))
    assert not result["available"]
    assert result["candidate_failures"][0]["reason"] == "ValueError"


def test_simple_forecasts_support_one_and_three_month_horizons():
    history = [10.0, 20.0, 30.0]
    last = research.forecast_at_origin(history, "last_month_baseline", 3)
    mean = research.forecast_at_origin(history, "three_month_moving_average", 1)
    assert last["predictions"] == [30.0, 30.0, 30.0]
    assert mean["predictions"] == [20.0]
    assert not research.forecast_at_origin([], "last_month_baseline")["available"]


def test_mae_and_rmse_are_calculated_from_the_same_errors():
    metrics = research._forecast_errors([10, 20, 30], [20, 10, 50])
    assert metrics == {"mae": 13.3333, "rmse": 14.1421, "count": 3}
    assert research._forecast_errors([], []) == {"mae": None, "rmse": None, "count": 0}


def test_rolling_origins_evaluate_twelve_one_month_and_ten_complete_three_month_windows():
    profile = _profile([float(i + 1) for i in range(60)])
    result = research._evaluate_split([profile], 36, 48, _fake_forecast)
    assert len(result["rows"]) == 12
    one_month = research._summarize_horizon(result["rows"], 1, start=36)
    three_month = research._summarize_horizon(result["rows"], 3, start=36)
    assert one_month["overlapping_windows"] == 12
    assert three_month["overlapping_windows"] == 10
    assert one_month["common_windows_across_all_methods"] == 12
    assert three_month["common_windows_across_all_methods"] == 10
    assert three_month["method_metrics"]["arima"]["three_month_total"]["count"] == 10
    assert [item["count"] for item in three_month["method_metrics"]["arima"]["monthly_step_metrics"]] == [10, 10, 10]
    non_overlapping = research._summarize_horizon(result["rows"], 3, non_overlapping=True, start=36)
    assert non_overlapping["overlapping_windows"] == 10
    assert non_overlapping["evaluation_windows"] == 4


def test_rolling_origins_pass_only_history_prefix_and_ignore_future_targets():
    base_values = [float(value) for value in range(1, 61)]
    changed_values = base_values[:36] + [value + 10000 for value in base_values[36:]]
    calls = []

    def recording_forecast(history, method, horizon):
        calls.append((tuple(history), method, horizon))
        return _fake_forecast(history, method, horizon)

    original = research._evaluate_split([_profile(base_values)], 36, 48, recording_forecast)
    original_calls = calls[:]
    calls.clear()
    changed = research._evaluate_split([_profile(changed_values)], 36, 48, recording_forecast)
    changed_calls = calls[:]
    for call_group, values in ((original_calls, base_values), (changed_calls, changed_values)):
        cursor = 0
        for origin in range(36, 48):
            if origin + 3 <= 48:
                expected_horizons = [3, 3, 3]
            else:
                expected_horizons = [1, 1, 1]
            for method, horizon in zip(research.METHODS, expected_horizons):
                history, actual_method, actual_horizon = call_group[cursor]
                cursor += 1
                assert history == tuple(values[:origin])
                assert actual_method == method
                assert actual_horizon == horizon
        assert cursor == len(call_group)

    original_first = original["rows"][0]["horizon_results"]
    changed_first = changed["rows"][0]["horizon_results"]
    assert original_first["1"]["forecasts"] == changed_first["1"]["forecasts"]
    assert original_first["3"]["forecasts"] == changed_first["3"]["forecasts"]
    assert original_first["3"]["actuals"] != changed_first["3"]["actuals"]


def test_validation_selection_uses_average_per_profile_mae_then_rmse():
    summary = {
        "method_metrics": {
            "last_month_baseline": {"available": True, "average_per_profile_mae": 10.0, "average_per_profile_rmse": 12.0},
            "three_month_moving_average": {"available": True, "average_per_profile_mae": 9.0, "average_per_profile_rmse": 13.0},
            "arima": {"available": True, "average_per_profile_mae": 9.0, "average_per_profile_rmse": 11.0},
        }
    }
    assert research._select_method(summary) == "arima"
    summary["method_metrics"]["arima"]["average_per_profile_mae"] = 8.0
    assert research._select_method(summary) == "arima"


def test_arima_research_does_not_change_production_baseline_behavior():
    from analytics import monthly_spending_forecast

    rows = [(f"2024-0{month}-10", -100.0) for month in (1, 2, 3, 4)]
    coverage = [(date(2024, 1, 1), date(2024, 4, 30))]
    result = monthly_spending_forecast(
        rows,
        minimum_evaluation_periods=1,
        coverage_intervals=coverage,
    )
    assert result["available"]
    assert result["horizon_months"] == 1
    assert result["forecast_amount"] == 100.0
    assert "ARIMA" not in result["method"]


def test_actual_statsmodels_arima_fit_and_three_step_forecast_when_installed():
    pytest.importorskip("statsmodels")
    result = research.forecast_arima([100 + 3 * i + 10 * math.sin(i * math.pi / 6) for i in range(36)], horizon=3)
    assert result["available"]
    assert len(result["predictions"]) == 3
    assert all(math.isfinite(value) and value >= 0 for value in result["predictions"])


def test_full_research_contract_is_synthetic_and_reports_honest_availability():
    report = research.evaluate_synthetic_forecasting()
    assert report["data_origin"].startswith("Synthetic monthly")
    assert report["profile_count"] == 20
    assert report["observations_per_profile"] == 60
    assert report["protocol"]["validation_one_month_origins"] == 12
    assert report["protocol"]["validation_three_month_overlapping_origins"] == 10
    assert report["horizons"]["30_day"]["validation"]["overlapping_windows"] == 240
    assert report["horizons"]["90_day"]["validation"]["overlapping_windows"] == 200
    assert report["horizons"]["90_day_non_overlapping"]["validation"]["evaluation_windows"] == 80
    assert "test outcomes never select" in report["protocol"]["origin_rule"].lower()
    if report["fit_diagnostics"]["validation"]["dependency_missing_origins"]:
        assert report["horizons"]["30_day"]["selected_method_by_validation"] is None
        assert not report["horizons"]["30_day"]["validation"]["available"]

