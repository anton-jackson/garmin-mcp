from __future__ import annotations

from datetime import date, timedelta

import pytest

from garmin_mcp.garmin import GarminKeyError
from garmin_mcp.tools import daily

from .conftest import FakeClient

HRV = {
    "calendarDate": "2026-12-03", "weeklyAvg": 50, "lastNightAvg": 58, "lastNight5MinHigh": 128,
    "baseline": {"lowUpper": 31, "balancedLow": 33, "balancedUpper": 45, "markerValue": 0.9113922},
    "status": "UNBALANCED", "feedbackPhrase": "HRV_UNBALANCED_6", "createTimeStamp": "2026-12-03T14:55:27.354",
}
WEIGH_IN = {
    "samplePk": 1, "date": 1796542193000, "calendarDate": "2026-12-03", "weight": 84760.0,
    "bmi": 25.3, "bodyFat": 17.8, "bodyWater": 60.0, "boneMass": 5269, "muscleMass": 33549,
    "physiqueRating": None, "visceralFat": None, "metabolicAge": None, "sourceType": "INDEX_SCALE",
}


def route(path, params):
    if path == "/usersummary-service/v2/dailysummaries":
        return {"data": [
            {"calendarDate": "2026-12-03", "heartRate": {"minValue": 37, "maxValue": 122, "restingValue": 39},
             "calories": {"burnedResting": 2148, "burnedActive": 359, "burnedTotal": 2507}},
        ]}
    if path.startswith("/hrv-service/hrv/daily/"):
        return {"hrvSummaries": [HRV], "userProfilePk": 1}
    if path.startswith("/weight-service/weight/range/"):
        assert params == {"includeAll": "true"}
        return {"dailyWeightSummaries": [
            {"summaryDate": "2026-12-03", "numOfWeightEntries": 1, "latestWeight": WEIGH_IN, "allWeightMetrics": [WEIGH_IN]},
        ], "totalAverage": {}}
    raise AssertionError(path)


@pytest.fixture
def tools(capture, monkeypatch):
    fake = FakeClient(route)
    monkeypatch.setattr(daily, "get_client", lambda: fake)
    daily.register(capture)
    capture.fake = fake
    return capture


def test_daily_metrics_shape(tools):
    out = tools.tools["get_daily_metrics"]("2026-12-03", "2026-12-04")
    assert out["days"][0] == {
        "date": "2026-12-03",
        "rhr": 39,
        "hrv": HRV,
        "weight": {
            "weightLb": 186.9, "bmi": 25.3, "bodyFat": 17.8, "bodyWater": 60.0, "boneMassLb": 11.6,
            "muscleMassLb": 74.0, "physiqueRating": None, "visceralFat": None, "metabolicAge": None,
        },
    }
    assert out["days"][1] == {"date": "2026-12-04", "rhr": None, "hrv": None, "weight": None}
    # one request per metric, not one per day
    assert len(tools.fake.calls) == 3


def test_daily_calories_shape(tools):
    out = tools.tools["get_daily_calories"]("2026-12-03", "2026-12-04")
    assert out == {"days": [
        {"date": "2026-12-03", "calories": {"total": 2507, "active": 359, "resting": 2148}},
        {"date": "2026-12-04", "calories": None},
    ]}


def test_single_day_and_empty_range(tools):
    assert [d["date"] for d in tools.tools["get_daily_calories"]("2026-12-03")["days"]] == ["2026-12-03"]
    assert tools.tools["get_daily_metrics"]("2026-12-05", "2026-12-01") == {"days": []}


def test_long_ranges_are_fetched_in_28_day_windows(tools):
    tools.tools["get_daily_calories"]("2026-01-01", "2026-03-01")  # 60 days
    windows = [(p["startDate"], p["endDate"]) for _, p in tools.fake.calls]
    assert windows == [("2026-01-01", "2026-01-28"), ("2026-01-29", "2026-02-25"), ("2026-02-26", "2026-03-01")]
    for a, b in windows:
        assert (date.fromisoformat(b) - date.fromisoformat(a)) <= timedelta(days=27)


def test_several_weigh_ins_are_averaged():
    a = {**WEIGH_IN, "weight": 85000.0, "bodyFat": 18.0}
    b = {**WEIGH_IN, "weight": 85500.0, "bodyFat": None}
    out = daily._weight_day({"summaryDate": "2026-12-03", "latestWeight": b, "allWeightMetrics": [a, b]})
    assert out["weightLb"] == 187.9  # mean of 85000 g and 85500 g
    assert "weight" not in out
    assert out["bodyFat"] == 18.0  # only one non-null reading


def test_api_errors_become_tool_errors(capture, monkeypatch):
    def boom():
        raise GarminKeyError("key expired")
    monkeypatch.setattr(daily, "get_client", boom)
    daily.register(capture)
    assert capture.tools["get_daily_metrics"]("2026-12-03") == {"error": "key expired"}
