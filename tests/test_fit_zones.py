"""Fixtures are real session-level FIT time_in_zone (msg 216) field values; the expected
outputs are what Garmin's hrTimeInZones/powerTimeInZones endpoints returned for the
same activities."""
from __future__ import annotations

from garmin_mcp.fit import zones_from_time_in_zone

HR_T, HR_B, PWR_T, PWR_B = 2, 6, 5, 9

RUN_SESSION = {
    0: 18, 1: 0,
    2: (594581, 4347700, 368006, 0, 0, 0, 0),
    5: (None,) * 8,
    6: (109, 132, 147, 153, 161, 175),
    9: (None,) * 8,
}
RIDE_SESSION = {
    0: 18, 1: 0,
    2: (962998, 7620036, 2844000, 1561999, 1006000, 81999, 0),
    5: (0, 5768982, 3368016, 1947995, 1509012, 893992, 487007, 102997, 0, 0),
    6: (90, 115, 126, 134, 143, 174),
    9: (0, 159, 216, 259, 303, 346, 432, 4000, None, None),
}


def z(n, secs, low):
    return {"zoneNumber": n, "secsInZone": secs, "zoneLowBoundary": low}


def test_hr_zones_match_garmin():
    assert zones_from_time_in_zone([RUN_SESSION], HR_T, HR_B) == [
        z(1, 4347.7, 109), z(2, 368.006, 132), z(3, 0.0, 147), z(4, 0.0, 153), z(5, 0.0, 161),
    ]


def test_seven_power_zones_match_garmin():
    assert zones_from_time_in_zone([RIDE_SESSION], PWR_T, PWR_B) == [
        z(1, 5768.982, 0), z(2, 3368.016, 159), z(3, 1947.995, 216), z(4, 1509.012, 259),
        z(5, 893.992, 303), z(6, 487.007, 346), z(7, 102.997, 432),
    ]


def test_no_power_zones_is_empty_like_garmin():
    assert zones_from_time_in_zone([RUN_SESSION], PWR_T, PWR_B) == []
    assert zones_from_time_in_zone([], HR_T, HR_B) == []


def test_lap_level_messages_are_ignored():
    lap = {**RIDE_SESSION, 0: 19}
    assert zones_from_time_in_zone([lap, RUN_SESSION], HR_T, HR_B)[0] == z(1, 4347.7, 109)


def test_multiple_sessions_are_summed():
    zones = zones_from_time_in_zone([RUN_SESSION, RUN_SESSION], HR_T, HR_B)
    assert zones[0] == z(1, 8695.4, 109)
    assert zones[1] == z(2, 736.012, 132)
