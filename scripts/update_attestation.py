#!/usr/bin/env python3
"""Update attestation_url in data/index.json after actions/attest@v4 without altering the sealed round file."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.io_utils import DATA_DIR, rebuild_index_and_regions


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--round-id", required=True)
    p.add_argument("--attestation-url", required=True)
    args = p.parse_args()

    idx, _ = rebuild_index_and_regions(
        DATA_DIR,
        attestation_overrides={args.round_id: args.attestation_url.strip()},
    )
    matched = [r for r in idx["rounds"] if r["round_id"] == args.round_id]
    assert len(matched) == 1 and matched[0]["attestation_url"] == args.attestation_url.strip()
    print(f"Recorded attestation_url for {args.round_id}: {args.attestation_url.strip()}")


if __name__ == "__main__":
    main()
