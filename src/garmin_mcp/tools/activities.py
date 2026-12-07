"""Activity-related MCP tools."""
from __future__ import annotations

from typing import Any

from ..fit import parse_laps, parse_messages, parse_records, parse_schema, parse_time_in_zones
from .. import units
from ..format import normalize
from ..garmin import GarminAPIError, get_client

_SEARCH = "/activitylist-service/activities/search/activities"
# A 4-hour ride at every=10 was ~1,400 points / ~800k characters — far past what a
# model can take in. Downsampled records widen the step to stay under this.
_MAX_DOWNSAMPLED_POINTS = 300
_PAGE_SIZE = 100


def _safe(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except GarminAPIError as exc:
        return {"error": str(exc)}


def _activity_detail(activity_id: int) -> dict:
    return get_client().get_json(f"/activity-service/activity/{int(activity_id)}") or {}


def _search_activities(
    start_date: str | None,
    end_date: str | None,
    limit: int,
    activity_type: str | None,
) -> list[dict]:
    """Newest-first activity summaries. With both dates, returns every activity in the
    range (paging through results, `limit` ignored); otherwise the newest `limit`."""
    client = get_client()
    params: dict[str, Any] = {}
    if start_date:
        params["startDate"] = start_date
    if end_date:
        params["endDate"] = end_date
    if activity_type:
        params["activityType"] = activity_type
    if not (start_date and end_date):
        return client.get_json(_SEARCH, {**params, "start": 0, "limit": limit}) or []
    items: list[dict] = []
    while True:
        page = client.get_json(_SEARCH, {**params, "start": len(items), "limit": _PAGE_SIZE}) or []
        items.extend(page)
        if len(page) < _PAGE_SIZE:
            return items


def _active_calories(obj: Any) -> Any:
    """Replace `calories` (total) with `activeCalories` (calories - bmrCalories) anywhere both fields appear together."""
    if isinstance(obj, dict):
        out = {k: _active_calories(v) for k, v in obj.items()}
        if "calories" in out and "bmrCalories" in out:
            total = out.pop("calories") or 0
            bmr = out.pop("bmrCalories") or 0
            out["activeCalories"] = total - bmr
        return out
    if isinstance(obj, list):
        return [_active_calories(v) for v in obj]
    return obj


def _detail_field(detail: dict, key: str) -> Any:
    """Read a field from an activity-detail response. Garmin nests calorie/duration/HR
    fields inside `summaryDTO` for single-activity fetches but returns them flat in
    list endpoints — check nested first, fall back to top-level."""
    sdto = detail.get("summaryDTO") if isinstance(detail, dict) else None
    if isinstance(sdto, dict) and key in sdto:
        return sdto[key]
    return detail.get(key) if isinstance(detail, dict) else None


def _detail_activity_type(detail: dict) -> str | None:
    atype = detail.get("activityTypeDTO") or detail.get("activityType") or {}
    return atype.get("typeKey") if isinstance(atype, dict) else None


_STRENGTH_TYPE_KEYS = {"strength_training", "fitness_equipment"}


def _is_strength(activity_type: str | None) -> bool:
    return bool(activity_type and activity_type in _STRENGTH_TYPE_KEYS)


def register(mcp):
    @mcp.tool()
    def list_activities(
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 20,
        activity_type: str | None = None,
    ) -> Any:
        """List Garmin activities, newest first. Dates are ISO yyyy-mm-dd. activity_type e.g. 'running', 'cycling'.

        With both dates, returns every activity in the range (`limit` is ignored);
        otherwise the newest `limit` activities.

        Returns {"activities": [...]} where each activity has: activityId,
        activityName, activityType.typeKey, startTimeLocal, durationMin,
        activeCalories.
        """
        def go():
            items = _search_activities(start_date, end_date, limit, activity_type)
            out = []
            for it in items or []:
                total = it.get("calories") or 0
                bmr = it.get("bmrCalories") or 0
                atype = it.get("activityType") or {}
                out.append({
                    "activityId": it.get("activityId"),
                    "activityName": it.get("activityName"),
                    "activityType": {"typeKey": atype.get("typeKey") if isinstance(atype, dict) else None},
                    "startTimeLocal": it.get("startTimeLocal"),
                    "durationMin": round((it.get("duration") or 0) / 60, 1),
                    "activeCalories": total - bmr,
                })
            return {"activities": normalize(out)}
        return _safe(go)

    @mcp.tool()
    def get_activity(
        activity_id: int,
        include: list[str] | None = None,
        every: int = 10,
    ) -> dict[str, Any]:
        """Fetch activity detail. include any of: summary, laps, records,
        records_downsampled, hr_zones, power_zones.

        All values are in US units, and every converted field name carries its
        unit: miles (`_mi` / `Mi`), feet (`_ft` / `Ft`), inches (`_in` / `In`), mph,
        vertical speed in ft/min, °F (`_f` / `F`), pounds (`_lb` / `Lb`), fl oz.
        Pace is per mile: `pace_per_mi` / `*PacePerMi` as "m:ss", and
        `pace_min_per_mi` as decimal minutes. Fields without a unit suffix are
        unit-free or already US-standard (bpm, watts, rpm, seconds, kcal, %).
        Report values in these units; don't convert them back to metric.

        Defaults to ['summary', 'laps']. Laps are manually triggered by the athlete,
        so when they're present they encode intentional segments (per-lap pace, HR,
        elevation gain) — always look at them for run structure, pacing, or split
        analysis. Summary alone won't show the shape of the activity.

        Every lap carries `elevation_gain_ft` and `elevation_loss_ft`: the ascent and
        descent Garmin's barometric altimeter recorded for that segment, in feet.
        Report these whenever elevation, vert, or climbing is relevant, and treat
        them as the authoritative figures — do NOT recompute vert by summing
        altitude deltas from the record stream, which double-counts sensor noise the
        device already filtered out. A null means the activity had no altimeter data
        (treadmill, indoor); 0 means genuinely flat.

        Add 'records_downsampled' (every `every`-th point, default 10, widened so at
        most 300 points come back; `records_every` reports the step used) when you
        need the elevation profile, GPS track, or sub-lap HR/pace dynamics. Use
        'records' (full resolution, roughly one point per second — very large for
        long activities) only when downsampled isn't enough. Positions are decimal
        degrees (`position_lat_deg` / `position_long_deg`).

        Laps and records omit empty fields and undecoded `unknown_*` fields, except
        the lap elevation keys, which are always present.

        Each lap's `timestamp` is its end time and `start_time` its start. Strength
        activities have no laps; their structure is in "messages:set".

        Also accepts "messages:<fit_message_name>" to dump any FIT message type
        with all its fields (converted to US units like everything else), e.g.
        "messages:unknown_216" to inspect a message fitparse doesn't recognize by
        name, such as ClimbPro data — add ":<every>" to downsample it, e.g.
        "messages:record:10".
        """
        include = include or ["summary", "laps"]
        def go():
            out: dict[str, Any] = {}
            if "summary" in include:
                out["summary"] = units.garmin_json(normalize(_activity_detail(activity_id)))
            if "laps" in include:
                out["laps"] = normalize(parse_laps(activity_id))
            if "records" in include:
                records, _ = parse_records(activity_id, every=1)
                out["records"] = normalize(records)
            if "records_downsampled" in include:
                records, step = parse_records(activity_id, every=every, max_points=_MAX_DOWNSAMPLED_POINTS)
                out["records"] = normalize(records)
                out["records_every"] = step
            if "hr_zones" in include or "power_zones" in include:
                zones = parse_time_in_zones(activity_id)
                if "hr_zones" in include:
                    out["hr_zones"] = zones["hr"]
                if "power_zones" in include:
                    out["power_zones"] = zones["power"]
            for item in include:
                if not item.startswith("messages:"):
                    continue
                parts = item.split(":", 2)
                message_type = parts[1]
                msg_every = int(parts[2]) if len(parts) > 2 else 1
                out.setdefault("messages", {})[message_type] = normalize(
                    parse_messages(activity_id, message_type, every=msg_every)
                )
            return _active_calories(out)
        return _safe(go)

    @mcp.tool()
    def get_activity_fields(activity_id: int) -> dict[str, Any]:
        """Return the .FIT message/field schema for an activity, without the data."""
        return _safe(lambda: normalize(parse_schema(activity_id)))

    @mcp.tool()
    def estimate_activity_macros_burned(
        activity_id: int,
        zone_carb_fractions: list[float] | None = None,
    ) -> dict[str, Any]:
        """Estimate carb/fat macros burned during an activity using a caller-provided RER table.

        Args:
            activity_id: Garmin activity ID.
            zone_carb_fractions: Optional. Carb-energy fraction per HR bin,
                length 6, ordered [below-Z1, Z1, Z2, Z3, Z4, Z5]. Each value
                0..1; fat fraction is 1 - carb. The below-Z1 entry covers
                warmup/recovery time below the Z1 lower boundary (e.g. resting
                walks), which is heavily fat-dominant. Example fat-adapted
                athlete: [0.05, 0.10, 0.20, 0.45, 0.75, 0.90].

                Omit this argument for interval workouts where HR lag biases
                time-in-zone — the tool then returns only durationMin and
                activeCalories, leaving the carb/fat split to the caller (who
                has the user's stated session structure).

        Time weights use total activity duration as denominator so sub-Z1 time
        gets its own RER attribution rather than being redistributed across
        Z1..Z5. Time-in-zone for Z1..Z5 is binned by the Garmin device (the
        same figures Garmin Connect shows).

        Returns: durationMin and activeCalories always. When
        zone_carb_fractions is provided and the activity is aerobic, also
        returns carbKcal, carbG, fatKcal, fatG. Strength activities and the
        interval path (no zone_carb_fractions) return only durationMin and
        activeCalories. Macros are in grams and kcal, as on US nutrition labels.
        """
        if zone_carb_fractions is not None:
            if len(zone_carb_fractions) != 6:
                return {"error": "zone_carb_fractions must have 6 entries, ordered [below-Z1, Z1, Z2, Z3, Z4, Z5]"}
            if not all(0.0 <= f <= 1.0 for f in zone_carb_fractions):
                return {"error": "each zone_carb_fractions entry must be between 0.0 and 1.0"}

        def go():
            detail = _activity_detail(activity_id)

            activity_type = _detail_activity_type(detail)
            total_kcal = _detail_field(detail, "calories") or 0
            bmr_kcal = _detail_field(detail, "bmrCalories") or 0
            active_kcal = total_kcal - bmr_kcal
            duration_sec = _detail_field(detail, "duration") or 0

            if zone_carb_fractions is None or _is_strength(activity_type):
                return normalize({
                    "durationMin": round(duration_sec / 60, 1),
                    "activeCalories": active_kcal,
                })

            zones = parse_time_in_zones(activity_id)["hr"]
            if not zones:
                # Without this, every second would silently land in the below-Z1 bin.
                return {"error": "this activity's FIT file has no HR time-in-zone data"}

            zone_secs_total = sum((z.get("secsInZone") or 0) for z in zones)
            denom = max(duration_sec, zone_secs_total)
            if denom <= 0:
                return {"error": "no duration or time-in-zone data for this activity"}

            carb_frac = 0.0
            for z in zones:
                zn = z.get("zoneNumber")
                secs = z.get("secsInZone") or 0
                if not isinstance(zn, int) or zn < 1 or zn > 5:
                    continue
                carb_frac += (secs / denom) * zone_carb_fractions[zn]

            sub_z1_secs = max(0, denom - zone_secs_total)
            carb_frac += (sub_z1_secs / denom) * zone_carb_fractions[0]

            carb_kcal = active_kcal * carb_frac
            fat_kcal = active_kcal * (1 - carb_frac)

            return normalize({
                "durationMin": round(duration_sec / 60, 1),
                "activeCalories": active_kcal,
                "carbKcal": round(carb_kcal, 1),
                "carbG": round(carb_kcal / 4, 1),
                "fatKcal": round(fat_kcal, 1),
                "fatG": round(fat_kcal / 9, 1),
            })
        return _safe(go)
