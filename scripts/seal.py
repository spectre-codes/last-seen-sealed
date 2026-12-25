#!/usr/bin/env python3
"""
Seal forward 24-hour predictions for all passing active NOAA OSMC drifting buoys.
Never overwrites an existing round. Refuses to seal if any t_target is < 18h after seal time.
"""

import argparse
import hashlib
import json
import math
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.io_utils import (
    DATA_DIR,
    OM_FORECAST_URL,
    ROUNDS_DIR,
    current_git_commit,
    fetch_open_meteo_forecast_wind_batch,
    fetch_open_meteo_marine_batch,
    fetch_osmc_drifters,
    file_sha256,
    iso_z,
    make_session,
    rebuild_index_and_regions,
    utc_now,
)
from src.model import (
    FROZEN_CONFIG,
    STENCIL_DEG,
    classify_basin,
    haversine_km,
    parse_iso,
    predict_case,
    predict_next_method_1,
    wrap_lon,
)

# Pre-registered filters (matching validation/fetch_buoys_and_env.py, pre-t0 ONLY)
LOOKBACK_H = 32.0
MAX_FIX_AGE_H = 5.0
PRIOR_TOL_H = 3.0
MIN_PRIOR_DT_H = 20.0
MAX_PRIOR_DT_H = 28.0
MAX_LAT_ABS = 65.0
MIN_PRIOR_DISP_KM_24H = 1.5
MAX_PRIOR_SPEED_MS = 3.0
MIN_LEAD_TIME_H = 18.0
MIN_SLOT_SPACING_H = 4.0  # Prevent local timer and GitHub Actions from both sealing the same slot
MAX_CASES_CAP = 200
OM_BATCH_COORDS = 25


def check_no_duplicate_slot(now_dt: datetime, rounds_dir: Path = ROUNDS_DIR) -> Optional[str]:
    """Return existing round_id if a round was already sealed within MIN_SLOT_SPACING_H hours."""
    if not rounds_dir.exists():
        return None
    for rf in sorted(rounds_dir.glob("*.json")):
        try:
            rdata = json.loads(rf.read_text(encoding="utf-8"))
            prev_dt = parse_iso(rdata["sealed_at"])
            if abs((now_dt - prev_dt).total_seconds()) < MIN_SLOT_SPACING_H * 3600:
                return rdata["round_id"]
        except Exception:
            continue
    return None


def select_live_candidates(
    rows: List[Tuple[str, str, float, float]],
    now_dt: datetime,
    round_id: str,
) -> Tuple[List[dict], Dict[str, int]]:
    drop_log: Counter = Counter()
    by_pid: Dict[str, List[Tuple[datetime, float, float]]] = defaultdict(list)
    for pid, ts, lat, lon in rows:
        try:
            dt = parse_iso(ts)
        except Exception:
            continue
        if dt <= now_dt:
            by_pid[pid].append((dt, lat, lon))

    drop_log["total_unique_buoys_seen"] = len(by_pid)
    passed: List[dict] = []

    for pid, obs in by_pid.items():
        obs.sort(key=lambda x: x[0])
        t0_dt, lat0, lon0 = obs[-1]

        age_h = (now_dt - t0_dt).total_seconds() / 3600.0
        if age_h > MAX_FIX_AGE_H:
            drop_log["latest_fix_older_than_5h"] += 1
            continue

        if abs(lat0) > MAX_LAT_ABS:
            drop_log["polar_lat_gt_65"] += 1
            continue

        t_prev_target = t0_dt - timedelta(hours=24)
        prev_cands = [o for o in obs if abs((o[0] - t_prev_target).total_seconds()) <= PRIOR_TOL_H * 3600]
        if not prev_cands:
            drop_log["missing_prior_24h_fix"] += 1
            continue
        t_prev, lat_prev, lon_prev = min(prev_cands, key=lambda o: abs((o[0] - t_prev_target).total_seconds()))

        dt_prior_h = (t0_dt - t_prev).total_seconds() / 3600.0
        if not (MIN_PRIOR_DT_H <= dt_prior_h <= MAX_PRIOR_DT_H):
            drop_log["bad_prior_dt_interval"] += 1
            continue

        prior_dist_km = haversine_km(lat_prev, lon_prev, lat0, lon0)
        prior_disp_24h_km = prior_dist_km * (24.0 / dt_prior_h)
        prior_speed_ms = (prior_dist_km * 1000.0) / (dt_prior_h * 3600.0)

        if prior_disp_24h_km < MIN_PRIOR_DISP_KM_24H:
            drop_log["stuck_before_t0_lt_1.5km_day"] += 1
            continue
        if prior_speed_ms > MAX_PRIOR_SPEED_MS:
            drop_log["pre_t0_gps_jump_gt_3ms"] += 1
            continue

        t_target_dt = t0_dt + timedelta(hours=24)
        passed.append({
            "platform_code": pid,
            "basin": classify_basin(lat0, lon0),
            "t0": iso_z(t0_dt),
            "t0_dt": t0_dt,
            "lat0": round(lat0, 5),
            "lon0": round(lon0, 5),
            "t_target": iso_z(t_target_dt),
            "t_target_dt": t_target_dt,
            "prior_disp_24h_km": round(prior_disp_24h_km, 3),
        })

    drop_log["passed_pre_t0_filters"] = len(passed)

    if len(passed) > MAX_CASES_CAP:
        passed.sort(
            key=lambda c: hashlib.sha256(f"{round_id}:{c['platform_code']}".encode("utf-8")).hexdigest()
        )
        drop_log["dropped_over_200_cap"] = len(passed) - MAX_CASES_CAP
        passed = passed[:MAX_CASES_CAP]

    passed.sort(key=lambda c: c["platform_code"])
    return passed, dict(sorted(drop_log.items()))


def verify_min_lead_time(cases: List[dict], sealed_at: datetime) -> None:
    """Hard refusal: every t_target MUST be at least 18 hours after sealed_at."""
    for c in cases:
        lead_h = (parse_iso(c["t_target"]) - sealed_at).total_seconds() / 3600.0
        if lead_h < MIN_LEAD_TIME_H:
            raise RuntimeError(
                f"REFUSED TO SEAL: case {c['platform_code']} has lead time {lead_h:.2f}h < {MIN_LEAD_TIME_H}h "
                f"(t_target={c['t_target']}, sealed_at={iso_z(sealed_at)})"
            )


def fetch_currents_and_waves(
    session,
    candidates: List[dict],
    drop_log: Dict[str, int],
) -> Tuple[List[dict], int, dict]:
    if not candidates:
        return [], 0, {}

    min_t0 = min(c["t0_dt"] for c in candidates)
    max_tt = max(c["t_target_dt"] for c in candidates)
    start_date = (min_t0 - timedelta(hours=2)).strftime("%Y-%m-%d")
    end_date = (max_tt + timedelta(hours=2)).strftime("%Y-%m-%d")

    stencil_offsets = [
        ("C", 0.0, 0.0),
        ("N", STENCIL_DEG, 0.0),
        ("S", -STENCIL_DEG, 0.0),
        ("E", 0.0, STENCIL_DEG),
        ("W", 0.0, -STENCIL_DEG),
    ]

    m_lats, m_lons, m_meta = [], [], []
    w_lats, w_lons, w_pids = [], [], []

    for c in candidates:
        lat0, lon0 = c["lat0"], c["lon0"]
        cos_lat = max(math.cos(math.radians(lat0)), 0.25)
        for tag, dlat, dlon_eq in stencil_offsets:
            slat = max(-85.0, min(85.0, lat0 + dlat))
            slon = wrap_lon(lon0 + dlon_eq / cos_lat)
            m_lats.append(slat)
            m_lons.append(slon)
            m_meta.append((c["platform_code"], tag, round(slat, 4), round(slon, 4)))
        w_lats.append(lat0)
        w_lons.append(lon0)
        w_pids.append(c["platform_code"])

    marine_by_pid: Dict[str, Dict[str, dict]] = {c["platform_code"]: {} for c in candidates}
    waves_by_pid: Dict[str, dict] = {}
    wind_raw_by_pid: Dict[str, dict] = {}
    total_429 = 0

    # Batch currents (25 coords per request = 5 buoys)
    for i in range(0, len(m_lats), OM_BATCH_COORDS):
        items, n429 = fetch_open_meteo_marine_batch(
            session,
            m_lats[i:i + OM_BATCH_COORDS],
            m_lons[i:i + OM_BATCH_COORDS],
            start_date,
            end_date,
            "ocean_current_velocity,ocean_current_direction",
        )
        total_429 += n429
        for (pid, tag, slat, slon), item in zip(m_meta[i:i + OM_BATCH_COORDS], items):
            h = item.get("hourly", {})
            marine_by_pid[pid][tag] = {
                "lat": slat,
                "lon": slon,
                "time": h.get("time", []),
                "vel_kmh": h.get("ocean_current_velocity", []),
                "dir_deg": h.get("ocean_current_direction", []),
            }
        time.sleep(0.8)

    # Batch waves at centre only (25 buoys per request)
    for i in range(0, len(w_lats), OM_BATCH_COORDS):
        items, n429 = fetch_open_meteo_marine_batch(
            session,
            w_lats[i:i + OM_BATCH_COORDS],
            w_lons[i:i + OM_BATCH_COORDS],
            start_date,
            end_date,
            "wave_height,wave_direction,wave_period",
        )
        total_429 += n429
        for pid, item in zip(w_pids[i:i + OM_BATCH_COORDS], items):
            h = item.get("hourly", {})
            waves_by_pid[pid] = {
                "time": h.get("time", []),
                "height": h.get("wave_height", []),
                "direction": h.get("wave_direction", []),
                "period": h.get("wave_period", []),
            }
        time.sleep(0.8)

    # Batch 10m wind forecast at centre (25 buoys per request) for next-method-1
    for i in range(0, len(w_lats), OM_BATCH_COORDS):
        items, n429 = fetch_open_meteo_forecast_wind_batch(
            session,
            w_lats[i:i + OM_BATCH_COORDS],
            w_lons[i:i + OM_BATCH_COORDS],
            start_date,
            end_date,
        )
        total_429 += n429
        for pid, item in zip(w_pids[i:i + OM_BATCH_COORDS], items):
            wind_raw_by_pid[pid] = item
        time.sleep(0.8)

    sealed_cases: List[dict] = []
    sealed_wind_raw: Dict[str, dict] = {}
    null_current_drops = 0
    null_wind_omits = 0

    for c in candidates:
        pid = c["platform_code"]
        t0_dt = c["t0_dt"]
        tt_dt = c["t_target_dt"]
        h_start = t0_dt.replace(minute=0, second=0, microsecond=0)
        h_end = (tt_dt + timedelta(minutes=59, seconds=59)).replace(minute=0, second=0, microsecond=0)

        req_hours = []
        cur = h_start
        while cur <= h_end:
            req_hours.append(cur.strftime("%Y-%m-%dT%H:00"))
            cur += timedelta(hours=1)

        m_center = marine_by_pid[pid]["C"]
        c_idx = {ts: idx for idx, ts in enumerate(m_center["time"])}
        if any(
            (c_idx.get(h) is None)
            or (m_center["vel_kmh"][c_idx[h]] is None)
            or (m_center["dir_deg"][c_idx[h]] is None)
            for h in req_hours
        ):
            null_current_drops += 1
            continue

        stencil_clean = {}
        coastal_nulls = []
        for tag in ("C", "N", "S", "E", "W"):
            mt = marine_by_pid[pid][tag]
            mt_idx = {ts: idx for idx, ts in enumerate(mt["time"])}
            if all(
                (mt_idx.get(h) is not None)
                and (mt["vel_kmh"][mt_idx[h]] is not None)
                and (mt["dir_deg"][mt_idx[h]] is not None)
                for h in req_hours
            ):
                stencil_clean[tag] = {
                    "lat": mt["lat"],
                    "lon": mt["lon"],
                    "vel_kmh": [float(mt["vel_kmh"][mt_idx[h]]) for h in req_hours],
                    "dir_deg": [float(mt["dir_deg"][mt_idx[h]]) for h in req_hours],
                }
            else:
                coastal_nulls.append(tag)

        # Waves at nearest hour to t0 (null if any wave field is missing)
        w_obj: Optional[dict] = None
        w_raw = waves_by_pid.get(pid)
        if w_raw:
            t0_round_h = (t0_dt + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
            w_key = t0_round_h.strftime("%Y-%m-%dT%H:00")
            w_idx = {ts: idx for idx, ts in enumerate(w_raw["time"])}
            wi = w_idx.get(w_key)
            if wi is not None:
                wh = w_raw["height"][wi]
                wd = w_raw["direction"][wi]
                wp = w_raw["period"][wi]
                if wh is not None and wd is not None and wp is not None:
                    w_obj = {
                        "height_m": round(float(wh), 2),
                        "direction_from_deg": round(float(wd), 1),
                        "period_s": round(float(wp), 2),
                    }

        pred = predict_case(
            c["lat0"], c["lon0"], req_hours, stencil_clean, c["t0"], c["t_target"]
        )

        # next-method-1 prediction using unchanged new_method.predict() + Open-Meteo forecast wind
        wind_item = wind_raw_by_pid.get(pid)
        if wind_item is not None:
            sealed_wind_raw[pid] = wind_item
            wh = wind_item.get("hourly", {})
            nm1 = predict_next_method_1(
                c["lat0"],
                c["lon0"],
                req_hours,
                stencil_clean,
                c["t0"],
                wh.get("time", []),
                wh.get("wind_speed_10m", []),
                wh.get("wind_direction_10m", []),
            )
            if nm1 is not None:
                pred["alt_predictions"]["next-method-1"] = nm1
            else:
                null_wind_omits += 1
        else:
            null_wind_omits += 1

        sealed_cases.append({
            "case_id": "",  # filled once round_id is finalized
            "platform_code": pid,
            "basin": c["basin"],
            "t0": c["t0"],
            "lat0": c["lat0"],
            "lon0": c["lon0"],
            "t_target": c["t_target"],
            "lat_pred": pred["lat_pred"],
            "lon_pred": pred["lon_pred"],
            "alt_predictions": pred["alt_predictions"],
            "hours_utc": req_hours,
            "marine_stencil": stencil_clean,
            "coastal_stencil_nulls": coastal_nulls,
            "waves": w_obj,
        })

    drop_log["open_meteo_null_marine_current"] = null_current_drops
    drop_log["open_meteo_null_wind_omitted_next_method_1"] = null_wind_omits
    drop_log["final_sealed_cases"] = len(sealed_cases)
    wind_bundle = {
        "source_url": OM_FORECAST_URL,
        "params_template": {
            "hourly": "wind_speed_10m,wind_direction_10m",
            "wind_speed_unit": "ms",
            "start_date": start_date,
            "end_date": end_date,
            "timezone": "UTC",
        },
        "by_platform_code": sealed_wind_raw,
    }
    return sealed_cases, total_429, wind_bundle


def write_github_outputs(kv: Dict[str, str]) -> None:
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            for k, v in kv.items():
                f.write(f"{k}={v}\n")


def main():
    parser = argparse.ArgumentParser(description="Seal a new round of 24-hour NOAA buoy predictions.")
    parser.add_argument("--dry-run", action="store_true", help="Run fetch/predict without writing data/ files.")
    parser.add_argument("--allow-duplicate-slot", action="store_true", help="Bypass 4-hour same-slot guard.")
    args = parser.parse_args()

    session = make_session()
    fetch_start = utc_now()
    print(f"=== LAST SEEN SEAL START ({iso_z(fetch_start)}) ===", flush=True)

    if not args.dry_run and not args.allow_duplicate_slot:
        dup_id = check_no_duplicate_slot(fetch_start)
        if dup_id is not None:
            print(
                f"SKIP: round {dup_id} was already sealed within {MIN_SLOT_SPACING_H:.0f}h "
                f"(preventing duplicate local/GitHub seal in the same slot).",
                flush=True,
            )
            write_github_outputs({"skipped": "true", "existing_round_id": dup_id})
            return

    rows, used_url = fetch_osmc_drifters(
        session,
        fetch_start - timedelta(hours=LOOKBACK_H),
        fetch_start,
    )
    print(f"Fetched {len(rows)} OSMC rows from {used_url}", flush=True)

    provisional_id = fetch_start.strftime("%Y-%m-%dT%H-%MZ")
    candidates, drop_log = select_live_candidates(rows, fetch_start, provisional_id)
    print(f"Candidates passing pre-t0 filters: {len(candidates)} | drop_log={drop_log}", flush=True)
    if not candidates:
        raise RuntimeError(f"0 drifting buoys passed pre-t0 filters (drop_log={drop_log}). Sealing nothing.")

    cases, total_429, wind_bundle = fetch_currents_and_waves(session, candidates, drop_log)
    n_nm1 = sum(1 for c in cases if "next-method-1" in (c.get("alt_predictions") or {}))
    print(f"Final valid cases: {len(cases)} (next-method-1: {n_nm1}, Open-Meteo 429 retries: {total_429})", flush=True)
    if not cases:
        raise RuntimeError("0 valid cases after Open-Meteo current check. Sealing nothing.")

    sealed_at = utc_now()
    round_id = sealed_at.strftime("%Y-%m-%dT%H-%MZ")
    round_path = ROUNDS_DIR / f"{round_id}.json"
    if round_path.exists():
        raise RuntimeError(f"REFUSED TO OVERWRITE existing round file: {round_path}")

    # Hard check: EVERY t_target must be >= 18 hours after sealed_at
    verify_min_lead_time(cases, sealed_at)

    for c in cases:
        c["case_id"] = f"{round_id}:{c['platform_code']}"

    round_obj = {
        "schema": "last-seen-round/1",
        "round_id": round_id,
        "sealed_at": iso_z(sealed_at),
        "code_commit": current_git_commit(),
        "config": FROZEN_CONFIG,
        "drop_log": drop_log,
        "open_meteo_429_hits": total_429,
        "cases": cases,
    }

    t_target_min = min(c["t_target"] for c in cases)
    t_target_max = max(c["t_target"] for c in cases)

    if args.dry_run:
        print(
            f"[DRY-RUN OK] round_id={round_id} n_cases={len(cases)} next_method_1={n_nm1} "
            f"sealed_at={iso_z(sealed_at)} t_target_min={t_target_min} t_target_max={t_target_max}"
        )
        return

    ROUNDS_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = round_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(round_obj, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(round_path)

    # Save raw Open-Meteo wind forecast responses in the round's folder (data/rounds/<round_id>/wind_raw.json)
    round_folder = ROUNDS_DIR / round_id
    round_folder.mkdir(parents=True, exist_ok=True)
    wind_bundle["round_id"] = round_id
    wind_bundle["sealed_at"] = iso_z(sealed_at)
    wind_raw_path = round_folder / "wind_raw.json"
    wind_tmp = wind_raw_path.with_suffix(".json.tmp")
    wind_tmp.write_text(json.dumps(wind_bundle, indent=2) + "\n", encoding="utf-8")
    wind_tmp.replace(wind_raw_path)

    sha = file_sha256(round_path)
    rebuild_index_and_regions(DATA_DIR, now_dt=sealed_at)

    rel_path = f"data/rounds/{round_id}.json"
    print(
        f"SEALED OK: {rel_path}\n"
        f"  round_id     : {round_id}\n"
        f"  n_cases      : {len(cases)}\n"
        f"  next_method_1: {n_nm1}\n"
        f"  wind_raw     : data/rounds/{round_id}/wind_raw.json\n"
        f"  sealed_at    : {iso_z(sealed_at)}\n"
        f"  t_target_min : {t_target_min}\n"
        f"  t_target_max : {t_target_max}\n"
        f"  sha256       : {sha}\n"
        f"  429_hits     : {total_429}",
        flush=True,
    )
    write_github_outputs({
        "round_id": round_id,
        "round_file": rel_path,
        "sha256": sha,
        "n_cases": str(len(cases)),
        "sealed_at": iso_z(sealed_at),
        "t_target_min": t_target_min,
        "t_target_max": t_target_max,
    })


if __name__ == "__main__":
    main()
