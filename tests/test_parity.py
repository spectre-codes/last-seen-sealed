#!/usr/bin/env python3
"""Parity test: verify src/model.py reproduces all 173 validation test buoys within 0.05 km."""

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.model import (
    haversine_km,
    predict_case,
    score_search_pair,
)

VAL_DIR = ROOT.parent / "validation"
DATASET_PATH = VAL_DIR / "real_buoy_dataset_2026.json"
CSV_PATH = VAL_DIR / "last_seen_test_buoys.csv"


def main():
    if not VAL_DIR.is_dir():
        print(
            f"SKIPPED: no folder {VAL_DIR}. The 173 buoys are not part of this repository. To run this test, put "
            "real_buoy_dataset_2026.json and last_seen_test_buoys.csv there. Both are in the last-seen repository "
            "(https://github.com/spectre-codes/last-seen), in data/."
        )
        return
    assert DATASET_PATH.exists(), f"Missing {DATASET_PATH}"
    assert CSV_PATH.exists(), f"Missing {CSV_PATH}"

    ds = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    by_key = {(c["platform_code"], c["day"]): c for c in ds["test"]}

    max_diff_km = 0.0
    n = 0
    found_a_sum = 0
    found_b_sum = 0
    found_b_tr_sum = 0

    with CSV_PATH.open("r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            key = (row["platform_code"], row["day"])
            c = by_key[key]
            pred = predict_case(
                c["lat0"], c["lon0"], c["hours_utc"], c["marine_stencil"], c["t_start"], c["t_end"]
            )
            diff_km = haversine_km(
                pred["lat_pred"], pred["lon_pred"], float(row["lat_pred"]), float(row["lon_pred"])
            )
            max_diff_km = max(max_diff_km, diff_km)
            assert diff_km <= 0.05, f"Parity failed for {key}: {diff_km:.4f} km > 0.05 km"

            sc_notr = score_search_pair(
                c["lat0"], c["lon0"], pred["lat_pred"], pred["lon_pred"],
                c["lat_true"], c["lon_true"], travel_paid=False,
            )
            sc_tr = score_search_pair(
                c["lat0"], c["lon0"], pred["lat_pred"], pred["lon_pred"],
                c["lat_true"], c["lon_true"], travel_paid=True,
            )
            assert int(sc_notr["found_a"]) == int(row["found_a_120"]), f"found_a mismatch {key}"
            assert int(sc_notr["found_b"]) == int(row["found_b_120"]), f"found_b mismatch {key}"
            assert int(sc_tr["found_b"]) == int(row["found_b_120_transit"]), f"found_b_transit mismatch {key}"

            found_a_sum += int(sc_notr["found_a"])
            found_b_sum += int(sc_notr["found_b"])
            found_b_tr_sum += int(sc_tr["found_b"])
            n += 1

    assert n == 173, f"Expected 173 buoys, got {n}"
    assert (found_a_sum, found_b_sum, found_b_tr_sum) == (55, 79, 79), (
        f"Unexpected totals: {(found_a_sum, found_b_sum, found_b_tr_sum)}"
    )
    print(
        f"PARITY PASS: {n}/173 buoys within 0.05 km (max_diff={max_diff_km:.6f} km) | "
        f"found_a={found_a_sum}, found_b={found_b_sum}, found_b_transit={found_b_tr_sum}"
    )


if __name__ == "__main__":
    main()
