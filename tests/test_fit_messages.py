from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from garmin_mcp.fit import _record_to_dict, downsample_step, lap_to_dict
from garmin_mcp.format import clean_float, normalize

START = datetime(2026, 12, 3, 19, 15, 32)


def F(name, value, unit=None):
    return SimpleNamespace(name=name, value=value, units=unit)


def test_strength_set_end_time_uses_duration():
    # Garmin stamps every set with the activity start; start_time + duration is the real end.
    msg = [F("timestamp", START, "s"), F("start_time", datetime(2026, 12, 3, 19, 18, 44)),
           F("duration", 28.839, "s"), F("repetitions", 6), F("set_type", "active")]
    assert _record_to_dict(msg)["timestamp"] == datetime(2026, 12, 3, 19, 19, 13)


def test_session_end_time_uses_elapsed():
    msg = [F("timestamp", START, "s"), F("start_time", START), F("total_elapsed_time", 600.4, "s")]
    assert _record_to_dict(msg)["timestamp"] == datetime(2026, 12, 3, 19, 25, 32)


def test_messages_without_start_time_keep_their_timestamp():
    msg = [F("timestamp", START, "s"), F("heart_rate", 120, "bpm")]
    assert _record_to_dict(msg)["timestamp"] == START


def test_compact_drops_nulls_and_unknown_fields_but_full_dump_keeps_them():
    msg = [F("timestamp", START, "s"), F("heart_rate", 120, "bpm"), F("power", None, "watts"),
           F("category_subtype", (None, None)), F("unknown_143", 66), F("position_lat", 568552563, "semicircles")]
    assert _record_to_dict(msg, compact=True) == {"timestamp": START, "heart_rate": 120, "position_lat_deg": 47.655525}
    assert set(_record_to_dict(msg)) == {"timestamp", "heart_rate", "power", "category_subtype", "unknown_143", "position_lat_deg"}


def test_lap_keeps_core_and_elevation_keys_even_when_null():
    lap = lap_to_dict([F("timestamp", START, "s"), F("start_time", START), F("total_elapsed_time", 60.0, "s"),
                       F("total_timer_time", None, "s"), F("total_distance", None, "m"), F("avg_power", None, "watts")])
    assert lap == {"timestamp": datetime(2026, 12, 3, 19, 16, 32), "start_time": START, "total_elapsed_time": 60.0,
                   "total_timer_time": None, "total_distance_mi": None, "elevation_gain_ft": None, "elevation_loss_ft": None}


def test_downsample_step_caps_points():
    assert downsample_step(1760, 10, 300) == 10      # 176 points: under the cap
    assert downsample_step(14098, 10, 300) == 47     # 4-hour ride: widened to 300 points
    assert -(-14098 // 47) <= 300
    assert downsample_step(500, 1, None) == 1        # full-resolution records: uncapped
    assert downsample_step(10, 0, 300) == 1


def test_float32_noise_is_cleaned_but_real_doubles_kept():
    assert clean_float(0.10000000149011612) == 0.1
    assert clean_float(25.600000381469727) == 25.6
    assert clean_float(210.89999389648438) == 210.9
    assert clean_float(37.020038925111294) == 37.020038925111294  # GPS double
    assert clean_float(503.037) == 503.037                         # computed double
    assert clean_float(1796542193000.0) == 1796542193000.0         # epoch ms
    assert normalize({"a": [0.10000000149011612, (1, 2)]}) == {"a": [0.1, [1, 2]]}


def test_empty_duplicate_field_does_not_clobber_the_value():
    # fitparse yields lap enhanced_avg_speed twice: the device value, then an empty native field.
    msg = [F("timestamp", START, "s"), F("start_time", START), F("total_elapsed_time", 503.0, "s"),
           F("total_timer_time", 480.0, "s"), F("total_distance", 1609.344, "m"),
           F("enhanced_avg_speed", 3.228, "m/s"), F("enhanced_avg_speed", None, "m/s")]
    assert _record_to_dict(msg)["enhanced_avg_speed_mph"] == 7.22
    lap = lap_to_dict(msg)
    assert lap["enhanced_avg_speed_mph"] == 7.22 and "avg_speed_mph" not in lap  # device speed, not derived
    assert lap["pace_per_mi"] == "8:19"
