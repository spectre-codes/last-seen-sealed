# Job 2 Results: 9 New 2026 Days Blind Test

Days: `2026-06-28, 2026-07-28, 2026-08-28, 2026-09-20, 2026-10-05, 2026-10-28, 2026-11-18, 2026-12-02, 2026-12-20` (`00:00 UTC`). Open-Meteo coordinate queries: `1750` (429 retries: `4`).

## Headline Comparison (120 km Fuel, 2 km Sight, Day-Cluster Bootstrap 95% CIs)

| Subset | N (days) | Naive → Model Med Miss | (a) Last Seen | (b) Drift | Baseline Gain & 95% Day-CI | Baseline Verdict | Idea 1 (0.75) vs (b) & 95% Day-CI | Idea 1 Verdict |
|---|---:|---|---:|---:|---|---|---|---|
| **all_9_new_days_buoys** | 264 (9d) | 18.27 → 13.27 km | 79 | 108 (tr: 111) | +29 (+10.98 pp), CI [0.0, 27.4] | **FAIL** | 135 vs 108 (+27, +10.23 pp), CI [4.19, 14.44] | **PASS** |
| **strictly_new_buoys_only** | 68 (8d) | 23.82 → 14.52 km | 18 | 22 (tr: 16) | +4 (+5.88 pp), CI [-3.33, 18.52] | **FAIL** | 29 vs 22 (+7, +10.29 pp), CI [-5.88, 19.18] | **FAIL** |

## Idea 2: Same-Day Nearby Buoys (<= 150 km) Evaluated on Targets With a Neighbour <= 100 km

| Subset | Targets w/ Neighbour <=100km | Mean Miss (b) → Idea 2 | Mean Miss Reduction & 95% Day-CI | Found (b) → Idea 2 | Idea 2 Verdict |
|---|---:|---|---|---:|---|
| **all_9_new_days_buoys** | 88 (33.3%, 9d) | 16.05 → 8.97 km | +7.08 km, CI [4.26, 8.0] | 33 → 61 (tr: 31 → 57) | **PASS** |
| **strictly_new_buoys_only** | 41 (60.3%, 5d) | 16.77 → 7.11 km | +9.65 km, CI [3.7, 11.54] | 14 → 36 (tr: 9 → 31) | **PASS** |

## Per-Day Breakdown

| Day | N (Strictly New) | Found (a) | Found (b) | Found Idea 1 (0.75) | Targets w/ Neighbour <=100km |
|---|---:|---:|---:|---:|---:|
| 2026-06-28 | 29 (0) | 4 | 13 | 16 | 5 |
| 2026-07-28 | 86 (38) | 30 | 29 | 40 | 50 |
| 2026-08-28 | 26 (5) | 7 | 13 | 16 | 7 |
| 2026-09-20 | 24 (1) | 5 | 10 | 11 | 4 |
| 2026-10-05 | 21 (4) | 8 | 12 | 12 | 3 |
| 2026-10-28 | 18 (5) | 3 | 12 | 11 | 2 |
| 2026-11-18 | 14 (1) | 2 | 7 | 7 | 2 |
| 2026-12-02 | 32 (9) | 14 | 10 | 17 | 11 |
| 2026-12-20 | 14 (5) | 6 | 2 | 5 | 4 |

## Drop Log
```json
{
  "buoy_day:missing_24h_truth_fix": 5,
  "buoy_day:missing_prior_fix": 31,
  "buoy_day:missing_t0_fix": 23,
  "buoy_day:polar_lat_gt_65": 39,
  "buoy_day:stuck_before_t0_lt_1.5km_day": 71,
  "final_scored_unique_buoys_all": 264,
  "final_scored_unique_buoys_strictly_new": 68,
  "total_unique_buoys_seen_9days": 294,
  "unique_buoys_dropped_pre_t0": 30,
  "unique_buoys_passing_pre_t0": 264
}
```
