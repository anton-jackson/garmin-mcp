from __future__ import annotations

import pytest

from garmin_mcp.tools import activities

from .conftest import FakeClient

SEARCH = "/activitylist-service/activities/search/activities"


def summary(i):
    return {"activityId": i, "activityName": f"a{i}", "activityType": {"typeKey": "running"},
            "startTimeLocal": "2026-12-06 09:38:08", "duration": 600.0, "calories": 500.0, "bmrCalories": 100.0}


@pytest.fixture
def register(capture, monkeypatch):
    def _register(route, zones=None):
        fake = FakeClient(route)
        monkeypatch.setattr(activities, "get_client", lambda: fake)
        calls = []

        def fake_zones(activity_id):
            calls.append(activity_id)
            return zones or {"hr": [], "power": []}
        monkeypatch.setattr(activities, "parse_time_in_zones", fake_zones)
        activities.register(capture)
        capture.fake, capture.zone_calls = fake, calls
        return capture
    return _register


def test_date_range_pages_through_every_activity(register):
    def route(path, params):
        assert path == SEARCH
        start = params["start"]
        return [summary(i) for i in range(start, min(start + params["limit"], 150))]
    t = register(route)
    out = t.tools["list_activities"]("2026-10-01", "2026-12-06", activity_type="running")["activities"]
    assert [a["activityId"] for a in out] == list(range(150))
    assert out[0] == {"activityId": 0, "activityName": "a0", "activityType": {"typeKey": "running"},
                      "startTimeLocal": "2026-12-06 09:38:08", "durationMin": 10.0, "activeCalories": 400.0}
    assert [p["start"] for _, p in t.fake.calls] == [0, 100]
    assert all(p["activityType"] == "running" and p["startDate"] == "2026-10-01" for _, p in t.fake.calls)


def test_without_dates_returns_newest_limit(register):
    t = register(lambda path, params: [summary(i) for i in range(params["limit"])])
    assert len(t.tools["list_activities"](limit=5)["activities"]) == 5
    assert t.fake.calls == [(SEARCH, {"start": 0, "limit": 5})]


HR_ZONES = [{"zoneNumber": n, "secsInZone": s, "zoneLowBoundary": b}
            for n, s, b in [(1, 300.0, 109), (2, 200.0, 132), (3, 100.0, 147), (4, 0.0, 153), (5, 0.0, 161)]]
DETAIL = {"activityTypeDTO": {"typeKey": "running"},
          "summaryDTO": {"duration": 700.0, "calories": 600.0, "bmrCalories": 100.0}}


def test_macros_use_fit_time_in_zone(register):
    t = register(lambda path, params: DETAIL, zones={"hr": HR_ZONES, "power": []})
    out = t.tools["estimate_activity_macros_burned"](123, [0.0, 0.1, 0.2, 0.5, 0.8, 1.0])
    # 100 s below Z1 (700 - 600); carb fraction = (300*.1 + 200*.2 + 100*.5) / 700
    carb = 500 * (30 + 40 + 50) / 700
    assert out == {"durationMin": 11.7, "activeCalories": 500.0, "carbKcal": round(carb, 1),
                   "carbG": round(carb / 4, 1), "fatKcal": round(500 - carb, 1), "fatG": round((500 - carb) / 9, 1)}
    assert t.fake.calls == [("/activity-service/activity/123", {})]


def test_macros_error_when_fit_has_no_hr_zones(register):
    t = register(lambda path, params: DETAIL, zones={"hr": [], "power": []})
    out = t.tools["estimate_activity_macros_burned"](123, [0.0, 0.1, 0.2, 0.5, 0.8, 1.0])
    assert "no HR time-in-zone" in out["error"]


def test_interval_path_skips_zones(register):
    t = register(lambda path, params: DETAIL)
    assert t.tools["estimate_activity_macros_burned"](123) == {"durationMin": 11.7, "activeCalories": 500.0}
    assert t.zone_calls == []


def test_get_activity_parses_zones_once_for_both(register):
    t = register(lambda path, params: DETAIL, zones={"hr": HR_ZONES, "power": []})
    out = t.tools["get_activity"](123, include=["hr_zones", "power_zones"])
    assert out == {"hr_zones": HR_ZONES, "power_zones": []}
    assert t.zone_calls == [123]


def test_submit_mfa_is_gone(register):
    t = register(lambda path, params: None)
    assert "submit_mfa" not in t.tools


def test_single_activity_is_still_wrapped(register):
    # A bare list makes MCP emit one content block per item, so a one-activity
    # result looked like a lone object to clients.
    t = register(lambda path, params: [summary(7)])
    out = t.tools["list_activities"](limit=1)
    assert list(out) == ["activities"] and len(out["activities"]) == 1
