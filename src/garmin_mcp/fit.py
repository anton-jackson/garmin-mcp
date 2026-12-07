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


def _fields(msg) -> dict[str, tuple[Any, str | None]]:
    """name -> (value, units) for a FIT message, never letting an empty duplicate
    clobber a real value.

    fitparse emits some fields twice in one message — e.g. lap/session
    `enhanced_avg_speed` once with the device's value and again as an empty native
    field. Taking the last occurrence made every lap and session speed look null
    (seen in 13 of 14 activity types audited).
    """
    out: dict[str, tuple[Any, str | None]] = {}
    for f in msg:
        if f.name in out and _is_empty(f.value):
            continue
        out[f.name] = (f.value, f.units)
    return out


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, (list, tuple)) and all(v is None for v in value))


def _fix_end_time(raw: dict[str, Any], out: dict[str, Any]) -> None:
    """Make `timestamp` the message's end time: start_time + its duration.

    FIT defines a lap/session/set timestamp as its end, but Garmin's exported files
    write the summary messages up front and stamp every lap, the session and every
    strength set with the activity start (seen in all 14 activity types audited), so
    they'd all show the same time. start_time and the duration are reliable, so
    derive the end from them.
    """
    start = raw.get("start_time")
    dur = raw.get("total_elapsed_time")
    if dur is None:
        dur = raw.get("duration")  # strength `set` messages
    if "timestamp" in out and isinstance(start, datetime) and isinstance(dur, (int, float)):
        out["timestamp"] = start + timedelta(seconds=round(dur))


def _record_to_dict(msg, *, compact: bool = False, keep: frozenset[str] = frozenset()) -> dict[str, Any]:
    """One FIT message as a dict in US units (unit-suffixed names), with a real end time.

    compact=True drops empty fields and fitparse's undecoded `unknown_*` fields
    (meaningless raw numbers) except those named in `keep` — laps and records are
    mostly nulls otherwise. Raw `messages:` dumps stay complete.
    """
    fields = _fields(msg)
    raw = {name: value for name, (value, _) in fields.items()}
    out = {}
    for fname, (fvalue, funits) in fields.items():
        if compact and fname not in keep and (_is_empty(fvalue) or fname.startswith("unknown_")):
            continue
        name, value, _ = units.fit_field(fname, fvalue, funits)
        out[name] = value
    _fix_end_time(raw, out)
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


def downsample_step(n: int, every: int, max_points: int | None) -> int:
    """Keep every `every`-th point, widened so at most `max_points` come back."""
    every = max(1, every)
    if max_points and n > every * max_points:
        every = -(-n // max_points)  # ceil
    return every


def parse_records(activity_id: int | str, every: int = 1, max_points: int | None = None) -> tuple[list[dict[str, Any]], int]:
    """Record stream (compact, US units) and the sampling step actually used."""
    fit = FitFile(_download_fit_bytes(activity_id))
    msgs = list(fit.get_messages("record"))
    step = downsample_step(len(msgs), every, max_points)
    return [_record_to_dict(m, compact=True) for m in msgs[::step]], step


def _lap_speed_and_pace(raw: dict[str, Any], lap: dict[str, Any]) -> None:
    """Always give a lap its average speed (mph) and pace per mile.

    Uses the device's own lap speed; if a lap has none (some files leave every
    speed field empty), derive it from total_distance / total_timer_time so callers
    never have to compute it themselves.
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


_LAP_ALWAYS = frozenset({"start_time", "timestamp", "total_elapsed_time", "total_timer_time", "total_distance"})


def lap_to_dict(msg) -> dict[str, Any]:
    raw = {name: value for name, (value, _) in _fields(msg).items()}  # SI, for derived fields
    lap = _record_to_dict(msg, compact=True, keep=_LAP_ALWAYS)
    _lap_speed_and_pace(raw, lap)
    _lap_elevation(raw, lap)
    return lap


def parse_laps(activity_id: int | str) -> list[dict[str, Any]]:
    fit = FitFile(_download_fit_bytes(activity_id))
    return [lap_to_dict(m) for m in fit.get_messages("lap")]


def parse_messages(activity_id: int | str, message_type: str, every: int = 1) -> list[dict[str, Any]]:
    """Dump any FIT message type with all its fields, including ones fitparse can't
    name (e.g. "unknown_216")."""
    fit = FitFile(_download_fit_bytes(activity_id))
    return [_record_to_dict(m) for m in list(fit.get_messages(message_type))[::max(1, every)]]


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
