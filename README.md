# last-seen-sealed

Public, cryptographically timestamped forward 24-hour drift predictions for real NOAA OSMC drifting buoys, scored automatically once satellite positions arrive.

Every sealed round is timestamped **before** any target buoy finishes its 24-hour drift (`t_target >= sealed_at + 18h`). Git commit dates can be backdated and are never relied on as proof of time.

## What has come out so far

**The first round, `2026-12-24T19-47Z`, is fully scored: 105 of 105 buoys (26 December 2026).** With the same 120 km of fuel, travel paid, the search from the app's prediction found 48 and the search from the last seen point 32. The median miss is 15.7 km for the app and 19.5 km for the last seen point. Data: [data/scores/2026-12-24T19-47Z.json](data/scores/2026-12-24T19-47Z.json). For the state of the later rounds see [data/index.json](data/index.json).

**A check that failed.** On 25 December 2026 the same model ran on 68 buoys that had never been used before, on 8 days of 2026. This was no sealed round: the days were already past. With travel paid, **the app found 16 and the last seen point 18** (95% range of the difference: -11.45 to 20.01 points). Without the cost of the trip it is 22 against 18 (-3.33 to 18.52). Both ranges include zero, and the result file marks the main claim as failed. The [plan](research/new_days/PREREG.md) was written before the data was downloaded. It asked for the result whatever it says, but set no pass mark for this comparison; the mark comes from the test script. 68 buoys are a small sample. The 2022 test in [last-seen](https://github.com/spectre-codes/last-seen) is much larger: 23,338 drifts. Data: [research/new_days/results.json](https://github.com/spectre-codes/last-seen-sealed/blob/main/research/new_days/results.json), under `strictly_new_buoys`. The same file also counts 264 buoys, but most of them had been used before, so that count is no new evidence.

## How anyone can verify a sealed round

Check `data/index.json` for a round's `sha256`, `proofs`, and `attestation_url`.

### A. Rounds sealed locally (RFC 3161 + OpenTimestamps; `attestation_url` is `null`)

Locally sealed rounds carry two independent, account-free cryptographic proofs stored directly beside `data/rounds/<round_id>.json`. Only the file's SHA-256 hash is sent to either service. Local rounds do **not** claim a GitHub Attestation.

1. **Verify the RFC 3161 trusted timestamp (`.tsr`, issued by `freetsa.org`):**
   ```bash
   openssl ts -verify \
     -data data/rounds/2026-12-24T19-47Z.json \
     -in data/rounds/2026-12-24T19-47Z.json.tsr \
     -CAfile certs/freetsa/cacert.pem \
     -untrusted certs/freetsa/tsa.crt

   # Inspect the signed SHA-256 digest and GMT timestamp inside the token:
   openssl ts -reply -in data/rounds/2026-12-24T19-47Z.json.tsr -text
   ```
   Expected result: `Verification: OK`, and `Time stamp:` strictly at least 18 hours before `t_target_min` in `data/index.json`. Changing a single byte in the round file produces `Verification: FAILED (message imprint mismatch)`.

2. **Verify the OpenTimestamps proof (`.ots`, anchored to the Bitcoin blockchain):**
   ```bash
   # Only for a new round, ~1-2 hours after stamping. The first three rounds are already confirmed:
   ots upgrade data/rounds/2026-12-24T19-47Z.json.ots

   # Inspect the committed SHA-256 hash and calendar attestations:
   ots info data/rounds/2026-12-24T19-47Z.json.ots

   # Verify against the exact round file (passes after Bitcoin block confirmation):
   ots verify data/rounds/2026-12-24T19-47Z.json.ots
   ```
   Changing a single byte in the round file immediately fails with `File does not match original!`.

### B. Rounds sealed by GitHub Actions (Sigstore / GitHub Attestation)

Once GitHub Actions workflows are enabled on `spectre-codes/last-seen-sealed`, rounds sealed by `.github/workflows/seal.yml` carry a non-null `attestation_url` signed with `actions/attest@v4` and can be verified on a fresh clone with:

```bash
git clone https://github.com/spectre-codes/last-seen-sealed.git
cd last-seen-sealed
gh attestation verify data/rounds/<round_id>.json --repo spectre-codes/last-seen-sealed
```

## Frozen prediction model

All rounds use the exact model copied unchanged from the blind 173-buoy validation:
- Spatial 5-point stencil (`C, N, S, E, W` at `±0.35°`; E/W longitude offset `0.35 / max(cos(lat), 0.25)`) from Open-Meteo Marine forecast currents (`ocean_current_velocity`, `ocean_current_direction`, MeteoFrance SMOC).
- 48-step RK2 midpoint integration, `alpha_c = 1.15`, `alpha_w = 0.0`, `theta_w = 0.0`.
- Equal-fuel scoring (`120 km` tank, `2 km` sight each side, `4 km` track spacing):
  - **(a)** expanding square from last seen.
  - **(b)** expanding square from the predicted drift point, **travel paid** from the last seen point (`transit_adjusted_track`).
- Extra reference predictions stored in `alt_predictions` and scored in `alt_scores` (exact same `120 km` travel-paid tank):
  - `plain_current`: same spatial RK2 model with `alpha_c = 1.0`.
  - `part_way_75`: start point plus `0.75` of the main predicted drift vector.
  - The main prediction (`alpha_c = 1.15`, 100% drift) remains the sole headline model regardless of live results.

Full JSON schema and real examples are documented in [SCHEMA.md](SCHEMA.md).

## Scoring & schedule rules

- Sealing runs at `05:17` and `17:17` UTC (either via the local `systemd` user timer with `Persistent=false` or via `.github/workflows/seal.yml`, never both in the same 4-hour slot). Missed seal slots are **never** backdated or filled in late.
- Scoring runs every 3 hours (`47 */3 * * *` UTC; local `systemd` timer uses `Persistent=true` so if the laptop was off it catches up from the NOAA archive).
- Each buoy is scored independently as soon as its `t_target` is 3 hours past:
  1. Linear interpolation between two fixes straddling `t_target` if both are within 2 hours.
  2. Otherwise, only once `t_target` is 6 hours past, nearest fix within 1 hour.
  3. Otherwise stays `pending`; 48 hours after `t_target` it permanently becomes `no_fix`.
  4. Once `scored` or `no_fix`, a case is never recomputed.
- `data/index.json` (`totals`) and `data/regions.json` (`classify_basin`) count each buoy **at most once per UTC day** (its earliest round that UTC day). Basins with fewer than 20 distinct buoys carry `"status": "not enough data"`.

## Local systemd timer control

Unit files live in `systemd/`. To check or stop the local timers:

```bash
systemctl --user list-timers "last-seen-*"
systemctl --user disable --now last-seen-seal.timer last-seen-score.timer
```

## Proposing a new predictor (Pull Requests)

Another team can propose an alternative drift or search predictor by Pull Request:

1. Fork this repository and add your predictor cleanly (for example under `src/predictors/<name>.py`) with unit tests reproducing the 173-buoy validation or adding an entry under `alt_predictions` without changing existing schema fields or the main headline model.
2. Open a Pull Request stating exact inputs, frozen settings, and offline test results.
3. **Security & review policy:** Every Pull Request is **reviewed by hand** before merge. Pull Request code is **never** executed by any GitHub Actions workflow with `contents: write`, `attestations: write`, `artifact-metadata: write`, or `id-token: write` permissions (no `pull_request_target` signing or pushing of untrusted code). Only hand-reviewed code merged into `main` runs under `seal.yml` and `score.yml`.

## Data credits & limits

- Buoy positions: NOAA OSMC drifting buoys (`DRIFTING BUOYS (GENERIC)`).
- Marine currents (MeteoFrance SMOC) and waves: [Open-Meteo Marine API](https://open-meteo.com/en/docs/marine-weather-api) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)). Open-Meteo's own words for these sources: "MeteoFrance MFWAM waves, SMOC currents and tides, and sea surface temperature: generated using E.U. Copernicus Marine Service Information (https://doi.org/10.48670/moi-00017, https://doi.org/10.48670/moi-00016)".
- Wind forecasts for `next-method-1`: Open-Meteo Forecast API (CC BY 4.0).
- Tested on drifting buoys, not boats. Sealed rounds use live forecast currents rather than past currents and may perform worse than the 173-buoy historical test.

## License

MIT — see [LICENSE](LICENSE).
