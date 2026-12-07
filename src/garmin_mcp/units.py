"""Convert Garmin's SI data to US units.

Garmin stores everything in SI (metres, m/s, °C, grams) in both the Personal API
JSON and FIT files; the Garmin app converts for display, and neither the API nor
FIT has a units option. The user wants US units, so every converted field is
renamed with a unit suffix (``total_distance`` → ``total_distance_mi``,
``elevationGain`` → ``elevationGainFt``) so no value can be mistaken for metric.
Unit-free fields (bpm, watts, rpm, seconds, kcal, %) pass through unchanged.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

M_PER_MI = 1609.344
M_PER_FT = 0.3048
MPS_TO_MPH = 3600 / M_PER_MI
MPS_TO_FT_PER_MIN = 60 / M_PER_FT
G_PER_LB = 453.59237
ML_PER_FL_OZ = 29.5735295625
PA_PER_INHG = 3386.389


def _m_to_mi(v): return v / M_PER_MI
def _m_to_ft(v): return v / M_PER_FT
def _cm_to_ft(v): return v / 30.48
def _cm_to_in(v): return v / 2.54
def _mm_to_in(v): return v / 25.4
def _mm_to_ft(v): return v / 304.8
def _mps_to_mph(v): return v * MPS_TO_MPH
def _mps_to_ft_per_min(v): return v * MPS_TO_FT_PER_MIN
def _mps2_to_ft_per_s2(v): return v / M_PER_FT
def _c_to_f(v): return v * 9 / 5 + 32
def _g_to_lb(v): return v / G_PER_LB
def _kg_to_lb(v): return v * 1000 / G_PER_LB
def _ml_to_fl_oz(v): return v / ML_PER_FL_OZ
def _pa_to_inhg(v): return v / PA_PER_INHG


# (suffix, converter, decimals, unit label)
_MI = ("mi", _m_to_mi, 3, "mi")
_FT = ("ft", _m_to_ft, 1, "ft")
_MPH = ("mph", _mps_to_mph, 2, "mph")
_FT_MIN = ("ft_per_min", _mps_to_ft_per_min, 1, "ft/min")
_F = ("f", _c_to_f, 1, "°F")
_LB_KG = ("lb", _kg_to_lb, 1, "lb")
_FT_S2 = ("ft_per_s2", _mps2_to_ft_per_s2, 2, "ft/s²")
_INHG = ("inhg", _pa_to_inhg, 2, "inHg")
_IN_MM = ("in", _mm_to_in, 2, "in")
_FT_MM = ("ft", _mm_to_ft, 2, "ft")

Rule = tuple[str, Callable[[float], float], int, str]


def _convert(value: Any, fn: Callable[[float], float], decimals: int) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return round(fn(value), decimals)
    if isinstance(value, (list, tuple)):
        return [_convert(v, fn, decimals) for v in value]
    return value


def pace_per_mi(mps: Any) -> str | None:
    """'m:ss' per mile for a speed in m/s; None when there's no forward speed."""
    if isinstance(mps, bool) or not isinstance(mps, (int, float)) or mps <= 0:
        return None
    secs = round(M_PER_MI / mps)
    return f"{secs // 60}:{secs % 60:02d}"


def pace_min_per_mi(mps: Any) -> float | None:
    if isinstance(mps, bool) or not isinstance(mps, (int, float)) or mps <= 0:
        return None
    return round(M_PER_MI / mps / 60, 3)


# ── FIT fields (fitparse reports each field's units) ─────────────────────────

# FIT "m" fields that are distances (→ miles); every other "m" field is an
# altitude, ascent, depth, or short length (→ feet).
_FIT_MILE_FIELDS = {
    "distance", "total_distance", "odometer", "distance_duration_alert",
    "duration_distance", "repeat_distance",
}


_SEMICIRCLE_TO_DEG = 180 / 2**31
_DEG = ("deg", lambda v: v * _SEMICIRCLE_TO_DEG, 6, "degrees")


def _fit_rule(name: str, units: str | None) -> Rule | None:
    if units == "semicircles":  # FIT's raw GPS encoding → decimal degrees
        return _DEG
    if units == "m":
        return _MI if name in _FIT_MILE_FIELDS else _FT
    if units == "m/s":
        return _FT_MIN if ("vertical" in name or name == "avg_vam") else _MPH
    if units == "mm":
        return _FT_MM if "step_length" in name else _IN_MM
    return {"C": _F, "kg": _LB_KG, "m/s^2": _FT_S2, "Pa": _INHG}.get(units or "")


def fit_field(name: str, value: Any, units: str | None) -> tuple[str, Any, str | None]:
    """(name, value, units) of a FIT field → its US-unit (name, value, units)."""
    rule = _fit_rule(name, units)
    if rule is None:
        return name, value, units
    suffix, fn, decimals, label = rule
    return f"{name}_{suffix}", _convert(value, fn, decimals), label


# ── Garmin JSON (activity detail summaryDTO / splitSummaries) ────────────────
#
# Units per field come from the Personal API spec's field descriptions.
_JSON_RULES: dict[str, tuple[str, Callable[[float], float], int]] = {}


def _add(suffix: str, fn: Callable[[float], float], decimals: int, *keys: str) -> None:
    for k in keys:
        _JSON_RULES[k] = (k + suffix, fn, decimals)


_add("Mi", _m_to_mi, 3, "distance", "maxDistance", "maxDistanceWithPrecision", "targetDistance", "impactLoad")
_add("Ft", _m_to_ft, 1,
     "elevationGain", "elevationLoss", "maxElevation", "minElevation", "avgElevation",
     "averageElevationGain", "maxElevationGain", "totalAscent", "averageDepth", "maxDepth",
     "strokeDistance", "averageStrokeDistance", "distancePerStroke", "avgDistanceToMaxSpeed",
     "swimStraightnessExtraDistance", "stepSpeedLoss")
_add("Ft", _m_to_ft, 2, "avgStepLength", "maxStepLength")
_add("Ft", _cm_to_ft, 2, "strideLength")
_add("In", _cm_to_in, 2, "verticalOscillation")
_add("In", _mm_to_in, 2, "leftPlatformCenterOffset", "rightPlatformCenterOffset")
_add("Mph", _mps_to_mph, 2,
     "averageSpeed", "averageMovingSpeed", "maxSpeed", "avgGradeAdjustedSpeed", "avgMaxSpeed",
     "lactateThresholdSpeed", "targetAverageSpeed", "weightedMeanBestFiveMaxSpeedOverTenSeconds")
_add("FtPerMin", _mps_to_ft_per_min, 1, "avgVerticalSpeed", "maxVerticalSpeed", "avgElapsedDurationVerticalSpeed")
_add("FtPerS2", _mps2_to_ft_per_s2, 2, "avgMaxAcceleration", "maxAcceleration")
_add("F", _c_to_f, 1, "averageTemperature", "maxTemperature", "minTemperature")
_add("FlOz", _ml_to_fl_oz, 1, "waterEstimated", "waterConsumed")
_add("Lb", _g_to_lb, 1, "beginPackWeight", "avgPackWeight", "maxPackWeight", "carbonOffset")

# Speeds that also get a 'm:ss' per-mile pace alongside the mph value.
_PACE_KEYS = {
    "averageSpeed": "averagePacePerMi",
    "averageMovingSpeed": "averageMovingPacePerMi",
    "avgGradeAdjustedSpeed": "avgGradeAdjustedPacePerMi",
}


def garmin_json(obj: Any) -> Any:
    """Recursively convert Garmin activity JSON from SI to US units (renaming keys)."""
    if isinstance(obj, list):
        return [garmin_json(v) for v in obj]
    if not isinstance(obj, dict):
        return obj
    out: dict[str, Any] = {}
    for k, v in obj.items():
        rule = _JSON_RULES.get(k)
        if rule and (v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))):
            new_key, fn, decimals = rule
            out[new_key] = _convert(v, fn, decimals)
            if k in _PACE_KEYS:
                out[_PACE_KEYS[k]] = pace_per_mi(v)
        else:
            out[k] = garmin_json(v)
    return out


def grams_to_lb(v: Any) -> Any:
    return _convert(v, _g_to_lb, 1)


def m_to_ft(v: Any) -> Any:
    return _convert(v, _m_to_ft, 1)


def mps_to_mph(v: Any) -> Any:
    return _convert(v, _mps_to_mph, 2)
