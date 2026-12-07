from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from garmin_mcp import units
from garmin_mcp.fit import lap_to_dict


@pytest.mark.parametrize("name,value,unit,expected", [
    ("total_distance", 1609.344, "m", ("total_distance_mi", 1.0, "mi")),
    ("distance", 804.672, "m", ("distance_mi", 0.5, "mi")),
    ("altitude", 100.0, "m", ("altitude_ft", 328.1, "ft")),
    ("total_ascent", 30, "m", ("total_ascent_ft", 98.4, "ft")),
    ("enhanced_speed", 1.0, "m/s", ("enhanced_speed_mph", 2.24, "mph")),
    ("vertical_speed", 1.0, "m/s", ("vertical_speed_ft_per_min", 196.9, "ft/min")),
    ("temperature", 0, "C", ("temperature_f", 32.0, "°F")),
    ("avg_step_length", 1000.0, "mm", ("avg_step_length_ft", 3.28, "ft")),
    ("vertical_oscillation", 25.4, "mm", ("vertical_oscillation_in", 1.0, "in")),
    ("weight", 80, "kg", ("weight_lb", 176.4, "lb")),
    ("altitude", None, "m", ("altitude_ft", None, "ft")),
    ("hr_samples", (100.0, None), "m", ("hr_samples_ft", [328.1, None], "ft")),
    ("position_lat", 568552563, "semicircles", ("position_lat_deg", 47.655525, "degrees")),
    ("heart_rate", 150, "bpm", ("heart_rate", 150, "bpm")),
    ("total_timer_time", 480.0, "s", ("total_timer_time", 480.0, "s")),
    ("unknown_7", 3, None, ("unknown_7", 3, None)),
])
def test_fit_field_conversion(name, value, unit, expected):
    assert units.fit_field(name, value, unit) == expected


def test_pace_formatting():
    assert units.pace_per_mi(units.M_PER_MI / 480) == "8:00"
    assert units.pace_per_mi(units.M_PER_MI / 419.6) == "7:00"  # rounds up into the next minute
    assert units.pace_per_mi(0) is None and units.pace_per_mi(None) is None
    assert units.pace_min_per_mi(units.M_PER_MI / 450) == 7.5


def F(name, value, unit=None):
    return SimpleNamespace(name=name, value=value, units=unit)


START = datetime(2026, 12, 6, 17, 38, 8)
# A lap as Garmin wrote it for 2026-12-06's run: timestamp == activity start on
# every lap, all speed fields null.
LAP = [
    F("timestamp", START, "s"), F("start_time", START),
    F("total_elapsed_time", 503.037, "s"), F("total_timer_time", 480.0, "s"),
    F("total_distance", 1609.344, "m"), F("avg_speed", None, "m/s"), F("enhanced_avg_speed", None, "m/s"),
    F("total_ascent", 30, "m"), F("avg_temperature", 10, "C"), F("avg_heart_rate", 140, "bpm"),
]


def test_lap_end_time_is_derived_from_start_plus_elapsed():
    lap = lap_to_dict(LAP)
    assert lap["start_time"] == START
    assert lap["timestamp"] == datetime(2026, 12, 6, 17, 46, 31)


def test_lap_speed_pace_and_elevation_in_us_units():
    lap = lap_to_dict(LAP)
    assert lap["total_distance_mi"] == 1.0
    assert lap["avg_speed_mph"] == 7.5  # derived from distance / timer time
    assert lap["pace_per_mi"] == "8:00" and lap["pace_min_per_mi"] == 8.0
    assert lap["elevation_gain_ft"] == 98.4 and lap["elevation_loss_ft"] is None
    assert lap["avg_temperature_f"] == 50.0
    assert lap["avg_heart_rate"] == 140
    assert not any(k in lap for k in ("total_distance", "avg_speed", "total_ascent", "elevation_gain_m"))


def test_lap_with_device_speed_keeps_it():
    lap = lap_to_dict([*LAP[:5], F("enhanced_avg_speed", 4.0, "m/s")])
    assert lap["enhanced_avg_speed_mph"] == 8.95
    assert "avg_speed_mph" not in lap
    assert lap["pace_per_mi"] == "6:42"


def test_garmin_activity_json_is_converted_and_renamed():
    detail = {
        "activityName": "Seattle Running",
        "summaryDTO": {
            "distance": 16093.44, "elevationGain": 304.8, "averageSpeed": units.M_PER_MI / 480,
            "averageTemperature": 20, "strideLength": 121.92, "verticalOscillation": 2.54,
            "waterEstimated": 29.5735295625, "duration": 600.0, "averageHR": 150,
        },
        "splitSummaries": [{"distance": 1609.344, "maxSpeed": None}],
    }
    out = units.garmin_json(detail)
    assert out["activityName"] == "Seattle Running"
    assert out["summaryDTO"] == {
        "distanceMi": 10.0, "elevationGainFt": 1000.0, "averageSpeedMph": 7.5, "averagePacePerMi": "8:00",
        "averageTemperatureF": 68.0, "strideLengthFt": 4.0, "verticalOscillationIn": 1.0,
        "waterEstimatedFlOz": 1.0, "duration": 600.0, "averageHR": 150,
    }
    assert out["splitSummaries"] == [{"distanceMi": 1.0, "maxSpeedMph": None}]
