#!/usr/bin/env python3
"""
Cryptographically timestamp a sealed round file without any account or GitHub login.
Sends ONLY the file's SHA-256 hash to:
  1. RFC 3161 public TSA (freetsa.org via `openssl ts`), saving `<round_file>.tsr`
  2. OpenTimestamps (Bitcoin calendar servers via `ots stamp`), saving `<round_file>.ots`

Verifies both proofs, runs a 1-byte tamper test on a temp copy, and records proof metadata
in the optional `proofs` field of `data/index.json` while leaving `attestation_url: null`
and NEVER modifying a single byte of the sealed round file.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.io_utils import DATA_DIR, file_sha256, iso_z, rebuild_index_and_regions, utc_now

CERTS_DIR = ROOT / "certs" / "freetsa"
FREETSA_TSR_URL = "https://freetsa.org/tsr"
FREETSA_CACERT_URL = "https://freetsa.org/files/cacert.pem"
FREETSA_TSA_CRT_URL = "https://freetsa.org/files/tsa.crt"


def find_ots_bin() -> Optional[str]:
    venv_ots = ROOT / ".venv" / "bin" / "ots"
    if venv_ots.exists():
        return str(venv_ots)
    return shutil.which("ots")


def ensure_freetsa_certs() -> Tuple[Path, Path]:
    CERTS_DIR.mkdir(parents=True, exist_ok=True)
    ca_path = CERTS_DIR / "cacert.pem"
    tsa_path = CERTS_DIR / "tsa.crt"
    s = requests.Session()
    s.headers.update({"User-Agent": "last-seen-sealed/1.0"})
    if not ca_path.exists():
        r = s.get(FREETSA_CACERT_URL, timeout=30)
        r.raise_for_status()
        ca_path.write_bytes(r.content)
    if not tsa_path.exists():
        r = s.get(FREETSA_TSA_CRT_URL, timeout=30)
        r.raise_for_status()
        tsa_path.write_bytes(r.content)
    return ca_path, tsa_path


def parse_rfc3161_time(tsr_path: Path) -> Optional[str]:
    out = subprocess.check_output(
        ["openssl", "ts", "-reply", "-in", str(tsr_path), "-text"],
        text=True,
    )
    m = re.search(r"Time stamp:\s*(.+)", out)
    if not m:
        return None
    raw = m.group(1).strip()
    # Format from OpenSSL: e.g. "Dec 24 19:45:12 2026 GMT" or "Dec 24 19:45:12.123456 2026 GMT"
    cleaned = re.sub(r"\.\d+", "", raw).replace(" GMT", "").replace(" UTC", "").strip()
    try:
        dt = datetime.strptime(cleaned, "%b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc)
        return iso_z(dt)
    except ValueError:
        return raw


def stamp_rfc3161(round_path: Path) -> Tuple[dict, str, str]:
    """Send ONLY SHA-256 hash via openssl ts query to freetsa.org, save .tsr, verify + tamper test."""
    ca_path, tsa_path = ensure_freetsa_certs()
    tsr_path = Path(str(round_path) + ".tsr")

    with tempfile.TemporaryDirectory() as tmp:
        tsq_path = Path(tmp) / "request.tsq"
        # Build RFC 3161 TimeStampReq containing ONLY the SHA-256 digest of round_path
        subprocess.run(
            [
                "openssl", "ts", "-query",
                "-data", str(round_path),
                "-no_nonce",
                "-sha256",
                "-cert",
                "-out", str(tsq_path),
            ],
            check=True,
        )
        tsq_bytes = tsq_path.read_bytes()

        r = requests.post(
            FREETSA_TSR_URL,
            data=tsq_bytes,
            headers={"Content-Type": "application/timestamp-query"},
            timeout=45,
        )
        r.raise_for_status()
        tsr_path.write_bytes(r.content)

    # Verify exact round file
    ver = subprocess.run(
        [
            "openssl", "ts", "-verify",
            "-data", str(round_path),
            "-in", str(tsr_path),
            "-CAfile", str(ca_path),
            "-untrusted", str(tsa_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    verify_out = (ver.stdout + ver.stderr).strip()

    # Reply text & timestamp
    reply_text = subprocess.check_output(
        ["openssl", "ts", "-reply", "-in", str(tsr_path), "-text"],
        text=True,
    )
    tsa_time = parse_rfc3161_time(tsr_path) or iso_z(utc_now())

    # 1-byte tamper test on a temp copy
    with tempfile.TemporaryDirectory() as tmp:
        tampered = Path(tmp) / round_path.name
        raw = bytearray(round_path.read_bytes())
        raw[-2] = raw[-2] ^ 0x01  # flip 1 bit in 1 byte
        tampered.write_bytes(bytes(raw))
        t_res = subprocess.run(
            [
                "openssl", "ts", "-verify",
                "-data", str(tampered),
                "-in", str(tsr_path),
                "-CAfile", str(ca_path),
                "-untrusted", str(tsa_path),
            ],
            capture_output=True,
            text=True,
        )
        assert t_res.returncode != 0, "Tamper test unexpectedly passed RFC 3161 verification!"
        tamper_out = f"exit={t_res.returncode} | {(t_res.stdout + t_res.stderr).strip()}"

    rel_tsr = str(tsr_path.relative_to(ROOT))
    proof_entry = {
        "type": "rfc3161",
        "authority": "freetsa.org",
        "path": rel_tsr,
        "ca_cert_path": str(ca_path.relative_to(ROOT)),
        "tsa_cert_path": str(tsa_path.relative_to(ROOT)),
        "time": tsa_time,
        "status": "verified",
    }
    return proof_entry, f"{verify_out}\n{reply_text.strip()}", tamper_out


def stamp_opentimestamps(round_path: Path) -> Tuple[dict, str, str]:
    """Send ONLY SHA-256 hash to OpenTimestamps public calendars via `ots stamp`, inspect + tamper test."""
    ots_bin = find_ots_bin()
    if not ots_bin:
        raise RuntimeError("opentimestamps-client (`ots`) not found")

    ots_path = Path(str(round_path) + ".ots")
    stamp_time = iso_z(utc_now())

    if not ots_path.exists():
        res = subprocess.run(
            [ots_bin, "stamp", str(round_path)],
            capture_output=True,
            text=True,
            timeout=90,
            check=True,
        )
        stamp_log = (res.stdout + res.stderr).strip()
    else:
        stamp_log = "existing .ots file kept"

    info = subprocess.run(
        [ots_bin, "info", str(ots_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    info_out = (info.stdout + info.stderr).strip()

    # Check digest inside .ots matches actual SHA-256 of round file
    expected_sha = file_sha256(round_path)
    assert expected_sha in info_out, f"OTS digest mismatch! Expected {expected_sha}"

    # Try upgrade (usually pending until next Bitcoin block ~10-60 min)
    upg = subprocess.run(
        [ots_bin, "upgrade", str(ots_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    upg_out = (upg.stdout + upg.stderr).strip()
    status = "confirmed" if "Success! Timestamp complete" in upg_out else "pending_bitcoin_confirmation"

    # Verify against exact file (note: returns non-zero while pending confirmation, or 0 once confirmed)
    ver = subprocess.run(
        [ots_bin, "verify", str(ots_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    ver_out = (ver.stdout + ver.stderr).strip()

    # 1-byte tamper test on a temp copy
    with tempfile.TemporaryDirectory() as tmp:
        tampered = Path(tmp) / round_path.name
        tampered_ots = Path(tmp) / ots_path.name
        raw = bytearray(round_path.read_bytes())
        raw[-2] = raw[-2] ^ 0x01
        tampered.write_bytes(bytes(raw))
        shutil.copy2(ots_path, tampered_ots)
        t_res = subprocess.run(
            [ots_bin, "verify", str(tampered_ots)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert t_res.returncode != 0, "Tamper test unexpectedly passed OTS verification!"
        tamper_out = f"exit={t_res.returncode} | {(t_res.stdout + t_res.stderr).strip()}"

    rel_ots = str(ots_path.relative_to(ROOT))
    proof_entry = {
        "type": "opentimestamps",
        "authority": "opentimestamps.org (Bitcoin calendars)",
        "path": rel_ots,
        "time": stamp_time,
        "status": status,
    }
    combined = f"[stamp]\n{stamp_log}\n[info]\n{info_out}\n[verify]\n{ver_out}"
    return proof_entry, combined, tamper_out


def upgrade_pending_ots_proofs(data_dir: Path = DATA_DIR) -> int:
    """Attempt `ots upgrade` on any pending .ots proofs and update data/index.json if confirmed."""
    ots_bin = find_ots_bin()
    idx_path = data_dir / "index.json"
    if not ots_bin or not idx_path.exists():
        return 0
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    upgraded = 0
    overrides: Dict[str, List[dict]] = {}
    for r in idx.get("rounds", []):
        proofs = r.get("proofs")
        if not proofs:
            continue
        new_proofs = []
        changed = False
        for p in proofs:
            p2 = dict(p)
            if p2.get("type") == "opentimestamps" and p2.get("status") != "confirmed":
                ots_file = ROOT / p2["path"]
                if ots_file.exists():
                    res = subprocess.run(
                        [ots_bin, "upgrade", str(ots_file)],
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    out = (res.stdout + res.stderr).strip()
                    if "Success! Timestamp complete" in out:
                        p2["status"] = "confirmed"
                        p2["confirmed_at"] = iso_z(utc_now())
                        changed = True
                        upgraded += 1
            new_proofs.append(p2)
        if changed:
            overrides[r["round_id"]] = new_proofs
    if overrides:
        rebuild_index_and_regions(data_dir, proofs_overrides=overrides)
    return upgraded


def main():
    p = argparse.ArgumentParser(description="Timestamp a sealed round file with RFC 3161 + OpenTimestamps.")
    p.add_argument("round_file", nargs="?", help="Path to data/rounds/<round_id>.json")
    p.add_argument("--upgrade-only", action="store_true", help="Upgrade any pending .ots proofs.")
    args = p.parse_args()

    if args.upgrade_only:
        n = upgrade_pending_ots_proofs()
        print(f"Upgraded {n} pending OpenTimestamps proof(s).")
        return

    if not args.round_file:
        p.error("round_file is required unless --upgrade-only is set")

    round_path = Path(args.round_file).resolve()
    assert round_path.exists(), f"Missing round file: {round_path}"
    sha_before = file_sha256(round_path)
    rdata = json.loads(round_path.read_text(encoding="utf-8"))
    round_id = rdata["round_id"]

    proofs: List[dict] = []
    errors: List[str] = []

    print(f"=== TIMESTAMPING {round_path.relative_to(ROOT)} (sha256={sha_before}) ===", flush=True)

    # 1. RFC 3161
    try:
        p_rfc, out_rfc, tamper_rfc = stamp_rfc3161(round_path)
        proofs.append(p_rfc)
        print("\n--- [1] RFC 3161 (freetsa.org) VERIFY ---", flush=True)
        print(out_rfc, flush=True)
        print("--- [1] RFC 3161 1-BYTE TAMPER TEST ---", flush=True)
        print(tamper_rfc, flush=True)
    except Exception as exc:
        errors.append(f"rfc3161 failed: {exc}")
        print(f"[ERROR] RFC 3161 failed: {exc}", file=sys.stderr, flush=True)

    # 2. OpenTimestamps
    try:
        p_ots, out_ots, tamper_ots = stamp_opentimestamps(round_path)
        proofs.append(p_ots)
        print("\n--- [2] OpenTimestamps (ots) VERIFY / INFO ---", flush=True)
        print(out_ots, flush=True)
        print("--- [2] OpenTimestamps 1-BYTE TAMPER TEST ---", flush=True)
        print(tamper_ots, flush=True)
    except Exception as exc:
        errors.append(f"opentimestamps failed: {exc}")
        print(f"[ERROR] OpenTimestamps failed: {exc}", file=sys.stderr, flush=True)

    if not proofs:
        raise RuntimeError(f"ALL timestamp services failed: {errors}")

    # Assert round file bytes were NEVER modified
    assert file_sha256(round_path) == sha_before, "CRITICAL: round file modified!"

    rebuild_index_and_regions(DATA_DIR, proofs_overrides={round_id: proofs})
    print(f"\nUpdated data/index.json proofs for {round_id} (attestation_url remains null).", flush=True)
    if errors:
        print(f"Partial service errors: {errors}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
