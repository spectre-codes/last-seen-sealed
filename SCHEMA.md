# `last-seen-sealed` Data Schema Contract

This file defines every JSON file and field produced by `last-seen-sealed`. The frontend app (`last-seen`) reads these files from:

- Base URL (once published): `https://raw.githubusercontent.com/spectre-codes/last-seen-sealed/main/`
- Local path during development: `~/Projects/GenHacks/last-seen-sealed/`

All timestamps are UTC ISO-8601 strings ending in `Z` (except hourly grid keys in `hours_utc`, which are `YYYY-MM-DDTHH:00` in UTC matching `validation/real_buoy_dataset_2026.json`). Longitudes are wrapped to `[-180, 180)`.

---

## 1. Index File — `data/index.json`

Schema version: `"last-seen-index/1"`. Lists every sealed round, its verification proofs, and deduplicated cumulative totals across all scored rounds.

### Top-Level Fields

| Field | Type | Units | Nullable? | Description |
|---|---|---|---|---|
| `schema` | `string` | — | Never | Always `"last-seen-index/1"`. |
| `updated_at` | `string` | ISO-8601 UTC | Never | When `index.json` was last rebuilt. |
| `rounds` | `RoundSummary[]` | — | Never (may be `[]`) | Chronologically ordered list of rounds by `sealed_at`. |
| `totals` | `Totals` | — | Never | Cumulative metrics across scored cases, deduplicated to **at most one scored case per buoy per UTC day** (earliest round that UTC day). |

### `RoundSummary` Object (`rounds[]`)

| Field | Type | Units | Nullable? | Description |
|---|---|---|---|---|
| `round_id` | `string` | `YYYY-MM-DDTHH-MMZ` | Never | Unique UTC seal identifier (matches filename). |
| `sealed_at` | `string` | ISO-8601 UTC | Never | Exact UTC time the round JSON was written. |
| `t_target_min` | `string \| null` | ISO-8601 UTC | Only if `n_cases == 0` | Earliest `t_target` in the round (always `>= sealed_at + 18h`). |
| `t_target_max` | `string \| null` | ISO-8601 UTC | Only if `n_cases == 0` | Latest `t_target` in the round. |
| `n_cases` | `integer` | count | Never | Total buoys sealed in this round. |
| `n_scored` | `integer` | count | Never | Cases with `status == "scored"`. |
| `n_pending` | `integer` | count | Never | Cases still waiting for truth fix (`status == "pending"`). |
| `n_no_fix` | `integer` | count | Never | Cases permanently expired >48h past `t_target` (`status == "no_fix"`). |
| `status` | `"open" \| "partial" \| "scored"` | — | Never | `"open"` when `n_scored == 0 && n_pending > 0`; `"partial"` when `n_scored > 0 && n_pending > 0`; `"scored"` when `n_pending == 0`. |
| `seal_path` | `string` | repo-relative path | Never | e.g. `"data/rounds/2026-12-24T19-47Z.json"`. |
| `score_path` | `string \| null` | repo-relative path | `null` until first score file is written | e.g. `"data/scores/2026-12-24T19-47Z.json"`. |
| `sha256` | `string` | 64-char hex | Never | Exact SHA-256 digest of the sealed round file bytes. |
| `attestation_url` | `string \| null` | HTTPS URL | `null` for locally sealed rounds | Public GitHub Attestation URL (`actions/attest@v4`) for GitHub Actions rounds only. Always `null` for locally sealed rounds. |
| `proofs` | `Proof[]` | — | Optional (omitted if no local proofs) | Local cryptographic timestamp proofs (RFC 3161 and/or OpenTimestamps) generated right after sealing. |

### `Proof` Object (`rounds[].proofs[]`)

| Field | Type | Units | Nullable? | Description |
|---|---|---|---|---|
| `type` | `"rfc3161" \| "opentimestamps"` | — | Never | Timestamp proof protocol. |
| `authority` | `string` | — | Never | Public TSA or calendar label (e.g. `"freetsa.org"`, `"opentimestamps.org (Bitcoin calendars)"`). |
| `path` | `string` | repo-relative path | Never | Path to binary proof stored beside the round file (`.tsr` or `.ots`). |
| `time` | `string` | ISO-8601 UTC | Never | TSA-signed timestamp (for `rfc3161`) or submission UTC time (for `opentimestamps`). |
| `status` | `"verified" \| "pending_bitcoin_confirmation" \| "confirmed"` | — | Never | Current verification state. |
| `ca_cert_path` | `string` | repo-relative path | Present for `rfc3161` only | CA certificate used with `openssl ts -verify`. |
| `tsa_cert_path` | `string` | repo-relative path | Present for `rfc3161` only | TSA signing certificate used with `openssl ts -verify`. |
| `confirmed_at` | `string` | ISO-8601 UTC | Present after `ots upgrade` confirms | When Bitcoin block confirmation was recorded. |

### `Totals` Object (`totals`)

| Field | Type | Units | Nullable? | Description |
|---|---|---|---|---|
| `n_scored` | `integer` | count | Never | Deduplicated count of scored buoy-days. |
| `found_a` | `integer` | count | Never | Buoys found by strategy (a) (120 km expanding square at last seen). |
| `found_b` | `integer` | count | Never | Buoys found by strategy (b) (120 km expanding square at main drift point, travel paid). |
| `median_miss_last_seen_km` | `number \| null` | km | `null` when `n_scored == 0` | Median great-circle drift distance from last seen. |
| `median_miss_app_km` | `number \| null` | km | `null` when `n_scored == 0` | Median great-circle miss of main prediction. |
| `alt_totals` | `Record<string, {n_scored, found, median_miss_km}>` | count / km | Extra field (`median_miss_km` is `null` when `n_scored == 0`) | Cumulative deduplicated totals (at most once per buoy per UTC day per predictor) for `plain_current`, `part_way_75`, and `next-method-1`. |

### Real Example (`data/index.json` from Round 1)

```json
{
  "schema": "last-seen-index/1",
  "updated_at": "2026-12-24T19:47:45Z",
  "rounds": [
    {
      "round_id": "2026-12-24T19-47Z",
      "sealed_at": "2026-12-24T19:47:31Z",
      "t_target_min": "2026-12-25T15:00:00Z",
      "t_target_max": "2026-12-25T17:30:00Z",
      "n_cases": 105,
      "n_scored": 0,
      "n_pending": 105,
      "n_no_fix": 0,
      "status": "open",
      "seal_path": "data/rounds/2026-12-24T19-47Z.json",
      "score_path": null,
      "sha256": "8bb436fd12baa129d775371db85a60e1ab298bbff743f7606544c8d080be76d4",
      "attestation_url": null,
      "proofs": [
        {
          "type": "rfc3161",
          "authority": "freetsa.org",
          "path": "data/rounds/2026-12-24T19-47Z.json.tsr",
          "ca_cert_path": "certs/freetsa/cacert.pem",
          "tsa_cert_path": "certs/freetsa/tsa.crt",
          "time": "2026-12-24T19:47:36Z",
          "status": "verified"
        },
        {
          "type": "opentimestamps",
          "authority": "opentimestamps.org (Bitcoin calendars)",
          "path": "data/rounds/2026-12-24T19-47Z.json.ots",
          "time": "2026-12-24T19:47:36Z",
          "status": "pending_bitcoin_confirmation"
        }
      ]
    }
  ],
  "totals": {
    "n_scored": 0,
    "found_a": 0,
    "found_b": 0,
    "median_miss_last_seen_km": null,
    "median_miss_app_km": null,
    "alt_totals": {
      "plain_current": { "n_scored": 0, "found": 0, "median_miss_km": null },
      "part_way_75": { "n_scored": 0, "found": 0, "median_miss_km": null }
    }
  }
}
```

---

## 2. Sealed Round File — `data/rounds/<round_id>.json`

Schema version: `"last-seen-round/1"`. Immutable once sealed and timestamped.

### Top-Level Fields

| Field | Type | Units | Nullable? | Description |
|---|---|---|---|---|
| `schema` | `string` | — | Never | Always `"last-seen-round/1"`. |
| `round_id` | `string` | `YYYY-MM-DDTHH-MMZ` | Never | Round identifier. |
| `sealed_at` | `string` | ISO-8601 UTC | Never | Seal timestamp (`<= t_target - 18h` for all cases). |
| `code_commit` | `string` | 40-char git SHA | Never | Git HEAD SHA of `last-seen-sealed` that generated the round. |
| `config` | `object` | — | Never | Frozen model settings (`use_spatial`, `alpha_c`, `alpha_w`, `theta_w`, `n_steps`, `stencil_deg`, `start_fraction`, `fuel_km`, `sight_radius_km`, `track_spacing_km`). |
| `drop_log` | `Record<string, integer>` | count | Extra field, never null | Exact count of seen, dropped (by reason), and sealed buoys. |
| `open_meteo_429_hits` | `integer` | count | Extra field, never null | Number of HTTP 429 retries encountered while fetching currents/waves. |
| `cases` | `SealedCase[]` | — | Never (non-empty) | Every active buoy passing pre-`t0` and current-null filters. |

### `SealedCase` Object (`cases[]`)

| Field | Type | Units | Nullable? | Description |
|---|---|---|---|---|
| `case_id` | `string` | — | Never | `"<round_id>:<platform_code>"`. |
| `platform_code` | `string` | WMO/OSMC ID | Never | NOAA OSMC drifting buoy identifier. |
| `basin` | `string` | — | Never | Basin name from `classify_basin(lat0, lon0)` (`North Pacific`, `South Pacific`, `North Atlantic`, `South Atlantic`, `Indian Ocean`, `Mediterranean`, `Southern Ocean`). |
| `t0` | `string` | ISO-8601 UTC | Never | Latest buoy fix time at sealing (`<= 5h` before `sealed_at`). |
| `lat0` | `number` | degrees north | Never | Buoy latitude at `t0` (`[-65, 65]`). |
| `lon0` | `number` | degrees east | Never | Buoy longitude at `t0` (`[-180, 180)`). |
| `t_target` | `string` | ISO-8601 UTC | Never | Exact `t0 + 24h` forecast target timestamp. |
| `lat_pred` | `number` | degrees north | Never | Main model (`alpha_c=1.15`, spatial RK2) predicted latitude at `t_target`. |
| `lon_pred` | `number` | degrees east | Never | Main model predicted longitude at `t_target`. |
| `alt_predictions` | `AltPredictions` | degrees | Extra field (optional on legacy rounds) | Extra reference predictions computed from the exact same stencil (and Open-Meteo 10 m wind forecast for `next-method-1`, saved raw in `data/rounds/<round_id>/wind_raw.json`): `{ plain_current: { lat, lon }, part_way_75: { lat, lon }, "next-method-1"?: { lat, lon } }`. |
| `hours_utc` | `string[]` | `YYYY-MM-DDTHH:00` UTC | Never | Hourly timestamps covering `[floor(t0), ceil(t_target)]` (typically 25–26 hours). |
| `marine_stencil` | `Record<"C"\|"N"\|"S"\|"E"\|"W", StencilPoint>` | `km/h`, `deg` | `"C"` always present; N/S/E/W omitted if null | Each point has `{ lat: number, lon: number, vel_kmh: number[], dir_deg: number[] }`. `dir_deg` is direction current flows **towards** (`0°=N, 90°=E`). Arrays match `hours_utc.length`. |
| `coastal_stencil_nulls` | `string[]` | — | Never (usually `[]`) | List of missing neighbor tags (`"N"`, `"S"`, `"E"`, `"W"`) that had null currents (indicates proximity to coastline/land). |
| `waves` | `WaveState \| null` | `m`, `deg`, `s` | `null` if Open-Meteo returned null wave fields at `t0` | `{ height_m: number, direction_from_deg: number, period_s: number }`. `direction_from_deg` is meteorological **from** direction (`0° = from north`). |

### Real Example (`cases[0]` from `data/rounds/2026-12-24T19-47Z.json`, hourly arrays shortened for display)

```json
{
  "case_id": "2026-12-24T19-47Z:1301805",
  "platform_code": "1301805",
  "basin": "North Atlantic",
  "t0": "2026-12-24T17:00:00Z",
  "lat0": 61.109,
  "lon0": -38.1654,
  "t_target": "2026-12-25T17:00:00Z",
  "lat_pred": 60.90662,
  "lon_pred": -37.99667,
  "alt_predictions": {
    "plain_current": { "lat": 60.93215, "lon": -38.01328 },
    "part_way_75": { "lat": 60.95721, "lon": -38.03886 }
  },
  "hours_utc": ["2026-12-24T17:00", "2026-12-24T18:00", "2026-12-24T19:00"],
  "marine_stencil": {
    "C": { "lat": 61.109, "lon": -38.1654, "vel_kmh": [0.8, 0.8, 0.8], "dir_deg": [153.0, 153.0, 153.0] },
    "N": { "lat": 61.459, "lon": -38.1654, "vel_kmh": [1.2, 1.1, 1.1], "dir_deg": [153.0, 162.0, 162.0] },
    "S": { "lat": 60.759, "lon": -38.1654, "vel_kmh": [0.6, 0.6, 0.6], "dir_deg": [198.0, 198.0, 198.0] },
    "E": { "lat": 61.109, "lon": -37.441,  "vel_kmh": [0.9, 0.8, 0.8], "dir_deg": [143.0, 153.0, 153.0] },
    "W": { "lat": 61.109, "lon": -38.8898, "vel_kmh": [0.7, 0.9, 0.9], "dir_deg": [166.0, 169.0, 180.0] }
  },
  "coastal_stencil_nulls": [],
  "waves": {
    "height_m": 4.58,
    "direction_from_deg": 16.0,
    "period_s": 9.8
  }
}
```

---

## 3. Score File — `data/scores/<round_id>.json`

Schema version: `"last-seen-score/1"`. Created and updated per buoy as soon as individual cases reach `t_target + 3h`. Once a case reaches `"scored"` or `"no_fix"`, it is never recomputed.

### Top-Level Fields

| Field | Type | Units | Nullable? | Description |
|---|---|---|---|---|
| `schema` | `string` | — | Never | Always `"last-seen-score/1"`. |
| `round_id` | `string` | `YYYY-MM-DDTHH-MMZ` | Never | Matches the corresponding round file. |
| `scored_at` | `string` | ISO-8601 UTC | Never | UTC timestamp of the scoring run that last updated this file. |
| `cases` | `ScoredCase[]` | — | Never | One entry per case in the round, in the same order. |

### `ScoredCase` Object (`cases[]`)

| Field | Type | Units | Nullable? | Description |
|---|---|---|---|---|
| `case_id` | `string` | — | Never | Matches `SealedCase.case_id`. |
| `status` | `"scored" \| "pending" \| "no_fix"` | — | Never | Resolution state. |
| `lat_true` | `number \| null` | degrees north | `null` unless `status == "scored"` | Truth buoy latitude at `t_target` (interpolated or nearest fix). |
| `lon_true` | `number \| null` | degrees east | `null` unless `status == "scored"` | Truth buoy longitude at `t_target` (`[-180, 180)`). |
| `miss_last_seen_km` | `number \| null` | km | `null` unless `status == "scored"` | Great-circle distance from `(lat0, lon0)` to `(lat_true, lon_true)`. |
| `miss_app_km` | `number \| null` | km | `null` unless `status == "scored"` | Great-circle distance from `(lat_pred, lon_pred)` to `(lat_true, lon_true)`. |
| `found_a` | `boolean \| null` | — | `null` unless `status == "scored"` | `true` if truth is within 2 km of strategy (a) 120 km expanding square at last seen. |
| `found_b` | `boolean \| null` | — | `null` unless `status == "scored"` | `true` if truth is within 2 km of strategy (b) 120 km expanding square at main drift point **with travel paid** from last seen. |
| `alt_scores` | `Record<string, { miss_km: number, found: boolean }> \| null` | km / bool | `null` unless `status == "scored"` and round has `alt_predictions` | 120 km travel-paid score for `plain_current` and `part_way_75` (expanding square) and `next-method-1` (`search_path()` / `closest() <= 2 km` from `src/new_method.py`). |

### Example (`data/scores/<round_id>.json` format, produced by `scripts/score.py` unit test)

```json
{
  "schema": "last-seen-score/1",
  "round_id": "2026-12-25T05-17Z",
  "scored_at": "2026-12-26T06:30:00Z",
  "cases": [
    {
      "case_id": "2026-12-25T05-17Z:B1",
      "status": "scored",
      "lat_true": -5.3,
      "lon_true": 60.0,
      "miss_last_seen_km": 33.36,
      "miss_app_km": 0.0,
      "found_a": false,
      "found_b": true,
      "alt_scores": {
        "plain_current": { "miss_km": 4.45, "found": true },
        "part_way_75": { "miss_km": 8.34, "found": true }
      }
    },
    {
      "case_id": "2026-12-25T05-17Z:B2",
      "status": "pending",
      "lat_true": null,
      "lon_true": null,
      "miss_last_seen_km": null,
      "miss_app_km": null,
      "found_a": null,
      "found_b": null,
      "alt_scores": null
    }
  ]
}
```

---

## 4. Regional Summary File — `data/regions.json`

Schema version: `"last-seen-regions/1"`. Aggregated from deduplicated scored cases (each buoy counted **at most once per UTC day**, earliest round that day) grouped by `classify_basin`.

### Top-Level Fields

| Field | Type | Units | Nullable? | Description |
|---|---|---|---|---|
| `schema` | `string` | — | Never | Always `"last-seen-regions/1"`. |
| `updated_at` | `string` | ISO-8601 UTC | Never | Rebuild timestamp. |
| `min_distinct_buoys` | `integer` | count | Never | Threshold (`20`) below which a basin's `status` is `"not enough data"`. |
| `regions` | `RegionSummary[]` | — | Never (empty `[]` until cases are scored) | Sorted alphabetically by `basin`. |

### `RegionSummary` Object (`regions[]`)

| Field | Type | Units | Nullable? | Description |
|---|---|---|---|---|
| `basin` | `string` | — | Never | Ocean basin name from `classify_basin`. |
| `status` | `"ok" \| "not enough data"` | — | Never | `"not enough data"` when `distinct_buoys < 20`, otherwise `"ok"`. |
| `scored_cases` | `integer` | count | Never | Deduplicated buoy-day cases scored in this basin. |
| `distinct_buoys` | `integer` | count | Never | Distinct `platform_code` IDs scored in this basin. |
| `median_miss_last_seen_km` | `number` | km | Never (only present for basins with `>= 1` scored case) | Median naive miss in this basin. |
| `median_miss_app_km` | `number` | km | Never | Median main-model miss in this basin. |
| `found_a` | `integer` | count | Never | Hits by strategy (a). |
| `found_b` | `integer` | count | Never | Hits by strategy (b), travel paid. |
| `alt_scores` | `Record<string, { scored_cases: integer, median_miss_km: number \| null, found: integer }>` | count / km | Never | Same basin summary for `plain_current`, `part_way_75`, and `next-method-1`. |

### Example (`data/regions.json` — current empty state + scored shape)

Before Round 1 resolves (`data/regions.json` right now):
```json
{
  "schema": "last-seen-regions/1",
  "updated_at": "2026-12-24T19:47:45Z",
  "min_distinct_buoys": 20,
  "regions": []
}
```

Once cases are scored (from `tests/test_scoring_and_regions.py`):
```json
{
  "schema": "last-seen-regions/1",
  "updated_at": "2026-12-26T06:30:00Z",
  "min_distinct_buoys": 20,
  "regions": [
    {
      "basin": "Indian Ocean",
      "status": "not enough data",
      "scored_cases": 1,
      "distinct_buoys": 1,
      "median_miss_last_seen_km": 33.36,
      "median_miss_app_km": 0.0,
      "found_a": 0,
      "found_b": 1,
      "alt_scores": {
        "plain_current": { "scored_cases": 1, "median_miss_km": 4.45, "found": 1 },
        "part_way_75": { "scored_cases": 1, "median_miss_km": 8.34, "found": 1 }
      }
    }
  ]
}
```
