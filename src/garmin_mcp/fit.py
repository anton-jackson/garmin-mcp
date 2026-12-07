"""Download and parse .FIT files for a Garmin activity.

FIT values are SI; every dict returned here is converted to US units with
unit-suffixed field names (see units.py).
"""
from __future__ import annotations

import io
import zipfile
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any

from fitparse import FitFile

from . import units
from .garmin import GarminAPIError, get_client


def _download_fit_bytes(activity_id: int | str) -> bytes:
    return _cached_fit_bytes(int(activity_id))


# One get_activity call can parse the same file several times (laps, records, zones,
# raw messages), and the Personal API's rate limit is undocumented — so keep the last
# few original files in memory rather than re-downloading them.
@lru_cache(maxsize=8)
def _cached_fit_bytes(activity_id: int) -> bytes:
    raw = get_client().get_bytes(f"/download-service/files/activity/{activity_id}")
    # Garmin returns a zip containing the original .FIT.
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        fit_name = next((n for n in zf.namelist() if n.lower().endswith(".fit")), None)
        if fit_name is None:
            raise GarminAPIError(f"activity {activity_id}'s original file is not a .FIT ({zf.namelist()})")
        return zf.read(fit_name)


def _record_to_dict(msg) -> dict[str, Any]:
    """One FIT message as a dict, converted to US units (unit-suffixed names)."""
    out = {}
    for f in msg:
        name, value, _ = units.fit_field(f.name, f.value, f.units)
        out[name] = value
    return out


def parse_schema(activity_id: int | str) -> dict[str, Any]:
    """Return message types + field names + units, no data."""
    fit = FitFile(_download_fit_bytes(activity_id))
    schema: dict[str, dict[str, dict]] = {}
    for msg in fit.get_messages():
        mtype = msg.name
        if mtype not in schema:
            schema[mtype] = {}
        for f in msg:
            name, _, unit = units.fit_field(f.name, None, f.units)
            if name not in schema[mtype]:
                schema[mtype][name] = {"units": unit}
    return {"messages": schema}


def parse_records(activity_id: int | str, every: int = 1) -> list[dict[str, Any]]:
    fit = FitFile(_download_fit_bytes(activity_id))
    out = []
    for i, msg in enumerate(fit.get_messages("record")):
        if i % every != 0:
            continue
        out.append(_record_to_dict(msg))
    return out


def _lap_end_time(raw: dict[str, Any], lap: dict[str, Any]) -> None:
    """Make `timestamp` the lap's end time: start_time + total_elapsed_time.

    FIT defines a lap's timestamp as its end, but some Garmin files stamp every
    lap (and the session) with the activity start, so each lap would show the
    same time. start_time and total_elapsed_time are reliable in those files, so
    derive the end from them.
    """
    start, elapsed = raw.get("start_time"), raw.get("total_elapsed_time")
    if isinstance(start, datetime) and isinstance(elapsed, (int, float)):
        lap["timestamp"] = start + timedelta(seconds=round(elapsed))


def _lap_speed_and_pace(raw: dict[str, Any], lap: dict[str, Any]) -> None:
    """Always give a lap its average speed (mph) and pace per mile.

    Some re-encoded Garmin downloads leave every speed field null on the lap
    message (avg_speed, max_speed, and even the enhanced_* variants) while still
    carrying total_distance and total_timer_time; derive speed from those so
    callers never have to compute it themselves.
    """
    mps = raw.get("enhanced_avg_speed") or raw.get("avg_speed")
    if not mps:
        dist = raw.get("total_distance")
        secs = raw.get("total_timer_time") or raw.get("total_elapsed_time")
        if not dist or not secs:
            return
        mps = dist / secs
        lap["avg_speed_mph"] = units.mps_to_mph(mps)
    lap["pace_min_per_mi"] = units.pace_min_per_mi(mps)
    lap["pace_per_mi"] = units.pace_per_mi(mps)


def _lap_elevation(raw: dict[str, Any], lap: dict[str, Any]) -> None:
    """Surface Garmin's own per-lap ascent/descent (feet) under stable, always-present keys.

    total_ascent/total_descent come off the device's barometric altimeter and are
    already spike-filtered by Garmin, so they're passed through untouched — never
    recomputed from the record stream, whose altitudes carry spikes the device
    already rejected. A lap with no altitude source at all (treadmill, indoor) omits
    the FIT fields entirely; emit null there so the key is still present and callers
    can tell "no altimeter data" from a genuinely flat 0.
    """
    lap["elevation_gain_ft"] = units.m_to_ft(raw.get("total_ascent"))
    lap["elevation_loss_ft"] = units.m_to_ft(raw.get("total_descent"))


def lap_to_dict(msg) -> dict[str, Any]:
    raw = {f.name: f.value for f in msg}  # SI values, for the derived fields
    lap = _record_to_dict(msg)
    _lap_end_time(raw, lap)
    _lap_speed_and_pace(raw, lap)
    _lap_elevation(raw, lap)
    return lap


def parse_laps(activity_id: int | str) -> list[dict[str, Any]]:
    fit = FitFile(_download_fit_bytes(activity_id))
    return [lap_to_dict(m) for m in fit.get_messages("lap")]


def parse_messages(activity_id: int | str, message_type: str, every: int = 1) -> list[dict[str, Any]]:
    """Dump any FIT message type, including ones fitparse can't name (e.g. "unknown_216")."""
    fit = FitFile(_download_fit_bytes(activity_id))
    out = []
    for i, msg in enumerate(fit.get_messages(message_type)):
        if i % every != 0:
            continue
        out.append(_record_to_dict(msg))
    return out


# ── time in zone ─────────────────────────────────────────────────────────────
#
# The Personal API has no hrTimeInZones/powerTimeInZones endpoint, but those endpoints
# just echo the device's own FIT `time_in_zone` message (global message 216) for the
# session — verified to match Garmin's values exactly. fitparse 1.2.0's profile
# predates that message, so it surfaces as "unknown_216" and we read fields by number.
_TIME_IN_ZONE_MESSAGE = "unknown_216"
_REFERENCE_MESG, _REF_SESSION = 0, 18  # reference_mesg: 18 = session, 19 = lap
_HR_TIME, _HR_BOUNDS = 2, 6            # time_in_hr_zone (ms), hr_zone_high_boundary (bpm)
_POWER_TIME, _POWER_BOUNDS = 5, 9      # time_in_power_zone (ms), power_zone_high_boundary (W)


def zones_from_time_in_zone(messages: list[dict[int, Any]], time_field: int, bounds_field: int) -> list[dict[str, Any]]:
    """Build Garmin-shaped zone rows from session-level time_in_zone field dicts.

    ``time[0]`` is time below zone 1 and ``time[n]`` is zone n. ``bounds[n]`` is zone
    n's upper boundary, so zone n's lower boundary is ``bounds[n - 1]``; a list of
    k+1 boundaries describes zones 1..k. Multi-session activities are summed.
    Returns [] when the device recorded nothing for this metric (e.g. no power zones).
    """
    totals: list[float] | None = None
    lows: list[Any] = []
    for msg in messages:
        if msg.get(_REFERENCE_MESG) != _REF_SESSION:
            continue
        times, bounds = msg.get(time_field), msg.get(bounds_field)
        if not isinstance(times, tuple) or not isinstance(bounds, tuple):
            continue
        bounds = [b for b in bounds if b is not None]
        if len(bounds) < 2 or all(t is None for t in times):
            continue
        n = len(bounds) - 1
        secs = [(times[i] or 0) / 1000 if i < len(times) else 0.0 for i in range(1, n + 1)]
        if totals is None:
            totals, lows = secs, bounds[:n]
        else:
            totals = [a + b for a, b in zip(totals, secs)]
    if totals is None:
        return []
    return [
        {"zoneNumber": i + 1, "secsInZone": round(totals[i], 3), "zoneLowBoundary": lows[i]}
        for i in range(len(totals))
    ]


def parse_time_in_zones(activity_id: int | str) -> dict[str, list[dict[str, Any]]]:
    """Session time-in-zone for HR and power, shaped like Garmin's old endpoints:
    ``[{"zoneNumber", "secsInZone", "zoneLowBoundary"}, ...]``."""
    fit = FitFile(_download_fit_bytes(activity_id))
    messages = [{f.def_num: f.raw_value for f in m.fields} for m in fit.get_messages(_TIME_IN_ZONE_MESSAGE)]
    return {
        "hr": zones_from_time_in_zone(messages, _HR_TIME, _HR_BOUNDS),
        "power": zones_from_time_in_zone(messages, _POWER_TIME, _POWER_BOUNDS),
    }
