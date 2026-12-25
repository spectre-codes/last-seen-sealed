#!/usr/bin/env python3
"""Unit tests for seal guards, per-buoy scoring state machine, antimeridian interpolation, dedup, and regions.json."""

import json
import math
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.score import resolve_truth_position, score_all_rounds
from scripts.seal import verify_min_lead_time
from src.io_utils import iso_z
from src.model import latlon_to_xy_km, predict_next_method_1, score_next_method_1, xy_km_to_latlon


def dt(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def test_min_lead_time_refusal():
    sealed = dt("2026-12-25T00:00:00Z")
    verify_min_lead_time([{"platform_code": "1", "t_target": "2026-12-25T18:01:00Z"}], sealed)
    failed = False
    try:
        verify_min_lead_time([{"platform_code": "2", "t_target": "2026-12-25T17:59:00Z"}], sealed)
    except RuntimeError:
        failed = True
    assert failed, "Expected refusal when t_target < sealed_at + 18h"


def test_truth_resolution_rules():
    t_target = dt("2026-12-26T00:00:00Z")
    # 1. Under 3h past -> always pending
    st, lat, lon = resolve_truth_position(
        [(dt("2026-12-25T23:30:00Z"), 10.0, 179.9), (dt("2026-12-26T00:30:00Z"), 10.2, -179.9)],
        t_target,
        dt("2026-12-26T02:59:00Z"),
    )
    assert st == "pending" and lat is None

    # 2. >= 3h past with bracketing fixes within 2h across antimeridian -> linear interpolation
    st, lat, lon = resolve_truth_position(
        [(dt("2026-12-25T23:30:00Z"), 10.0, 179.9), (dt("2026-12-26T00:30:00Z"), 10.2, -179.9)],
        t_target,
        dt("2026-12-26T03:05:00Z"),
    )
    assert st == "scored"
    assert abs(lat - 10.1) < 1e-4
    assert abs(abs(lon) - 180.0) < 1e-4, f"Antimeridian wrap failed: {lon}"

    # 3. Single fix 30 min before t_target: pending at +4h, scored at +6h
    obs_one = [(dt("2026-12-25T23:30:00Z"), 12.34, 45.67)]
    st4, _, _ = resolve_truth_position(obs_one, t_target, dt("2026-12-26T04:00:00Z"))
    assert st4 == "pending"
    st6, lat6, lon6 = resolve_truth_position(obs_one, t_target, dt("2026-12-26T06:05:00Z"))
    assert st6 == "scored" and lat6 == 12.34 and lon6 == 45.67

    # 4. No qualifying fix: pending at +47h, no_fix permanently at +48h
    st47, _, _ = resolve_truth_position([], t_target, dt("2026-12-27T23:00:00Z"))
    assert st47 == "pending"
    st48, _, _ = resolve_truth_position([], t_target, dt("2026-12-28T00:05:00Z"))
    assert st48 == "no_fix"


def test_end_to_end_scoring_dedup_and_regions():
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        (data_dir / "rounds").mkdir(parents=True)

        # Round 1 (earlier same UTC day) with 2 buoys (1 ready, 1 later)
        r1 = {
            "schema": "last-seen-round/1",
            "round_id": "2026-12-25T05-17Z",
            "sealed_at": "2026-12-25T05:17:00Z",
            "code_commit": "abc",
            "config": {"alpha_c": 1.15},
            "cases": [
                {
                    "case_id": "2026-12-25T05-17Z:B1",
                    "platform_code": "B1",
                    "basin": "Indian Ocean",
                    "t0": "2026-12-25T03:00:00Z",
                    "lat0": -5.0,
                    "lon0": 60.0,
                    "t_target": "2026-12-26T03:00:00Z",
                    "lat_pred": -5.3,
                    "lon_pred": 60.0,
                    "alt_predictions": {
                        "plain_current": {"lat": -5.26, "lon": 60.0},
                        "part_way_75": {"lat": -5.225, "lon": 60.0},
                    },
                    "hours_utc": [],
                    "marine_stencil": {},
                    "coastal_stencil_nulls": [],
                    "waves": None,
                },
                {
                    "case_id": "2026-12-25T05-17Z:B2",
                    "platform_code": "B2",
                    "basin": "North Pacific",
                    "t0": "2026-12-25T05:00:00Z",
                    "lat0": 20.0,
                    "lon0": -150.0,
                    "t_target": "2026-12-26T05:00:00Z",
                    "lat_pred": 20.2,
                    "lon_pred": -150.0,
                    "alt_predictions": {
                        "plain_current": {"lat": 20.17, "lon": -150.0},
                        "part_way_75": {"lat": 20.15, "lon": -150.0},
                    },
                    "hours_utc": [],
                    "marine_stencil": {},
                    "coastal_stencil_nulls": [],
                    "waves": None,
                },
            ],
        }
        # Round 2 (later same UTC day) overlapping B1 -> must be deduplicated in totals & regions!
        r2 = {
            "schema": "last-seen-round/1",
            "round_id": "2026-12-25T17-17Z",
            "sealed_at": "2026-12-25T17:17:00Z",
            "code_commit": "abc",
            "config": {"alpha_c": 1.15},
            "cases": [
                {
                    "case_id": "2026-12-25T17-17Z:B1",
                    "platform_code": "B1",
                    "basin": "Indian Ocean",
                    "t0": "2026-12-25T15:00:00Z",
                    "lat0": -5.0,
                    "lon0": 60.0,
                    "t_target": "2026-12-26T03:00:00Z",
                    "lat_pred": -5.0,
                    "lon_pred": 60.0,
                    "alt_predictions": {
                        "plain_current": {"lat": -5.0, "lon": 60.0},
                        "part_way_75": {"lat": -5.0, "lon": 60.0},
                    },
                    "hours_utc": [],
                    "marine_stencil": {},
                    "coastal_stencil_nulls": [],
                    "waves": None,
                }
            ],
        }
        (data_dir / "rounds" / "2026-12-25T05-17Z.json").write_text(json.dumps(r1))
        (data_dir / "rounds" / "2026-12-25T17-17Z.json").write_text(json.dumps(r2))

        def fake_fetch(_a, _b):
            return [
                ("B1", "2026-12-26T02:00:00Z", -5.29, 60.0),
                ("B1", "2026-12-26T04:00:00Z", -5.31, 60.0),
            ]

        # Run at 2026-12-26T06:30Z -> B1 ready (>=3h past 03:00Z), B2 NOT ready (only 1.5h past 05:00Z)
        res = score_all_rounds(data_dir, now_dt=dt("2026-12-26T06:30:00Z"), obs_fetcher=fake_fetch)
        idx = res["index"]
        reg = res["regions"]

        r1_entry = [r for r in idx["rounds"] if r["round_id"] == "2026-12-25T05-17Z"][0]
        assert r1_entry["status"] == "partial"
        assert r1_entry["n_scored"] == 1 and r1_entry["n_pending"] == 1 and r1_entry["n_no_fix"] == 0

        # Totals deduplicated to 1 (earliest round for B1 on 2026-12-25, where app found it and (a) did not!)
        assert idx["totals"]["n_scored"] == 1
        assert idx["totals"]["found_a"] == 0 and idx["totals"]["found_b"] == 1

        # Regions check: < 20 distinct buoys -> status must be "not enough data"
        assert len(reg["regions"]) == 1
        assert reg["regions"][0]["basin"] == "Indian Ocean"
        assert reg["regions"][0]["distinct_buoys"] == 1
        assert reg["regions"][0]["status"] == "not enough data"
        assert "plain_current" in reg["regions"][0]["alt_scores"]
        assert "part_way_75" in reg["regions"][0]["alt_scores"]

        # Verify scored case is NEVER recomputed even if fetcher later returns bogus position
        def bogus_fetch(_a, _b):
            return [
                ("B1", "2026-12-26T02:00:00Z", 0.0, 0.0),
                ("B1", "2026-12-26T04:00:00Z", 0.0, 0.0),
                ("B2", "2026-12-26T04:00:00Z", 20.19, -150.0),
                ("B2", "2026-12-26T06:00:00Z", 20.21, -150.0),
            ]
        res2 = score_all_rounds(data_dir, now_dt=dt("2026-12-26T09:00:00Z"), obs_fetcher=bogus_fetch)
        s1 = json.loads((data_dir / "scores" / "2026-12-25T05-17Z.json").read_text())
        b1_s = [c for c in s1["cases"] if c["case_id"].endswith(":B1")][0]
        assert b1_s["lat_true"] == -5.3, f"Scored case was recomputed! {b1_s}"
        assert res2["index"]["rounds"][0]["status"] == "scored"


def test_next_method_1_reference_cases_and_dedup():
    """Verify predict_next_method_1 + score_next_method_1 agree on all 24 reference cases and UTC-day dedup."""
    ref_path = ROOT / "src" / "reference_cases.json"
    R = json.loads(ref_path.read_text(encoding="utf-8"))
    tags = ("C", "N", "S", "E", "W")
    for r in R["cases"]:
        lat0, lon0 = r["lat0"], r["lon0"]
        t0 = datetime.fromisoformat(r["start_utc"]).replace(tzinfo=timezone.utc)
        hours_utc = [(t0 + timedelta(hours=h)).strftime("%Y-%m-%dT%H:00") for h in range(25)]

        # Convert reference m/s u,v (TOWARDS) -> API vel_kmh, dir_deg (TOWARDS)
        stencil = {}
        for idx, tag in enumerate(tags):
            vel_kmh = []
            dir_deg = []
            for uu, vv in zip(r["u"][idx], r["v"][idx]):
                spd_kmh = math.hypot(uu, vv) * 3.6
                ang = math.degrees(math.atan2(uu, vv)) % 360.0
                vel_kmh.append(spd_kmh)
                dir_deg.append(ang)
            stencil[tag] = {"lat": lat0, "lon": lon0, "vel_kmh": vel_kmh, "dir_deg": dir_deg}

        # Convert reference m/s wind_u,wind_v (TOWARDS) -> API wind_speed_10m (m/s), wind_direction_10m (FROM)
        w_spd = []
        w_dir = []
        for wu, wv in zip(r["wind_u"], r["wind_v"]):
            w_spd.append(math.hypot(wu, wv))
            # Blowing TOWARDS (wu, wv) -> coming FROM (-wu, -wv)
            w_dir.append(math.degrees(math.atan2(-wu, -wv)) % 360.0)
        # Pad 25th hour (not used by predict_next_method_1's 24h wind window)
        w_spd.append(w_spd[-1])
        w_dir.append(w_dir[-1])

        pred = predict_next_method_1(
            lat0, lon0, hours_utc, stencil, iso_z(t0), hours_utc, w_spd, w_dir
        )
        assert pred is not None, f"Unexpected None for {r['buoy']}"
        px, py = latlon_to_xy_km(pred["lat"], pred["lon"], lat0, lon0)
        assert math.dist((px, py), r["predicted_km"]) < 0.05, (r["buoy"], (px, py), r["predicted_km"])

        lat_t, lon_t = xy_km_to_latlon(r["true_km"][0], r["true_km"][1], lat0, lon0)
        sc = score_next_method_1(lat0, lon0, pred["lat"], pred["lon"], lat_t, lon_t)
        assert sc["found"] == r["found"], (r["buoy"], sc, r["found"])

    # Per-predictor UTC-day dedup: Round 1 lacks next-method-1, Round 2 same UTC day has it, Round 3 same day also has it
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        (data_dir / "rounds").mkdir(parents=True)

        def make_round(rid, sealed_at, has_nm1, nm1_lat):
            alts = {
                "plain_current": {"lat": 10.2, "lon": 50.0},
                "part_way_75": {"lat": 10.15, "lon": 50.0},
            }
            if has_nm1:
                alts["next-method-1"] = {"lat": nm1_lat, "lon": 50.0}
            return {
                "schema": "last-seen-round/1",
                "round_id": rid,
                "sealed_at": sealed_at,
                "code_commit": "abc",
                "config": {"alpha_c": 1.15},
                "cases": [{
                    "case_id": f"{rid}:B1",
                    "platform_code": "B1",
                    "basin": "Indian Ocean",
                    "t0": "2026-12-25T15:00:00Z",
                    "lat0": 10.0,
                    "lon0": 50.0,
                    "t_target": "2026-12-26T15:00:00Z",
                    "lat_pred": 10.25,
                    "lon_pred": 50.0,
                    "alt_predictions": alts,
                    "hours_utc": [],
                    "marine_stencil": {},
                    "coastal_stencil_nulls": [],
                    "waves": None,
                }],
            }

        # Round 1 (no next-method-1), Round 2 (has next-method-1 at truth -> found=True),
        # Round 3 (later same UTC day, next-method-1 far away -> must NOT overwrite Round 2!)
        (data_dir / "rounds" / "2026-12-25T17-17Z.json").write_text(json.dumps(make_round("2026-12-25T17-17Z", "2026-12-25T17:17:00Z", False, 10.0)))
        (data_dir / "rounds" / "2026-12-25T19-00Z.json").write_text(json.dumps(make_round("2026-12-25T19-00Z", "2026-12-25T19:00:00Z", True, 10.20)))
        (data_dir / "rounds" / "2026-12-25T21-00Z.json").write_text(json.dumps(make_round("2026-12-25T21-00Z", "2026-12-25T21:00:00Z", True, 12.00)))
        # Verify a subfolder like wind_raw.json inside data/rounds/<rid>/ is ignored by glob("*.json")
        (data_dir / "rounds" / "2026-12-25T19-00Z").mkdir()
        (data_dir / "rounds" / "2026-12-25T19-00Z" / "wind_raw.json").write_text("{}")

        def fake_fetch(_a, _b):
            return [
                ("B1", "2026-12-26T14:00:00Z", 10.19, 50.0),
                ("B1", "2026-12-26T16:00:00Z", 10.21, 50.0),
            ]

        res = score_all_rounds(data_dir, now_dt=dt("2026-12-26T19:00:00Z"), obs_fetcher=fake_fetch)
        nm_tot = res["index"]["totals"]["alt_totals"]["next-method-1"]
        assert nm_tot["n_scored"] == 1 and nm_tot["found"] == 1, f"Unexpected next-method-1 totals: {nm_tot}"
        assert res["index"]["totals"]["n_scored"] == 1
        reg_nm = res["regions"]["regions"][0]["alt_scores"]["next-method-1"]
        assert reg_nm["scored_cases"] == 1 and reg_nm["found"] == 1, f"Unexpected region next-method-1: {reg_nm}"


if __name__ == "__main__":
    test_min_lead_time_refusal()
    test_truth_resolution_rules()
    test_end_to_end_scoring_dedup_and_regions()
    test_next_method_1_reference_cases_and_dedup()
    print("ALL SCORING & REGIONS TESTS PASSED")
