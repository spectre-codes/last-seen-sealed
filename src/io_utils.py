"""Shared I/O, resilient NOAA/Open-Meteo fetching, and index/regions builders for last-seen-sealed."""

import csv
import hashlib
import io
import json
import subprocess
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import requests

from src.model import classify_basin

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
ROUNDS_DIR = DATA_DIR / "rounds"
SCORES_DIR = DATA_DIR / "scores"
INDEX_PATH = DATA_DIR / "index.json"
REGIONS_PATH = DATA_DIR / "regions.json"

OSMC_ENDPOINTS = [
    "https://erddap.aoml.noaa.gov/gdp/erddap/tabledap/OSMC_RealTime.csv",
    "https://osmc.noaa.gov/erddap/tabledap/OSMC_flattened.csv",
    "https://osmc.noaa.gov/erddap/tabledap/OSMC_30day.csv",
]
OM_MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
OM_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ALT_PREDICTOR_NAMES = ("plain_current", "part_way_75", "next-method-1")

MAX_RETRY_WINDOW_S = 20 * 60  # Up to 20 minutes with growing delays for 429 / NOAA errors
MIN_REGION_DISTINCT_BUOYS = 20


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def current_git_commit() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=str(ROOT), stderr=subprocess.DEVNULL, text=True
        ).strip()
        return out
    except Exception:
        return "uncommitted"


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": "last-seen-sealed/1.0 (+https://github.com/spectre-codes/last-seen-sealed)"})
    return s


def fetch_osmc_drifters(
    session: requests.Session,
    t_start: datetime,
    t_end: datetime,
    max_wait_s: int = MAX_RETRY_WINDOW_S,
) -> Tuple[List[Tuple[str, str, float, float]], str]:
    """
    Fetch worldwide DRIFTING BUOYS (GENERIC) fixes between t_start and t_end.
    Follows redirects and falls back across OSMC ERDDAP mirrors, retrying up to max_wait_s.
    """
    ta = iso_z(t_start)
    tb = iso_z(t_end)
    query = (
        f"?platform_code,time,latitude,longitude"
        f'&platform_type="DRIFTING BUOYS (GENERIC)"'
        f"&time>={ta}&time<={tb}"
    )

    started = time.monotonic()
    delay = 5.0
    attempt = 0
    last_err = None

    while True:
        attempt += 1
        for base in OSMC_ENDPOINTS:
            url = base + query
            try:
                r = session.get(url, timeout=90, allow_redirects=True)
                if r.status_code == 404:
                    # Endpoint doesn't have that dataset or no rows in window (ERDDAP 404 on empty query)
                    if "Your query produced no matching results" in r.text:
                        return [], r.url
                    last_err = f"HTTP 404 from {base}: {r.text[:180]}"
                    continue
                if r.status_code in (429, 500, 502, 503, 504):
                    last_err = f"HTTP {r.status_code} from {base}"
                    continue
                r.raise_for_status()
                rows: List[Tuple[str, str, float, float]] = []
                reader = csv.reader(io.StringIO(r.text))
                header = next(reader, None)
                units = next(reader, None)
                if not header or not units:
                    last_err = f"Malformed CSV from {base}"
                    continue
                for rec in reader:
                    if len(rec) < 4:
                        continue
                    pid, ts, lat_s, lon_s = rec[0].strip(), rec[1].strip(), rec[2].strip(), rec[3].strip()
                    if not pid or not ts or lat_s in ("", "NaN") or lon_s in ("", "NaN"):
                        continue
                    try:
                        lat, lon = float(lat_s), float(lon_s)
                    except ValueError:
                        continue
                    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 360.0):
                        continue
                    if lon > 180.0:
                        lon -= 360.0
                    rows.append((pid, ts, lat, lon))
                return rows, r.url
            except Exception as exc:
                last_err = f"{base}: {exc}"

        elapsed = time.monotonic() - started
        if elapsed + delay > max_wait_s:
            raise RuntimeError(f"NOAA OSMC fetch failed after {elapsed:.0f}s ({attempt} rounds): {last_err}")
        print(f"  [NOAA retry #{attempt}] waiting {delay:.0f}s (last error: {last_err})", flush=True)
        time.sleep(delay)
        delay = min(180.0, delay * 1.7)


def fetch_open_meteo_marine_batch(
    session: requests.Session,
    lats: List[float],
    lons: List[float],
    start_date: str,
    end_date: str,
    hourly: str,
    max_wait_s: int = MAX_RETRY_WINDOW_S,
) -> Tuple[List[dict], int]:
    """
    Fetch Open-Meteo Marine batch (up to 25 coords). Retries 429/5xx with growing delays up to max_wait_s.
    Returns (list_of_location_dicts, n_429_hits).
    """
    params = {
        "latitude": ",".join(f"{x:.4f}" for x in lats),
        "longitude": ",".join(f"{x:.4f}" for x in lons),
        "hourly": hourly,
        "start_date": start_date,
        "end_date": end_date,
        "timezone": "UTC",
    }

    started = time.monotonic()
    delay = 10.0
    attempt = 0
    hits_429 = 0
    last_err = None

    while True:
        attempt += 1
        try:
            r = session.get(OM_MARINE_URL, params=params, timeout=60)
            if r.status_code == 429:
                hits_429 += 1
                last_err = f"HTTP 429: {r.text[:160]}"
            elif r.status_code in (500, 502, 503, 504):
                last_err = f"HTTP {r.status_code}: {r.text[:160]}"
            else:
                r.raise_for_status()
                data = r.json()
                items = data if isinstance(data, list) else [data]
                if len(items) != len(lats):
                    raise RuntimeError(f"Open-Meteo returned {len(items)} items for {len(lats)} coords")
                return items, hits_429
        except requests.RequestException as exc:
            last_err = str(exc)

        elapsed = time.monotonic() - started
        if elapsed + delay > max_wait_s:
            raise RuntimeError(
                f"Open-Meteo Marine failed after {elapsed:.0f}s ({attempt} attempts, {hits_429} x 429): {last_err}"
            )
        print(f"  [Open-Meteo retry #{attempt}] waiting {delay:.0f}s ({last_err})", flush=True)
        time.sleep(delay)
        delay = min(180.0, delay * 1.6)


def fetch_open_meteo_forecast_wind_batch(
    session: requests.Session,
    lats: List[float],
    lons: List[float],
    start_date: str,
    end_date: str,
    max_wait_s: int = MAX_RETRY_WINDOW_S,
) -> Tuple[List[dict], int]:
    """
    Fetch Open-Meteo Forecast API 10m wind (m/s, meteorological FROM) for up to 25 coords.
    Retries 429/5xx with growing delays up to max_wait_s. Returns (raw_items, n_429_hits).
    """
    params = {
        "latitude": ",".join(f"{x:.4f}" for x in lats),
        "longitude": ",".join(f"{x:.4f}" for x in lons),
        "hourly": "wind_speed_10m,wind_direction_10m",
        "wind_speed_unit": "ms",
        "start_date": start_date,
        "end_date": end_date,
        "timezone": "UTC",
    }

    started = time.monotonic()
    delay = 10.0
    attempt = 0
    hits_429 = 0
    last_err = None

    while True:
        attempt += 1
        try:
            r = session.get(OM_FORECAST_URL, params=params, timeout=60)
            if r.status_code == 429:
                hits_429 += 1
                last_err = f"HTTP 429: {r.text[:160]}"
            elif r.status_code in (500, 502, 503, 504):
                last_err = f"HTTP {r.status_code}: {r.text[:160]}"
            else:
                r.raise_for_status()
                data = r.json()
                items = data if isinstance(data, list) else [data]
                if len(items) != len(lats):
                    raise RuntimeError(f"Open-Meteo Forecast returned {len(items)} items for {len(lats)} coords")
                return items, hits_429
        except requests.RequestException as exc:
            last_err = str(exc)

        elapsed = time.monotonic() - started
        if elapsed + delay > max_wait_s:
            raise RuntimeError(
                f"Open-Meteo Forecast failed after {elapsed:.0f}s ({attempt} attempts, {hits_429} x 429): {last_err}"
            )
        print(f"  [Open-Meteo Wind retry #{attempt}] waiting {delay:.0f}s ({last_err})", flush=True)
        time.sleep(delay)
        delay = min(180.0, delay * 1.6)


def _load_existing_metadata(index_path: Path) -> Tuple[Dict[str, Optional[str]], Dict[str, List[dict]]]:
    if not index_path.exists():
        return {}, {}
    try:
        idx = json.loads(index_path.read_text(encoding="utf-8"))
        att = {r["round_id"]: r.get("attestation_url") for r in idx.get("rounds", [])}
        proofs = {r["round_id"]: r["proofs"] for r in idx.get("rounds", []) if "proofs" in r}
        return att, proofs
    except Exception:
        return {}, {}


def rebuild_index_and_regions(
    data_dir: Path = DATA_DIR,
    attestation_overrides: Optional[Dict[str, str]] = None,
    proofs_overrides: Optional[Dict[str, List[dict]]] = None,
    now_dt: Optional[datetime] = None,
) -> Tuple[dict, dict]:
    """
    Rebuild data/index.json and data/regions.json deterministically from data/rounds/ and data/scores/.
    Deduplicates totals and regions to at most ONE scored observation per buoy per UTC day
    (its earliest round that UTC day).
    """
    rounds_dir = data_dir / "rounds"
    scores_dir = data_dir / "scores"
    index_path = data_dir / "index.json"
    regions_path = data_dir / "regions.json"
    rounds_dir.mkdir(parents=True, exist_ok=True)
    scores_dir.mkdir(parents=True, exist_ok=True)

    now_str = iso_z(now_dt or utc_now())
    existing_att, existing_proofs = _load_existing_metadata(index_path)
    if attestation_overrides:
        existing_att.update(attestation_overrides)
    if proofs_overrides:
        existing_proofs.update(proofs_overrides)

    round_files = sorted(rounds_dir.glob("*.json"))
    round_entries = []
    # Deduplicated scored cases for totals & regions: (platform_code, utc_day) -> dict
    # Process rounds chronologically by sealed_at so earliest round that UTC day wins.
    loaded_rounds = []
    for rf in round_files:
        rdata = json.loads(rf.read_text(encoding="utf-8"))
        loaded_rounds.append((rdata["sealed_at"], rf, rdata))
    loaded_rounds.sort(key=lambda x: x[0])

    dedup_scored: Dict[Tuple[str, str], dict] = {}
    dedup_alt: Dict[str, Dict[Tuple[str, str], dict]] = {name: {} for name in ALT_PREDICTOR_NAMES}

    for sealed_at, rf, rdata in loaded_rounds:
        rid = rdata["round_id"]
        cases = rdata.get("cases", [])
        n_cases = len(cases)
        t_targets = [c["t_target"] for c in cases]
        t_target_min = min(t_targets) if t_targets else None
        t_target_max = max(t_targets) if t_targets else None

        sf = scores_dir / f"{rid}.json"
        if sf.exists():
            sdata = json.loads(sf.read_text(encoding="utf-8"))
            score_path = f"data/scores/{rid}.json"
            sc_by_id = {c["case_id"]: c for c in sdata.get("cases", [])}
        else:
            sdata = None
            score_path = None
            sc_by_id = {}

        n_scored = 0
        n_pending = 0
        n_no_fix = 0
        utc_day = sealed_at[:10]

        for c in cases:
            sc = sc_by_id.get(c["case_id"])
            st = sc["status"] if sc else "pending"
            if st == "scored":
                n_scored += 1
                dedup_key = (c["platform_code"], utc_day)
                basin = c.get("basin") or classify_basin(c["lat0"], c["lon0"])
                if dedup_key not in dedup_scored:
                    dedup_scored[dedup_key] = {
                        "platform_code": c["platform_code"],
                        "utc_day": utc_day,
                        "basin": basin,
                        "miss_last_seen_km": sc["miss_last_seen_km"],
                        "miss_app_km": sc["miss_app_km"],
                        "found_a": bool(sc["found_a"]),
                        "found_b": bool(sc["found_b"]),
                        "alt_scores": sc.get("alt_scores"),
                    }
                sc_alts = sc.get("alt_scores") or {}
                for alt_name in ALT_PREDICTOR_NAMES:
                    if alt_name in sc_alts and dedup_key not in dedup_alt[alt_name]:
                        dedup_alt[alt_name][dedup_key] = {
                            "platform_code": c["platform_code"],
                            "utc_day": utc_day,
                            "basin": basin,
                            "miss_km": sc_alts[alt_name]["miss_km"],
                            "found": bool(sc_alts[alt_name]["found"]),
                        }
            elif st == "no_fix":
                n_no_fix += 1
            else:
                n_pending += 1

        if n_scored == 0 and n_pending > 0:
            r_status = "open"
        elif n_pending > 0:
            r_status = "partial"
        else:
            r_status = "scored"

        entry = {
            "round_id": rid,
            "sealed_at": sealed_at,
            "t_target_min": t_target_min,
            "t_target_max": t_target_max,
            "n_cases": n_cases,
            "n_scored": n_scored,
            "n_pending": n_pending,
            "n_no_fix": n_no_fix,
            "status": r_status,
            "seal_path": f"data/rounds/{rid}.json",
            "score_path": score_path,
            "sha256": file_sha256(rf),
            "attestation_url": existing_att.get(rid),
        }
        if rid in existing_proofs:
            entry["proofs"] = existing_proofs[rid]
        round_entries.append(entry)

    # Compute deduplicated overall totals
    scored_list = list(dedup_scored.values())
    n_tot = len(scored_list)
    if n_tot > 0:
        found_a_tot = sum(1 for x in scored_list if x["found_a"])
        found_b_tot = sum(1 for x in scored_list if x["found_b"])
        med_naive = round(float(np.median([x["miss_last_seen_km"] for x in scored_list])), 2)
        med_app = round(float(np.median([x["miss_app_km"] for x in scored_list])), 2)
    else:
        found_a_tot = 0
        found_b_tot = 0
        med_naive = None
        med_app = None

    alt_totals = {}
    for alt_name in ALT_PREDICTOR_NAMES:
        sub = list(dedup_alt[alt_name].values())
        if sub:
            alt_totals[alt_name] = {
                "n_scored": len(sub),
                "found": sum(1 for a in sub if a["found"]),
                "median_miss_km": round(float(np.median([a["miss_km"] for a in sub])), 2),
            }
        else:
            alt_totals[alt_name] = {"n_scored": 0, "found": 0, "median_miss_km": None}

    index_obj = {
        "schema": "last-seen-index/1",
        "updated_at": now_str,
        "rounds": round_entries,
        "totals": {
            "n_scored": n_tot,
            "found_a": found_a_tot,
            "found_b": found_b_tot,
            "median_miss_last_seen_km": med_naive,
            "median_miss_app_km": med_app,
            "alt_totals": alt_totals,
        },
    }

    # Build data/regions.json grouped by classify_basin (each buoy at most once per UTC day)
    by_basin: Dict[str, List[dict]] = defaultdict(list)
    for x in scored_list:
        by_basin[x["basin"]].append(x)

    alt_by_basin: Dict[str, Dict[str, List[dict]]] = {
        alt_name: defaultdict(list) for alt_name in ALT_PREDICTOR_NAMES
    }
    for alt_name in ALT_PREDICTOR_NAMES:
        for a in dedup_alt[alt_name].values():
            alt_by_basin[alt_name][a["basin"]].append(a)

    regions_list = []
    for bname in sorted(by_basin.keys()):
        sub = by_basin[bname]
        distinct_buoys = len({x["platform_code"] for x in sub})
        reg_alts = {}
        for alt_name in ALT_PREDICTOR_NAMES:
            asub = alt_by_basin[alt_name].get(bname, [])
            if asub:
                reg_alts[alt_name] = {
                    "scored_cases": len(asub),
                    "median_miss_km": round(float(np.median([a["miss_km"] for a in asub])), 2),
                    "found": sum(1 for a in asub if a["found"]),
                }
            else:
                reg_alts[alt_name] = {"scored_cases": 0, "median_miss_km": None, "found": 0}

        regions_list.append({
            "basin": bname,
            "status": "ok" if distinct_buoys >= MIN_REGION_DISTINCT_BUOYS else "not enough data",
            "scored_cases": len(sub),
            "distinct_buoys": distinct_buoys,
            "median_miss_last_seen_km": round(float(np.median([x["miss_last_seen_km"] for x in sub])), 2),
            "median_miss_app_km": round(float(np.median([x["miss_app_km"] for x in sub])), 2),
            "found_a": sum(1 for x in sub if x["found_a"]),
            "found_b": sum(1 for x in sub if x["found_b"]),
            "alt_scores": reg_alts,
        })

    regions_obj = {
        "schema": "last-seen-regions/1",
        "updated_at": now_str,
        "min_distinct_buoys": MIN_REGION_DISTINCT_BUOYS,
        "regions": regions_list,
    }

    index_path.write_text(json.dumps(index_obj, indent=2) + "\n", encoding="utf-8")
    regions_path.write_text(json.dumps(regions_obj, indent=2) + "\n", encoding="utf-8")
    return index_obj, regions_obj
