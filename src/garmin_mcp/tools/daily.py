"""Daily wellness summaries: resting HR, HRV, weight, and calories burned.

Each metric comes from one Personal API date-range endpoint, fetched in windows of
at most _WINDOW_DAYS (the tightest documented range cap is 28 days), so a query
costs a few requests rather than several per day.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from .. import units
from ..format import normalize
from ..garmin import GarminAPIError, get_client

_WINDOW_DAYS = 28

# Body-composition fields. Garmin reports weight, boneMass and muscleMass in grams;
# they're returned in pounds as weightLb / boneMassLb / muscleMassLb. bodyFat and
# bodyWater are percentages; the rest are unit-free ratings.
_WEIGHT_FIELDS = (
    "weight", "bmi", "bodyFat", "bodyWater", "boneMass", "muscleMass",
    "physiqueRating", "visceralFat", "metabolicAge",
)
_GRAM_FIELDS = {"weight": "weightLb", "boneMass": "boneMassLb", "muscleMass": "muscleMassLb"}


def _safe(fn):
    try:
        return fn()
    except GarminAPIError as exc:
        return {"error": str(exc)}


def _date_range(start: str, end: str | None) -> list[str]:
    d0 = date.fromisoformat(start)
    d1 = date.fromisoformat(end) if end else d0
    return [(d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]


def _windows(days: list[str]):
    for i in range(0, len(days), _WINDOW_DAYS):
        chunk = days[i:i + _WINDOW_DAYS]
        yield chunk[0], chunk[-1]


def _daily_summaries(client, days: list[str]) -> dict[str, dict]:
    """usersummary v2 day records keyed by calendarDate."""
    out: dict[str, dict] = {}
    for a, b in _windows(days):
        payload = client.get_json("/usersummary-service/v2/dailysummaries", {"startDate": a, "endDate": b})
        rows = payload.get("data") if isinstance(payload, dict) else payload
        for row in rows or []:
            if isinstance(row, dict) and row.get("calendarDate"):
                out[row["calendarDate"]] = row
    return out


def _hrv_summaries(client, days: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for a, b in _windows(days):
        payload = client.get_json(f"/hrv-service/hrv/daily/{a}/{b}") or {}
        for row in payload.get("hrvSummaries") or []:
            if isinstance(row, dict) and row.get("calendarDate"):
                out[row["calendarDate"]] = row
    return out


def _weight_summaries(client, days: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for a, b in _windows(days):
        payload = client.get_json(f"/weight-service/weight/range/{a}/{b}", {"includeAll": "true"}) or {}
        for row in payload.get("dailyWeightSummaries") or []:
            if isinstance(row, dict) and row.get("summaryDate"):
                out[row["summaryDate"]] = row
    return out


def _rhr(summary: dict | None) -> Any:
    hr = (summary or {}).get("heartRate")
    return hr.get("restingValue") if isinstance(hr, dict) else None


def _weight_day(summary: dict | None) -> dict | None:
    """One day's body composition: the weigh-in itself, or the mean of several."""
    if not isinstance(summary, dict):
        return None
    entries = [e for e in summary.get("allWeightMetrics") or [] if isinstance(e, dict)]
    if not entries and isinstance(summary.get("latestWeight"), dict):
        entries = [summary["latestWeight"]]
    if not entries:
        return None
    out: dict[str, Any] = {}
    for field in _WEIGHT_FIELDS:
        vals = [e[field] for e in entries if e.get(field) is not None]
        if not vals:
            value = None
        elif len(vals) == 1:
            value = vals[0]
        else:
            value = round(sum(vals) / len(vals), 1)
        if field in _GRAM_FIELDS:
            out[_GRAM_FIELDS[field]] = units.grams_to_lb(value)
        else:
            out[field] = value
    return out


def _calories(summary: dict | None) -> dict | None:
    """Daily calorie burn as shown in the Garmin app: total = resting + active.

    `active` already covers both all-day movement and recorded activities.
    """
    cal = (summary or {}).get("calories")
    if not isinstance(cal, dict):
        return None
    out = {
        "total": cal.get("burnedTotal"),
        "active": cal.get("burnedActive"),
        "resting": cal.get("burnedResting"),
    }
    if all(v is None for v in out.values()):
        return None
    return out


def register(mcp):
    @mcp.tool()
    def get_daily_metrics(start: str, end: str | None = None) -> dict[str, Any]:
        """Resting HR, HRV, and weight summaries for a day or inclusive date range (yyyy-mm-dd). Omit `end` for a single day.

        Per day: `rhr` is resting heart rate in bpm; `hrv` is Garmin's overnight HRV
        summary (ms; lastNightAvg, weeklyAvg, baseline, status); `weight` is body
        composition in US units (weightLb, boneMassLb, muscleMassLb in pounds;
        bodyFat, bodyWater in %), averaged if there were several weigh-ins. Each is
        null when Garmin has no data.
        """
        def go():
            days = _date_range(start, end)
            if not days:
                return {"days": []}
            client = get_client()
            summaries = _daily_summaries(client, days)
            hrv = _hrv_summaries(client, days)
            weight = _weight_summaries(client, days)
            return normalize({"days": [
                {
                    "date": ds,
                    "rhr": _rhr(summaries.get(ds)),
                    "hrv": hrv.get(ds),
                    "weight": _weight_day(weight.get(ds)),
                }
                for ds in days
            ]})
        return _safe(go)

    @mcp.tool()
    def get_daily_calories(start: str, end: str | None = None) -> dict[str, Any]:
        """Whole-day calories burned for a day or inclusive date range (yyyy-mm-dd). Omit `end` for a single day.

        Matches the Garmin app/watch daily total: total = resting + active, where
        active includes all-day movement plus recorded activities (don't add
        activity calories on top). For today the values are accrued so far, not a
        full-day projection. `calories` is null for days with no Garmin summary.
        """
        def go():
            days = _date_range(start, end)
            if not days:
                return {"days": []}
            summaries = _daily_summaries(get_client(), days)
            return {"days": [{"date": ds, "calories": _calories(summaries.get(ds))} for ds in days]}
        return _safe(go)
