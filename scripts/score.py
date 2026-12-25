#!/usr/bin/env python3
"""
Score sealed NOAA buoy predictions one buoy at a time as soon as t_target is 3+ hours past.

Truth resolution rules (exact):
1. Linear interpolation between two fixes straddling t_target if both are within 2 hours of t_target.
2. Otherwise, ONLY once t_target is 6 hours past, nearest fix within 1 hour of t_target.
3. Otherwise stays `pending` and is tried again on the next run.
4. Once t_target is 48 hours past with no qualifying fix, marked `no_fix` permanently.
5. Already `scored` or `no_fix` cases are NEVER recomputed.

Scoring uses 120 km tank, 2 km sight each side, 4 km spacing, travel paid from last seen for (b)
and for alt_predictions (plain_current, part_way_75).
"""

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.io_utils import (
    DATA_DIR,
    ROUNDS_DIR,
    SCORES_DIR,
    fetch_osmc_drifters,
    iso_z,
    make_session,
    rebuild_index_and_regions,
    utc_now,
)
from src.model import (
    FUEL_KM,
    R_SIGHT_KM,
    TRACK_SPACING_KM,
    parse_iso,
    score_next_method_1,
    score_search_pair,
    score_single_target,
    wrap_lon,
)

MIN_SCORE_WAIT_H = 3.0
NEAREST_FALLBACK_WAIT_H = 6.0
BRACKET_TOL_H = 2.0
NEAREST_TOL_H = 1.0
NO_FIX_TIMEOUT_H = 48.0


def resolve_truth_position(
    obs: List[Tuple[datetime, float, float]],
    t_target: datetime,
    now_dt: datetime,
) -> Tuple[str, Optional[float], Optional[float]]:
    """
    Resolve truth (lat, lon) at t_target from sorted observations [(dt, lat, lon), ...].
    Returns (status, lat_true, lon_true) where status in {'scored', 'pending', 'no_fix'}.
    """
    hours_past = (now_dt - t_target).total_seconds() / 3600.0
    if hours_past < MIN_SCORE_WAIT_H:
        return "pending", None, None

    if obs:
        # 1. Check for exact hit or two bracketing fixes within +/- 2 hours of t_target
        before = [o for o in obs if o[0] <= t_target and (t_target - o[0]).total_seconds() <= BRACKET_TOL_H * 3600]
        after = [o for o in obs if o[0] >= t_target and (o[0] - t_target).total_seconds() <= BRACKET_TOL_H * 3600]
        if before and after:
            b = max(before, key=lambda o: o[0])
            a = min(after, key=lambda o: o[0])
            dt_span = (a[0] - b[0]).total_seconds()
            if dt_span <= 1e-6:
                return "scored", round(b[1], 5), round(b[2], 5)
            frac = (t_target - b[0]).total_seconds() / dt_span
            lat_interp = b[1] + frac * (a[1] - b[1])
            dlon = ((a[2] - b[2] + 180.0) % 360.0) - 180.0
            lon_interp = wrap_lon(b[2] + frac * dlon)
            return "scored", round(lat_interp, 5), round(lon_interp, 5)

        # 2. Only once t_target is 6 hours past: nearest fix within 1 hour
        if hours_past >= NEAREST_FALLBACK_WAIT_H:
            near = [o for o in obs if abs((o[0] - t_target).total_seconds()) <= NEAREST_TOL_H * 3600]
            if near:
                best = min(near, key=lambda o: abs((o[0] - t_target).total_seconds()))
                return "scored", round(best[1], 5), round(best[2], 5)

    # 3. 48h timeout -> no_fix permanently
    if hours_past >= NO_FIX_TIMEOUT_H:
        return "no_fix", None, None

    return "pending", None, None


def score_case_record(round_case: dict, lat_true: float, lon_true: float) -> dict:
    main = score_search_pair(
        round_case["lat0"],
        round_case["lon0"],
        round_case["lat_pred"],
        round_case["lon_pred"],
        lat_true,
        lon_true,
        fuel_km=FUEL_KM,
        r_sight_km=R_SIGHT_KM,
        spacing_km=TRACK_SPACING_KM,
        travel_paid=True,
    )
    alt_preds = round_case.get("alt_predictions")
    alt_scores = None
    if alt_preds:
        alt_scores = {}
        for name, pt in alt_preds.items():
            if name == "next-method-1":
                alt_scores[name] = score_next_method_1(
                    round_case["lat0"],
                    round_case["lon0"],
                    pt["lat"],
                    pt["lon"],
                    lat_true,
                    lon_true,
                    fuel_km=FUEL_KM,
                    r_sight_km=R_SIGHT_KM,
                )
            else:
                alt_scores[name] = score_single_target(
                    round_case["lat0"],
                    round_case["lon0"],
                    pt["lat"],
                    pt["lon"],
                    lat_true,
                    lon_true,
                    fuel_km=FUEL_KM,
                    r_sight_km=R_SIGHT_KM,
                    spacing_km=TRACK_SPACING_KM,
                    travel_paid=True,
                )

    return {
        "case_id": round_case["case_id"],
        "status": "scored",
        "lat_true": lat_true,
        "lon_true": lon_true,
        "miss_last_seen_km": main["miss_last_seen_km"],
        "miss_app_km": main["miss_app_km"],
        "found_a": main["found_a"],
        "found_b": main["found_b"],
        "alt_scores": alt_scores,
    }


def make_empty_case_record(case_id: str, status: str) -> dict:
    assert status in ("pending", "no_fix")
    return {
        "case_id": case_id,
        "status": status,
        "lat_true": None,
        "lon_true": None,
        "miss_last_seen_km": None,
        "miss_app_km": None,
        "found_a": None,
        "found_b": None,
        "alt_scores": None,
    }


def score_all_rounds(
    data_dir: Path = DATA_DIR,
    now_dt: Optional[datetime] = None,
    obs_fetcher=None,
) -> dict:
    now_dt = now_dt or utc_now()
    rounds_dir = data_dir / "rounds"
    scores_dir = data_dir / "scores"
    scores_dir.mkdir(parents=True, exist_ok=True)

    round_files = sorted(rounds_dir.glob("*.json"))
    if not round_files:
        print("No rounds found in data/rounds/. Rebuilding empty index/regions.")
        idx, reg = rebuild_index_and_regions(data_dir, now_dt=now_dt)
        return {"updated_rounds": 0, "index": idx, "regions": reg}

    session = make_session() if obs_fetcher is None else None
    updated_rounds = 0

    for rf in round_files:
        rdata = json.loads(rf.read_text(encoding="utf-8"))
        rid = rdata["round_id"]
        sf = scores_dir / f"{rid}.json"

        existing_by_id: Dict[str, dict] = {}
        if sf.exists():
            sdata = json.loads(sf.read_text(encoding="utf-8"))
            existing_by_id = {c["case_id"]: c for c in sdata.get("cases", [])}

        # Find pending cases whose t_target is >= 3h past
        ready_targets: List[datetime] = []
        has_any_pending = False
        for rc in rdata["cases"]:
            prev = existing_by_id.get(rc["case_id"])
            if prev and prev["status"] in ("scored", "no_fix"):
                continue
            has_any_pending = True
            tt = parse_iso(rc["t_target"])
            if (now_dt - tt).total_seconds() >= MIN_SCORE_WAIT_H * 3600:
                ready_targets.append(tt)

        if not has_any_pending:
            continue

        obs_by_pid: Dict[str, List[Tuple[datetime, float, float]]] = defaultdict(list)
        if ready_targets:
            t_min = min(ready_targets) - timedelta(hours=BRACKET_TOL_H + 0.5)
            t_max = min(now_dt, max(ready_targets) + timedelta(hours=BRACKET_TOL_H + 0.5))
            if obs_fetcher is not None:
                raw_rows = obs_fetcher(t_min, t_max)
            else:
                raw_rows, used_url = fetch_osmc_drifters(session, t_min, t_max)
                print(f"  [score {rid}] fetched {len(raw_rows)} fixes from {used_url}", flush=True)

            for pid, ts, lat, lon in raw_rows:
                try:
                    obs_by_pid[pid].append((parse_iso(ts), lat, lon))
                except Exception:
                    continue
            for pid in obs_by_pid:
                obs_by_pid[pid].sort(key=lambda o: o[0])

        new_cases = []
        changed = False
        n_scored = n_pending = n_no_fix = 0

        for rc in rdata["cases"]:
            cid = rc["case_id"]
            prev = existing_by_id.get(cid)
            # Never recompute already scored or no_fix cases
            if prev and prev["status"] in ("scored", "no_fix"):
                new_cases.append(prev)
            else:
                tt = parse_iso(rc["t_target"])
                status, lat_t, lon_t = resolve_truth_position(obs_by_pid.get(rc["platform_code"], []), tt, now_dt)
                if status == "scored":
                    rec = score_case_record(rc, lat_t, lon_t)
                    changed = True
                elif status == "no_fix":
                    rec = make_empty_case_record(cid, "no_fix")
                    changed = True
                else:
                    rec = make_empty_case_record(cid, "pending")
                    if prev is None and ready_targets:
                        changed = True
                new_cases.append(rec)

            st = new_cases[-1]["status"]
            if st == "scored":
                n_scored += 1
            elif st == "no_fix":
                n_no_fix += 1
            else:
                n_pending += 1

        # Write score file once at least one case is scored or no_fix (or if score file already existed & changed)
        if changed and (n_scored > 0 or n_no_fix > 0 or sf.exists()):
            score_obj = {
                "schema": "last-seen-score/1",
                "round_id": rid,
                "scored_at": iso_z(now_dt),
                "cases": new_cases,
            }
            tmp = sf.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(score_obj, indent=2) + "\n", encoding="utf-8")
            tmp.replace(sf)
            updated_rounds += 1
            print(
                f"  [score {rid}] scored={n_scored}, pending={n_pending}, no_fix={n_no_fix}",
                flush=True,
            )
        else:
            print(
                f"  [score {rid}] no new scores yet (scored={n_scored}, pending={n_pending}, no_fix={n_no_fix})",
                flush=True,
            )

    idx, reg = rebuild_index_and_regions(data_dir, now_dt=now_dt)
    print(
        f"=== SCORE DONE: updated_rounds={updated_rounds} | totals={idx['totals']} ===",
        flush=True,
    )
    return {"updated_rounds": updated_rounds, "index": idx, "regions": reg}


def main():
    score_all_rounds()


if __name__ == "__main__":
    main()
