#!/usr/bin/env python3
"""Unit tests for seal guards, per-buoy scoring state machine, antimeridian interpolation, dedup, and regions.json."""

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.score import resolve_truth_position, score_all_rounds
from scripts.seal import verify_min_lead_time
from src.io_utils import iso_z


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


if __name__ == "__main__":
    test_min_lead_time_refusal()
    test_truth_resolution_rules()
    test_end_to_end_scoring_dedup_and_regions()
    print("ALL SCORING & REGIONS TESTS PASSED")
