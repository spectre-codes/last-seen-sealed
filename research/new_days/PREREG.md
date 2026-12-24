# Pre-Registration: Job 2 — Two Ideas Tested Once on 9 New 2026 Days

Committed **before** downloading any buoy or Open-Meteo data for these 9 dates. Rules copied unchanged from `prompts/2_ANTIGRAVITY_SEALED.md`.

## 1. Frozen Dataset & Split Rules
- **New days (9 dates, 2026 only):** `2026-06-28`, `2026-07-28`, `2026-08-28`, `2026-09-20`, `2026-10-05`, `2026-10-28`, `2026-11-18`, `2026-12-02`, `2026-12-20`.
- **Start time:** `00:00 UTC` on each day.
- **Filters (exact same pre-`t0` filters as `validation/fetch_buoys_and_env.py`):**
  - `platform_type="DRIFTING BUOYS (GENERIC)"` from NOAA OSMC real-time feed.
  - Fix within `±2.0h` of `t0` (`00:00 UTC`), prior fix within `±3.0h` of `t_start - 24h` (`dt_prior_h` in `[20, 28]`), truth fix within `±2.0h` of `t_start + 24h` (`dt_fcst_h` in `[22, 26]`).
  - `|lat0| <= 65.0`.
  - Pre-`t0` movement only: `prior_disp_24h_km >= 1.5 km/day` and `prior_speed_ms <= 3.0 m/s`.
  - Open-Meteo Marine centre currents strictly non-null across `[floor(t_start), ceil(t_end)]` (zero simulated fills).
- **Buoy selection & deduplication:**
  - Use **all** buoys that pass, from both earlier hash groups.
  - For scoring, **each buoy counts once**: if a buoy passes on several of the 9 days, keep the single day with the lowest `SHA-256(platform_code + ":" + day)`.
- **Dual reporting:** Report every metric **twice**:
  1. **All passing buoys** across the 9 new days.
  2. **Strictly-new buoys** that appear in **neither** the earlier 55 Tune buoys nor the earlier 173 Test buoys (checked directly against `validation/real_buoy_dataset_2026.json`).
- **Frozen drift model:** `use_spatial=True`, `alpha_c=1.15`, `alpha_w=0.0`, `theta_w=0.0`, `n_steps=48`, 5-point `±0.35°` spatial stencil (copied unchanged in `src/model.py`).
- **Open-Meteo budget:** Estimate total coordinate calls first, stay strictly under `6,000` calls/day (sharing quota with Job 1), cache everything in `research/new_days/cache/`.

## 2. Pre-Registered Hypotheses & Pass Gates

### Baseline: `(a)` vs `(b)` (Fresh Check of Main Claim)
- Equal fuel `120.0 km`, sight radius `2.0 km` each side, track spacing `4.0 km`.
- **(a)** Expanding square from last seen `(0, 0)`.
- **(b)** Expanding square from 100% predicted drift point (reported both as exact `evaluate_last_seen.py` primary and travel-paid `transit_adjusted_track`).
- Report exact result whatever it says (including day-resampled 95% CI and per-buoy paired 95% CI).

### Idea 1: Part-Way Start (`0.75` of Predicted Drift)
- Centre the 120 km expanding square at **`0.75`** of the main predicted drift vector (`0.75 * x_pred, 0.75 * y_pred`). **Do not try any other fraction.**
- **PASS rule:** Finds strictly more buoys than `(b)` **AND** the 95% confidence interval of the gain (`found_idea1 - found_b`), **resampled by day** (cluster bootstrap over the 9 days), is strictly **above zero** (`CI_low > 0`).

### Idea 2: Nearby Buoys Correct the Model
- For target buoy `i` on day `D`, find all other valid buoys `j != i` from the **same day `D`** within **`150.0 km`** of `(lat0_i, lon0_i)` (never using target `i`'s own data).
- For each neighbour `j`:
  - `E_j = true_drift_j - pred_drift_j` in km East and km North (computed in target/local km).
  - Weight `w_j = exp(-(distance_km / 50.0)^2 / 2.0)`.
- Corrected drift vector for target `i`:
  - `corrected = pred_i + sum(w_j * E_j) / (sum(w_j) + 0.5)`.
- **Evaluation subset:** Judge Idea 2 **only** on scored targets that have at least one valid same-day neighbour within **`100.0 km`**. Report exact count of targets with a neighbour within `100 km`.
- **PASS rule:** Average miss falls (`mean(miss_b) - mean(miss_idea2) > 0`), with the 95% confidence interval of average miss reduction **resampled by day** strictly **above zero** (`CI_low > 0`), **AND** search finds do **not** go down (`found_idea2 >= found_b`).

## 3. Stopping & Honesty Rules
- If the 9 days yield too few cases to decide (especially for Idea 2's 100 km neighbour subset), write **"not enough data"**.
- **Do not** add extra days or change settings after seeing results.
- Nothing from Idea 1 or Idea 2 enters the app until the user approves it.
