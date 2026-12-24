#!/usr/bin/env python3
"""
Job 2: Pre-registered blind test on 9 new 2026 days.
Follows research/new_days/PREREG.md strictly without changing dates, filters, or rules.

Tests:
  - Baseline: (a) square at last seen vs (b) square at 100% drift (120 km, 2 km sight, 4 km spacing)
  - Idea 1: part-way start at 0.75 of predicted drift (no other values tried)
  - Idea 2: same-day nearby buoy error correction (neighbours within 150 km; judged ONLY on targets with a neighbour within 100 km)
Reports every result TWICE: (1) all passing buoys, (2) strictly-new buoys (in neither earlier 55 nor 173).
"""

import csv
import hashlib
import json
import math
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.io_utils import (
    fetch_open_meteo_marine_batch,
    fetch_osmc_drifters,
    iso_z,
    make_session,
)
from src.model import (
    FUEL_KM,
    R_SIGHT_KM,
    STENCIL_DEG,
    TRACK_SPACING_KM,
    classify_basin,
    expanding_square_track,
    haversine_km,
    latlon_to_xy_km,
    parse_iso,
    point_to_polyline_dist,
    predict_case,
    transit_adjusted_track,
    wrap_lon,
    xy_km_to_latlon,
)

OUT_DIR = Path(__file__).resolve().parent
CACHE_DIR = OUT_DIR / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

VAL_DATASET_PATH = ROOT.parent / "validation" / "real_buoy_dataset_2026.json"

NEW_DAYS = [
    "2026-06-28",
    "2026-07-28",
    "2026-08-28",
    "2026-09-20",
    "2026-10-05",
    "2026-10-28",
    "2026-11-18",
    "2026-12-02",
    "2026-12-20",
]

# Pre-registered filters (identical to validation/fetch_buoys_and_env.py)
MAX_LAT_ABS = 65.0
FIX_TOL_H = 2.0
PRIOR_TOL_H = 3.0
MIN_PRIOR_DISP_KM_24H = 1.5
MAX_PRIOR_SPEED_MS = 3.0
OM_BATCH_COORDS = 25
MAX_OM_COORDS_BUDGET = 5000  # Keep strictly under 6,000/day shared with Job 1
NEIGHBOUR_USE_KM = 150.0
NEIGHBOUR_EVAL_KM = 100.0
NEIGHBOUR_SCALE_KM = 50.0
NEIGHBOUR_REG = 0.5
RNG_SEED = 20261225


def stable_hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def load_earlier_buoy_ids() -> Set[str]:
    ds = json.loads(VAL_DATASET_PATH.read_text(encoding="utf-8"))
    ids = {c["platform_code"] for c in ds["tune"]} | {c["platform_code"] for c in ds["test"]}
    print(f"Loaded {len(ids)} earlier buoy IDs (55 tune + 173 test = {len(ds['tune'])} + {len(ds['test'])})", flush=True)
    return ids


def fetch_osmc_day(session, day_str: str) -> List[Tuple[str, str, float, float]]:
    cpath = CACHE_DIR / f"osmc_{day_str}.json"
    if cpath.exists():
        return json.loads(cpath.read_text(encoding="utf-8"))

    t0 = datetime.fromisoformat(f"{day_str}T00:00:00+00:00")
    slices = [
        ("prev", t0 - timedelta(hours=27), t0 - timedelta(hours=21)),
        ("t0",   t0 - timedelta(hours=2),  t0 + timedelta(hours=2)),
        ("end",  t0 + timedelta(hours=22), t0 + timedelta(hours=26)),
    ]
    rows: List[Tuple[str, str, float, float]] = []
    for label, a, b in slices:
        print(f"  [OSMC] {day_str} {label} ...", flush=True)
        part, _ = fetch_osmc_drifters(session, a, b)
        rows.extend(part)
        time.sleep(0.3)

    cpath.write_text(json.dumps(rows), encoding="utf-8")
    return rows


def extract_day_passing_buoys(day_str: str, rows: List[Tuple[str, str, float, float]], drop_log: Counter) -> List[dict]:
    t0_nom = datetime.fromisoformat(f"{day_str}T00:00:00+00:00")
    by_pid: Dict[str, List[Tuple[datetime, float, float]]] = defaultdict(list)
    for pid, ts, lat, lon in rows:
        try:
            by_pid[pid].append((parse_iso(ts), lat, lon))
        except Exception:
            continue

    passing = []
    for pid, obs in by_pid.items():
        obs.sort(key=lambda x: x[0])

        t0_cands = [o for o in obs if abs((o[0] - t0_nom).total_seconds()) <= FIX_TOL_H * 3600]
        if not t0_cands:
            drop_log["buoy_day:missing_t0_fix"] += 1
            continue
        t_start, lat0, lon0 = min(t0_cands, key=lambda o: abs((o[0] - t0_nom).total_seconds()))

        t_prev_target = t_start - timedelta(hours=24)
        prev_cands = [o for o in obs if abs((o[0] - t_prev_target).total_seconds()) <= PRIOR_TOL_H * 3600]
        if not prev_cands:
            drop_log["buoy_day:missing_prior_fix"] += 1
            continue
        t_prev, lat_prev, lon_prev = min(prev_cands, key=lambda o: abs((o[0] - t_prev_target).total_seconds()))

        t_end_target = t_start + timedelta(hours=24)
        end_cands = [o for o in obs if abs((o[0] - t_end_target).total_seconds()) <= FIX_TOL_H * 3600]
        if not end_cands:
            drop_log["buoy_day:missing_24h_truth_fix"] += 1
            continue
        t_end, lat_true, lon_true = min(end_cands, key=lambda o: abs((o[0] - t_end_target).total_seconds()))

        dt_prior_h = (t_start - t_prev).total_seconds() / 3600.0
        dt_fcst_h = (t_end - t_start).total_seconds() / 3600.0
        if not (20.0 <= dt_prior_h <= 28.0) or not (22.0 <= dt_fcst_h <= 26.0):
            drop_log["buoy_day:bad_dt_interval"] += 1
            continue

        if abs(lat0) > MAX_LAT_ABS:
            drop_log["buoy_day:polar_lat_gt_65"] += 1
            continue

        prior_dist_km = haversine_km(lat_prev, lon_prev, lat0, lon0)
        prior_disp_24h_km = prior_dist_km * (24.0 / dt_prior_h)
        prior_speed_ms = (prior_dist_km * 1000.0) / (dt_prior_h * 3600.0)

        if prior_disp_24h_km < MIN_PRIOR_DISP_KM_24H:
            drop_log["buoy_day:stuck_before_t0_lt_1.5km_day"] += 1
            continue
        if prior_speed_ms > MAX_PRIOR_SPEED_MS:
            drop_log["buoy_day:pre_t0_gps_jump_gt_3ms"] += 1
            continue

        passing.append({
            "platform_code": pid,
            "day": day_str,
            "basin": classify_basin(lat0, lon0),
            "t_start": iso_z(t_start),
            "lat0": round(lat0, 5),
            "lon0": round(lon0, 5),
            "t_end": iso_z(t_end),
            "lat_true": round(lat_true, 5),
            "lon_true": round(lon_true, 5),
            "dt_fcst_h": round(dt_fcst_h, 3),
            "prior_disp_24h_km": round(prior_disp_24h_km, 3),
        })

    return passing


def fetch_marine_for_day(session, day_str: str, items: List[dict], drop_log: Counter) -> Tuple[Dict[str, dict], int]:
    """Fetch 5-point Open-Meteo Marine currents for needed buoys on day_str with disk cache."""
    if not items:
        return {}, 0

    key_hash = stable_hash(json.dumps(sorted((c["platform_code"], c["lat0"], c["lon0"]) for c in items)))[:12]
    cpath = CACHE_DIR / f"marine_{day_str}_{key_hash}.json"

    t0_dt = datetime.fromisoformat(f"{day_str}T00:00:00+00:00")
    start_date = (t0_dt - timedelta(days=1)).strftime("%Y-%m-%d")
    end_date = (t0_dt + timedelta(days=2)).strftime("%Y-%m-%d")
    total_429 = 0

    if cpath.exists():
        raw_map = json.loads(cpath.read_text(encoding="utf-8"))
    else:
        stencil_offsets = [
            ("C", 0.0, 0.0),
            ("N", STENCIL_DEG, 0.0),
            ("S", -STENCIL_DEG, 0.0),
            ("E", 0.0, STENCIL_DEG),
            ("W", 0.0, -STENCIL_DEG),
        ]
        m_lats, m_lons, m_meta = [], [], []
        for c in items:
            lat0, lon0 = c["lat0"], c["lon0"]
            cos_lat = max(math.cos(math.radians(lat0)), 0.25)
            for tag, dlat, dlon_eq in stencil_offsets:
                slat = max(-85.0, min(85.0, lat0 + dlat))
                slon = wrap_lon(lon0 + dlon_eq / cos_lat)
                m_lats.append(slat)
                m_lons.append(slon)
                m_meta.append((c["platform_code"], tag, round(slat, 4), round(slon, 4)))

        raw_map = {c["platform_code"]: {} for c in items}
        for i in range(0, len(m_lats), OM_BATCH_COORDS):
            res, n429 = fetch_open_meteo_marine_batch(
                session,
                m_lats[i:i + OM_BATCH_COORDS],
                m_lons[i:i + OM_BATCH_COORDS],
                start_date,
                end_date,
                "ocean_current_velocity,ocean_current_direction",
            )
            total_429 += n429
            for (pid, tag, slat, slon), it in zip(m_meta[i:i + OM_BATCH_COORDS], res):
                h = it.get("hourly", {})
                raw_map[pid][tag] = {
                    "lat": slat,
                    "lon": slon,
                    "time": h.get("time", []),
                    "vel_kmh": h.get("ocean_current_velocity", []),
                    "dir_deg": h.get("ocean_current_direction", []),
                }
            time.sleep(1.2)
        cpath.write_text(json.dumps(raw_map), encoding="utf-8")

    # Validate non-null centre currents and predict
    predicted: Dict[str, dict] = {}
    for c in items:
        pid = c["platform_code"]
        t_s = parse_iso(c["t_start"])
        t_e = parse_iso(c["t_end"])
        h_start = t_s.replace(minute=0, second=0, microsecond=0)
        h_end = (t_e + timedelta(minutes=59, seconds=59)).replace(minute=0, second=0, microsecond=0)
        req_hours = []
        cur = h_start
        while cur <= h_end:
            req_hours.append(cur.strftime("%Y-%m-%dT%H:00"))
            cur += timedelta(hours=1)

        mc = raw_map[pid]["C"]
        c_idx = {ts: idx for idx, ts in enumerate(mc["time"])}
        if any(
            (c_idx.get(h) is None)
            or (mc["vel_kmh"][c_idx[h]] is None)
            or (mc["dir_deg"][c_idx[h]] is None)
            for h in req_hours
        ):
            drop_log["open_meteo_null_marine_current"] += 1
            continue

        stencil_clean = {}
        coastal_nulls = []
        for tag in ("C", "N", "S", "E", "W"):
            mt = raw_map[pid][tag]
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

        pred = predict_case(c["lat0"], c["lon0"], req_hours, stencil_clean, c["t_start"], c["t_end"])
        x_true, y_true = latlon_to_xy_km(c["lat_true"], c["lon_true"], c["lat0"], c["lon0"])
        x_pred, y_pred = latlon_to_xy_km(pred["lat_pred"], pred["lon_pred"], c["lat0"], c["lon0"])

        out = dict(c)
        out["lat_pred"] = pred["lat_pred"]
        out["lon_pred"] = pred["lon_pred"]
        out["x_true"] = x_true
        out["y_true"] = y_true
        out["x_pred"] = x_pred
        out["y_pred"] = y_pred
        out["err_e_km"] = x_true - x_pred
        out["err_n_km"] = y_true - y_pred
        out["coastal_stencil_nulls"] = coastal_nulls
        predicted[pid] = out

    return predicted, total_429


def day_cluster_bootstrap_ci(
    rows: List[dict],
    diff_fn,
    rng: np.random.Generator,
    n_boot: int = 20000,
) -> dict:
    """Cluster bootstrap resampling DAYS with replacement (ratio estimator sum(diff)/N_sampled)."""
    by_day: Dict[str, List[float]] = defaultdict(list)
    for r in rows:
        by_day[r["day"]].append(float(diff_fn(r)))
    days = sorted(by_day.keys())
    k = len(days)
    if k == 0 or len(rows) == 0:
        return {"n_rows": 0, "n_days": 0, "point": None, "ci95": [None, None]}

    day_sums = np.array([sum(by_day[d]) for d in days], dtype=np.float64)
    day_cnts = np.array([len(by_day[d]) for d in days], dtype=np.float64)

    point = float(np.sum(day_sums) / np.sum(day_cnts))
    idx = rng.integers(0, k, size=(n_boot, k))
    boot_vals = np.sum(day_sums[idx], axis=1) / np.sum(day_cnts[idx], axis=1)
    lo, hi = np.percentile(boot_vals, [2.5, 97.5])
    return {
        "n_rows": len(rows),
        "n_days": k,
        "point": round(point, 5),
        "ci95": [round(float(lo), 5), round(float(hi), 5)],
    }


def evaluate_subset(rows: List[dict], label: str, rng: np.random.Generator) -> dict:
    n = len(rows)
    if n == 0:
        return {"label": label, "n": 0, "verdict": "not enough data"}

    fa = sum(r["found_a"] for r in rows)
    fb = sum(r["found_b"] for r in rows)
    fb_tr = sum(r["found_b_transit"] for r in rows)
    fi1 = sum(r["found_idea1"] for r in rows)
    fi1_tr = sum(r["found_idea1_transit"] for r in rows)

    med_naive = round(float(np.median([r["miss_naive_km"] for r in rows])), 2)
    med_b = round(float(np.median([r["miss_b_km"] for r in rows])), 2)
    med_i1 = round(float(np.median([r["miss_idea1_km"] for r in rows])), 2)
    closer_b = sum(1 for r in rows if r["miss_b_km"] < r["miss_naive_km"])

    base_ci = day_cluster_bootstrap_ci(rows, lambda r: r["found_b"] - r["found_a"], rng)
    base_tr_ci = day_cluster_bootstrap_ci(rows, lambda r: r["found_b_transit"] - r["found_a"], rng)
    i1_ci = day_cluster_bootstrap_ci(rows, lambda r: r["found_idea1"] - r["found_b"], rng)
    i1_tr_ci = day_cluster_bootstrap_ci(rows, lambda r: r["found_idea1_transit"] - r["found_b_transit"], rng)

    base_verdict = "PASS" if (fb > fa and base_ci["ci95"][0] > 0.0) else "FAIL"
    i1_verdict = "PASS" if (fi1 > fb and i1_ci["ci95"][0] > 0.0) else "FAIL"

    # Idea 2: strictly on targets with a same-day neighbour within 100 km
    nb_rows = [r for r in rows if r["has_neighbour_100km"]]
    nb_n = len(nb_rows)
    nb_days = len({r["day"] for r in nb_rows})

    if nb_n == 0:
        i2_block = {
            "n_targets_with_neighbour_100km": 0,
            "n_days_with_neighbour_100km": 0,
            "verdict": "not enough data",
        }
    else:
        mean_miss_b_nb = float(np.mean([r["miss_b_km"] for r in nb_rows]))
        mean_miss_i2_nb = float(np.mean([r["miss_idea2_km"] for r in nb_rows]))
        med_miss_b_nb = float(np.median([r["miss_b_km"] for r in nb_rows]))
        med_miss_i2_nb = float(np.median([r["miss_idea2_km"] for r in nb_rows]))
        fb_nb = sum(r["found_b"] for r in nb_rows)
        fi2_nb = sum(r["found_idea2"] for r in nb_rows)
        fb_tr_nb = sum(r["found_b_transit"] for r in nb_rows)
        fi2_tr_nb = sum(r["found_idea2_transit"] for r in nb_rows)

        miss_red_ci = day_cluster_bootstrap_ci(nb_rows, lambda r: r["miss_b_km"] - r["miss_idea2_km"], rng)
        if nb_n < 15 or nb_days < 3:
            i2_verdict = "not enough data"
        elif (mean_miss_b_nb - mean_miss_i2_nb) > 0.0 and miss_red_ci["ci95"][0] > 0.0 and fi2_nb >= fb_nb:
            i2_verdict = "PASS"
        else:
            i2_verdict = "FAIL"

        i2_block = {
            "n_targets_with_neighbour_100km": nb_n,
            "pct_of_subset": round(100.0 * nb_n / n, 1),
            "n_days_with_neighbour_100km": nb_days,
            "mean_miss_b_km": round(mean_miss_b_nb, 2),
            "mean_miss_idea2_km": round(mean_miss_i2_nb, 2),
            "mean_miss_reduction_km": round(mean_miss_b_nb - mean_miss_i2_nb, 2),
            "day_ci95_miss_reduction_km": [round(miss_red_ci["ci95"][0], 2), round(miss_red_ci["ci95"][1], 2)],
            "median_miss_b_km": round(med_miss_b_nb, 2),
            "median_miss_idea2_km": round(med_miss_i2_nb, 2),
            "found_b": fb_nb,
            "found_idea2": fi2_nb,
            "found_b_transit": fb_tr_nb,
            "found_idea2_transit": fi2_tr_nb,
            "verdict": i2_verdict,
        }

    return {
        "label": label,
        "n": n,
        "n_days": len({r["day"] for r in rows}),
        "median_miss_naive_km": med_naive,
        "median_miss_b_km": med_b,
        "median_miss_idea1_km": med_i1,
        "model_closer_count": closer_b,
        "model_closer_pct": round(100.0 * closer_b / n, 1),
        "baseline": {
            "found_a": fa,
            "found_b": fb,
            "found_b_transit": fb_tr,
            "gain_b_vs_a": fb - fa,
            "gain_pct_pts": round(100.0 * (fb - fa) / n, 2),
            "day_ci95_pct_pts": [round(100.0 * base_ci["ci95"][0], 2), round(100.0 * base_ci["ci95"][1], 2)],
            "day_ci95_transit_pct_pts": [round(100.0 * base_tr_ci["ci95"][0], 2), round(100.0 * base_tr_ci["ci95"][1], 2)],
            "verdict": base_verdict,
        },
        "idea1_part_way_75": {
            "found_b": fb,
            "found_idea1": fi1,
            "gain_vs_b": fi1 - fb,
            "gain_pct_pts": round(100.0 * (fi1 - fb) / n, 2),
            "day_ci95_pct_pts": [round(100.0 * i1_ci["ci95"][0], 2), round(100.0 * i1_ci["ci95"][1], 2)],
            "found_b_transit": fb_tr,
            "found_idea1_transit": fi1_tr,
            "day_ci95_transit_pct_pts": [round(100.0 * i1_tr_ci["ci95"][0], 2), round(100.0 * i1_tr_ci["ci95"][1], 2)],
            "verdict": i1_verdict,
        },
        "idea2_nearby_buoys": i2_block,
    }


def main():
    earlier_ids = load_earlier_buoy_ids()
    session = make_session()
    drop_log: Counter = Counter()

    print("=== Step 1: Downloading OSMC drifting buoys for all 9 new 2026 days ===", flush=True)
    passing_by_day: Dict[str, List[dict]] = {}
    all_seen_pids: Set[str] = set()
    per_buoy_passing: Dict[str, List[dict]] = defaultdict(list)

    for day_str in NEW_DAYS:
        rows = fetch_osmc_day(session, day_str)
        all_seen_pids.update(r[0] for r in rows)
        p_list = extract_day_passing_buoys(day_str, rows, drop_log)
        passing_by_day[day_str] = p_list
        for c in p_list:
            per_buoy_passing[c["platform_code"]].append(c)
        print(f"  {day_str}: {len(p_list)} passing buoy-days", flush=True)

    drop_log["total_unique_buoys_seen_9days"] = len(all_seen_pids)
    drop_log["unique_buoys_passing_pre_t0"] = len(per_buoy_passing)
    drop_log["unique_buoys_dropped_pre_t0"] = len(all_seen_pids) - len(per_buoy_passing)

    # Assign each unique buoy to ONE day (lowest SHA-256(platform_code + ":" + day))
    assigned_targets_by_day: Dict[str, List[dict]] = defaultdict(list)
    for pid, cands in per_buoy_passing.items():
        cands.sort(key=lambda c: stable_hash(f"{pid}:{c['day']}"))
        chosen = cands[0]
        assigned_targets_by_day[chosen["day"]].append(chosen)

    # Determine minimal set of (pid, day) needing Open-Meteo:
    # all assigned targets + any same-day passing buoy within 150 km of an assigned target on that day
    needed_by_day: Dict[str, Dict[str, dict]] = defaultdict(dict)
    n_extra_neighbours = 0
    for day_str in NEW_DAYS:
        targets = assigned_targets_by_day[day_str]
        day_all = passing_by_day[day_str]
        for t in targets:
            needed_by_day[day_str][t["platform_code"]] = t
        for t in targets:
            for other in day_all:
                if other["platform_code"] == t["platform_code"]:
                    continue
                if haversine_km(t["lat0"], t["lon0"], other["lat0"], other["lon0"]) <= NEIGHBOUR_USE_KM:
                    if other["platform_code"] not in needed_by_day[day_str]:
                        needed_by_day[day_str][other["platform_code"]] = other
                        n_extra_neighbours += 1

    total_buoy_days_to_fetch = sum(len(v) for v in needed_by_day.values())
    est_om_coords = total_buoy_days_to_fetch * 5
    print(
        f"\n=== Open-Meteo Budget Estimate ===\n"
        f"  Unique scored targets       : {len(per_buoy_passing)}\n"
        f"  Extra same-day neighbours   : {n_extra_neighbours}\n"
        f"  Total buoy-days to fetch    : {total_buoy_days_to_fetch}\n"
        f"  Estimated Open-Meteo coords : {est_om_coords} (cap: {MAX_OM_COORDS_BUDGET})",
        flush=True,
    )
    assert est_om_coords <= MAX_OM_COORDS_BUDGET, f"Budget exceeded: {est_om_coords} > {MAX_OM_COORDS_BUDGET}"

    print("\n=== Step 2: Fetching Open-Meteo Marine currents (5-pt stencil, cached) ===", flush=True)
    pred_by_day: Dict[str, Dict[str, dict]] = {}
    total_429 = 0
    for day_str in NEW_DAYS:
        items = sorted(needed_by_day[day_str].values(), key=lambda c: c["platform_code"])
        print(f"  [Open-Meteo {day_str}] {len(items)} buoys ({len(items)*5} coords) ...", flush=True)
        pmap, n429 = fetch_marine_for_day(session, day_str, items, drop_log)
        pred_by_day[day_str] = pmap
        total_429 += n429

    print(f"Open-Meteo done (total 429 retries: {total_429})", flush=True)

    # Step 3: Score every assigned target (Baseline, Idea 1, Idea 2)
    scored_rows: List[dict] = []
    for day_str in NEW_DAYS:
        day_pool = pred_by_day[day_str]
        for t_raw in sorted(assigned_targets_by_day[day_str], key=lambda c: c["platform_code"]):
            pid = t_raw["platform_code"]
            if pid not in day_pool:
                continue  # dropped due to null marine current
            t = day_pool[pid]

            x_t, y_t = t["x_true"], t["y_true"]
            x_p, y_p = t["x_pred"], t["y_pred"]

            # Strategy (a): last seen
            trk_a = expanding_square_track(0.0, 0.0, FUEL_KM, TRACK_SPACING_KM)
            fa = int(point_to_polyline_dist(x_t, y_t, trk_a) <= R_SIGHT_KM)

            # Strategy (b): 100% predicted drift
            trk_b = expanding_square_track(x_p, y_p, FUEL_KM, TRACK_SPACING_KM)
            trk_b_tr = transit_adjusted_track((0.0, 0.0), trk_b, FUEL_KM)
            fb = int(point_to_polyline_dist(x_t, y_t, trk_b) <= R_SIGHT_KM)
            fb_tr = int(point_to_polyline_dist(x_t, y_t, trk_b_tr) <= R_SIGHT_KM)

            # Idea 1: 0.75 of predicted drift
            x_i1, y_i1 = 0.75 * x_p, 0.75 * y_p
            lat_i1, lon_i1 = xy_km_to_latlon(x_i1, y_i1, t["lat0"], t["lon0"])
            trk_i1 = expanding_square_track(x_i1, y_i1, FUEL_KM, TRACK_SPACING_KM)
            trk_i1_tr = transit_adjusted_track((0.0, 0.0), trk_i1, FUEL_KM)
            fi1 = int(point_to_polyline_dist(x_t, y_t, trk_i1) <= R_SIGHT_KM)
            fi1_tr = int(point_to_polyline_dist(x_t, y_t, trk_i1_tr) <= R_SIGHT_KM)

            # Idea 2: same-day neighbours within 150 km (excluding self!)
            w_sum = 0.0
            we_sum = 0.0
            wn_sum = 0.0
            n_nb_150 = 0
            min_nb_km = None
            for opid, o in day_pool.items():
                if opid == pid:
                    continue
                d_km = haversine_km(t["lat0"], t["lon0"], o["lat0"], o["lon0"])
                if d_km <= NEIGHBOUR_USE_KM:
                    w = math.exp(-((d_km / NEIGHBOUR_SCALE_KM) ** 2) / 2.0)
                    w_sum += w
                    we_sum += w * o["err_e_km"]
                    wn_sum += w * o["err_n_km"]
                    n_nb_150 += 1
                    if min_nb_km is None or d_km < min_nb_km:
                        min_nb_km = d_km

            has_nb_100 = (min_nb_km is not None) and (min_nb_km <= NEIGHBOUR_EVAL_KM)
            if n_nb_150 > 0:
                x_i2 = x_p + we_sum / (w_sum + NEIGHBOUR_REG)
                y_i2 = y_p + wn_sum / (w_sum + NEIGHBOUR_REG)
            else:
                x_i2, y_i2 = x_p, y_p
            lat_i2, lon_i2 = xy_km_to_latlon(x_i2, y_i2, t["lat0"], t["lon0"])
            trk_i2 = expanding_square_track(x_i2, y_i2, FUEL_KM, TRACK_SPACING_KM)
            trk_i2_tr = transit_adjusted_track((0.0, 0.0), trk_i2, FUEL_KM)
            fi2 = int(point_to_polyline_dist(x_t, y_t, trk_i2) <= R_SIGHT_KM)
            fi2_tr = int(point_to_polyline_dist(x_t, y_t, trk_i2_tr) <= R_SIGHT_KM)

            miss_naive = round(haversine_km(t["lat0"], t["lon0"], t["lat_true"], t["lon_true"]), 2)
            miss_b = round(haversine_km(t["lat_pred"], t["lon_pred"], t["lat_true"], t["lon_true"]), 2)
            miss_i1 = round(haversine_km(lat_i1, lon_i1, t["lat_true"], t["lon_true"]), 2)
            miss_i2 = round(haversine_km(lat_i2, lon_i2, t["lat_true"], t["lon_true"]), 2)

            scored_rows.append({
                "platform_code": pid,
                "day": day_str,
                "basin": t["basin"],
                "in_earlier_55_or_173": pid in earlier_ids,
                "lat0": t["lat0"],
                "lon0": t["lon0"],
                "lat_true": t["lat_true"],
                "lon_true": t["lon_true"],
                "lat_pred": t["lat_pred"],
                "lon_pred": t["lon_pred"],
                "miss_naive_km": miss_naive,
                "miss_b_km": miss_b,
                "miss_idea1_km": miss_i1,
                "miss_idea2_km": miss_i2,
                "found_a": fa,
                "found_b": fb,
                "found_b_transit": fb_tr,
                "found_idea1": fi1,
                "found_idea1_transit": fi1_tr,
                "found_idea2": fi2,
                "found_idea2_transit": fi2_tr,
                "n_neighbours_150km": n_nb_150,
                "nearest_neighbour_km": round(min_nb_km, 2) if min_nb_km is not None else None,
                "has_neighbour_100km": has_nb_100,
                "coastal_stencil_nulls": ",".join(t["coastal_stencil_nulls"]),
            })

    drop_log["final_scored_unique_buoys_all"] = len(scored_rows)
    strictly_new_rows = [r for r in scored_rows if not r["in_earlier_55_or_173"]]
    drop_log["final_scored_unique_buoys_strictly_new"] = len(strictly_new_rows)

    rng = np.random.default_rng(RNG_SEED)
    res_all = evaluate_subset(scored_rows, "all_9_new_days_buoys", rng)
    res_new = evaluate_subset(strictly_new_rows, "strictly_new_buoys_only", rng)

    day_breakdown = {}
    for d in NEW_DAYS:
        sub = [r for r in scored_rows if r["day"] == d]
        day_breakdown[d] = {
            "n": len(sub),
            "n_strictly_new": sum(1 for r in sub if not r["in_earlier_55_or_173"]),
            "found_a": sum(r["found_a"] for r in sub),
            "found_b": sum(r["found_b"] for r in sub),
            "found_idea1": sum(r["found_idea1"] for r in sub),
            "n_with_nb_100km": sum(1 for r in sub if r["has_neighbour_100km"]),
        }

    report = {
        "new_days": NEW_DAYS,
        "open_meteo_coords_fetched": est_om_coords,
        "open_meteo_429_retries": total_429,
        "drop_log": dict(sorted(drop_log.items())),
        "all_buoys": res_all,
        "strictly_new_buoys": res_new,
        "day_breakdown": day_breakdown,
    }

    (OUT_DIR / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    csv_path = OUT_DIR / "new_days_buoys.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(scored_rows[0].keys()))
        w.writeheader()
        w.writerows(scored_rows)

    # Write clean RESULTS.md
    md = [
        "# Job 2 Results: 9 New 2026 Days Blind Test",
        "",
        f"Days: `{', '.join(NEW_DAYS)}` (`00:00 UTC`). Open-Meteo coordinate queries: `{est_om_coords}` (429 retries: `{total_429}`).",
        "",
        "## Headline Comparison (120 km Fuel, 2 km Sight, Day-Cluster Bootstrap 95% CIs)",
        "",
        "| Subset | N (days) | Naive → Model Med Miss | (a) Last Seen | (b) Drift | Baseline Gain & 95% Day-CI | Baseline Verdict | Idea 1 (0.75) vs (b) & 95% Day-CI | Idea 1 Verdict |",
        "|---|---:|---|---:|---:|---|---|---|---|",
    ]
    for blk in (res_all, res_new):
        b = blk["baseline"]
        i1 = blk["idea1_part_way_75"]
        md.append(
            f"| **{blk['label']}** | {blk['n']} ({blk['n_days']}d) | {blk['median_miss_naive_km']} → {blk['median_miss_b_km']} km | "
            f"{b['found_a']} | {b['found_b']} (tr: {b['found_b_transit']}) | "
            f"{b['gain_b_vs_a']:+d} ({b['gain_pct_pts']:+.2f} pp), CI {b['day_ci95_pct_pts']} | **{b['verdict']}** | "
            f"{i1['found_idea1']} vs {i1['found_b']} ({i1['gain_vs_b']:+d}, {i1['gain_pct_pts']:+.2f} pp), CI {i1['day_ci95_pct_pts']} | **{i1['verdict']}** |"
        )
    md += [
        "",
        "## Idea 2: Same-Day Nearby Buoys (<= 150 km) Evaluated on Targets With a Neighbour <= 100 km",
        "",
        "| Subset | Targets w/ Neighbour <=100km | Mean Miss (b) → Idea 2 | Mean Miss Reduction & 95% Day-CI | Found (b) → Idea 2 | Idea 2 Verdict |",
        "|---|---:|---|---|---:|---|",
    ]
    for blk in (res_all, res_new):
        i2 = blk["idea2_nearby_buoys"]
        if i2["n_targets_with_neighbour_100km"] == 0:
            md.append(f"| **{blk['label']}** | 0 | — | — | — | **{i2['verdict']}** |")
        else:
            md.append(
                f"| **{blk['label']}** | {i2['n_targets_with_neighbour_100km']} ({i2['pct_of_subset']}%, {i2['n_days_with_neighbour_100km']}d) | "
                f"{i2['mean_miss_b_km']} → {i2['mean_miss_idea2_km']} km | "
                f"{i2['mean_miss_reduction_km']:+.2f} km, CI {i2['day_ci95_miss_reduction_km']} | "
                f"{i2['found_b']} → {i2['found_idea2']} (tr: {i2['found_b_transit']} → {i2['found_idea2_transit']}) | **{i2['verdict']}** |"
            )
    md += [
        "",
        "## Per-Day Breakdown",
        "",
        "| Day | N (Strictly New) | Found (a) | Found (b) | Found Idea 1 (0.75) | Targets w/ Neighbour <=100km |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for d, db in day_breakdown.items():
        md.append(f"| {d} | {db['n']} ({db['n_strictly_new']}) | {db['found_a']} | {db['found_b']} | {db['found_idea1']} | {db['n_with_nb_100km']} |")
    md += [
        "",
        "## Drop Log",
        "```json",
        json.dumps(report["drop_log"], indent=2),
        "```",
    ]
    (OUT_DIR / "RESULTS.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print("\n" + "\n".join(md))


if __name__ == "__main__":
    main()
