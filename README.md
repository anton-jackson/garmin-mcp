# garmin-mcp

A single-user MCP server that gives an LLM (Claude Desktop, etc.) direct access to your Garmin Connect data: activities (with full .FIT detail), resting HR, HRV, weight, and daily calories.

Hosted on Google Cloud Run. Clients authenticate with a static bearer token or OAuth. The server reads Garmin data through Garmin's official, read-only [Connect Personal API](https://developer.garmin.com/gc-developer-program/personal/personal-api) using a personal API key stored in Secret Manager — no Garmin password, MFA, or cached login session.

## Tools

Everything is returned in US units (miles, feet, mph, min/mile pace, °F, pounds), and each converted field name carries its unit (`total_distance_mi`, `elevationGainFt`, `weightLb`). Garmin's API and FIT files are SI-only; the conversion happens in `src/garmin_mcp/units.py`. Macros stay in grams and kcal, as on US nutrition labels.

- `list_activities(start_date?, end_date?, limit=20, activity_type?)` — returns `{"activities": [...]}`
- `get_activity(activity_id, include=["summary"|"laps"|"records"|"records_downsampled"|"hr_zones"|"power_zones"|"messages:<fit_message_name>[:every]"], every=10)` — every lap carries `elevation_gain_ft`/`elevation_loss_ft`, converted from the FIT lap's `total_ascent`/`total_descent` (barometric altimeter, already spike-filtered by Garmin), plus `pace_per_mi`. Null when the activity had no altimeter data; never recomputed from the record stream.
  Laps and records omit empty and undecoded `unknown_*` fields; `records_downsampled` is capped at 300 points (`records_every` reports the step); GPS positions are decimal degrees. Every lap/session/set `timestamp` is its end time (`start_time` + duration), because Garmin's exported files stamp all summary messages with the activity start.
  `hr_zones` / `power_zones` are the device's own session time-in-zone figures (decoded from the FIT `time_in_zone` message — the Personal API has no time-in-zone endpoint), identical to what Garmin Connect shows.
- `get_activity_fields(activity_id)` — schema introspection without data
- `estimate_activity_macros_burned(activity_id, zone_carb_fractions)` — applies a caller-provided 6-element RER table `[below-Z1, Z1..Z5]`; returns `durationMin`, `activeCalories`, `carbKcal`, `carbG`, `fatKcal`, `fatG`
- `get_daily_metrics(start, end?)` — resting HR, HRV, and weight (lb) summaries for one day or a date range
- `get_daily_calories(start, end?)` — whole-day calorie burn (total / active / resting, as shown in the Garmin app) for one day or a date range

## Deploy

Every commit to `main` redeploys via Cloud Build (`cloudbuild.yaml`). `deploy/deploy.sh` has the one-time setup (Secret Manager entries, service account, and the GCS bucket that holds the MCP OAuth token store) and a break-glass manual deploy.

## Garmin API key

Create a key at [Garmin Connect → Personal API](https://connect.garmin.com/app/settings/personalApiToken) (shown once; only one can be active; expires after 30 days to 1 year — Garmin emails a week before). Store it as the Secret Manager secret `garmin-personal-api-key`:

```sh
./deploy/deploy.sh api-key   # prompts without echo, adds a new secret version
```

Instances read the latest version at startup, so a rotated key takes effect on the next cold start. When a key expires, tools return an error saying so. The server exchanges the key for a 24-hour bearer token in memory; nothing is persisted.

## Client config (Claude Desktop)

```json
{
  "mcpServers": {
    "garmin": {
      "url": "https://<service>-<hash>.run.app/mcp",
      "headers": { "Authorization": "Bearer <MCP_AUTH_TOKEN>" }
    }
  }
}
```
