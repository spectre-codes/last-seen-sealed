"""
Frozen LAST SEEN drift and search geometry model.
Copied unchanged from validation/evaluate_last_seen.py and validation/fetch_buoys_and_env.py.

Locked main parameters (tuned on 55 Jan-May 2026 NOAA buoys, tested blind on 173 Jun-Dec 2026 buoys):
- use_spatial = True
- alpha_c = 1.15
- alpha_w = 0.0
- theta_w = 0.0
- n_steps = 48 (RK2 midpoint)
- start_fraction = 1.0 (100% of predicted drift)
- fuel_km = 120.0, sight_radius_km = 2.0, track_spacing_km = 4.0
"""

import math
from datetime import datetime, timezone
from typing import Dict, Tuple

import numpy as np

# Frozen main model config
FROZEN_CONFIG = {
    "use_spatial": True,
    "alpha_c": 1.15,
    "alpha_w": 0.0,
    "theta_w": 0.0,
    "n_steps": 48,
    "stencil_deg": 0.35,
    "start_fraction": 1.0,
    "fuel_km": 120.0,
    "sight_radius_km": 2.0,
    "track_spacing_km": 4.0,
}

FUEL_KM = 120.0
R_SIGHT_KM = 2.0
TRACK_SPACING_KM = 4.0
STENCIL_DEG = 0.35


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def wrap_lon(lon: float) -> float:
    return ((lon + 180.0) % 360.0) - 180.0


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(((lon2 - lon1 + 180.0) % 360.0) - 180.0)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def classify_basin(lat: float, lon: float) -> str:
    lon = ((lon + 180.0) % 360.0) - 180.0
    if lat < -40.0:
        return "Southern Ocean"
    if 20.0 <= lon <= 120.0 and lat < 30.0:
        return "Indian Ocean"
    if -70.0 <= lon <= 20.0:
        if lat >= 0.0:
            if -6.0 <= lon <= 37.0 and 30.0 <= lat <= 46.0:
                return "Mediterranean"
            return "North Atlantic"
        return "South Atlantic"
    if -100.0 <= lon < -70.0 and lat >= 10.0:
        if lat > 18.0 or lon > -84.0:
            return "North Atlantic"
    if lat >= 0.0:
        return "North Pacific"
    return "South Pacific"


def latlon_to_xy_km(lat: float, lon: float, lat0: float, lon0: float) -> Tuple[float, float]:
    dlat = lat - lat0
    dlon = ((lon - lon0 + 180.0) % 360.0) - 180.0
    x = dlon * 111.3195 * math.cos(math.radians(lat0))
    y = dlat * 111.1329
    return x, y


def xy_km_to_latlon(x: float, y: float, lat0: float, lon0: float) -> Tuple[float, float]:
    lat = lat0 + y / 111.1329
    cos_lat = max(math.cos(math.radians(lat0)), 0.1)
    lon = ((lon0 + x / (111.3195 * cos_lat) + 180.0) % 360.0) - 180.0
    return lat, lon


def interp_time(arr: np.ndarray, t_h: float) -> float:
    n = len(arr)
    if t_h <= 0.0:
        return float(arr[0])
    if t_h >= n - 1:
        return float(arr[-1])
    i = int(t_h)
    f = t_h - i
    return float(arr[i] * (1.0 - f) + arr[i + 1] * f)


def build_stencil_uv(
    lat0: float,
    lon0: float,
    hours_utc: list,
    marine_stencil: Dict[str, dict],
    t_start: str,
    t_end: str,
) -> dict:
    """Prepare hourly u,v arrays (km/h) from Open-Meteo 5-point marine stencil."""
    t_s = parse_iso(t_start)
    t_e = parse_iso(t_end)
    h0_str = hours_utc[0]
    h0 = parse_iso(h0_str if h0_str.endswith("Z") else h0_str + ":00Z")
    t_start_h = (t_s - h0).total_seconds() / 3600.0
    t_end_h = (t_e - h0).total_seconds() / 3600.0

    stencil_uv = {}
    for tag, st in marine_stencil.items():
        vel = np.array(st["vel_kmh"], dtype=np.float64)
        rad = np.radians(np.array(st["dir_deg"], dtype=np.float64))
        # Open-Meteo ocean_current_direction is TOWARDS (0=N, 90=E)
        u = vel * np.sin(rad)
        v = vel * np.cos(rad)
        sx, sy = latlon_to_xy_km(st["lat"], st["lon"], lat0, lon0)
        stencil_uv[tag] = {"x": sx, "y": sy, "u": u, "v": v}

    return {
        "lat0": lat0,
        "lon0": lon0,
        "hemi_sign": 1.0 if lat0 >= 0.0 else -1.0,
        "t_start_h": t_start_h,
        "t_end_h": t_end_h,
        "stencil_uv": stencil_uv,
    }


def sample_current_uv_scalar(pc: dict, x: float, y: float, t_h: float, use_spatial: bool) -> Tuple[float, float]:
    st = pc["stencil_uv"]
    c = st["C"]
    uc = interp_time(c["u"], t_h)
    vc = interp_time(c["v"], t_h)
    if not use_spatial or len(st) == 1:
        return uc, vc

    du_x = dv_x = du_y = dv_y = 0.0
    if x >= 0.0 and "E" in st and abs(st["E"]["x"]) > 1.0:
        frac = min(1.0, x / st["E"]["x"])
        du_x = frac * (interp_time(st["E"]["u"], t_h) - uc)
        dv_x = frac * (interp_time(st["E"]["v"], t_h) - vc)
    elif x < 0.0 and "W" in st and abs(st["W"]["x"]) > 1.0:
        frac = min(1.0, x / st["W"]["x"])
        du_x = frac * (interp_time(st["W"]["u"], t_h) - uc)
        dv_x = frac * (interp_time(st["W"]["v"], t_h) - vc)

    if y >= 0.0 and "N" in st and abs(st["N"]["y"]) > 1.0:
        frac = min(1.0, y / st["N"]["y"])
        du_y = frac * (interp_time(st["N"]["u"], t_h) - uc)
        dv_y = frac * (interp_time(st["N"]["v"], t_h) - vc)
    elif y < 0.0 and "S" in st and abs(st["S"]["y"]) > 1.0:
        frac = min(1.0, y / st["S"]["y"])
        du_y = frac * (interp_time(st["S"]["u"], t_h) - uc)
        dv_y = frac * (interp_time(st["S"]["v"], t_h) - vc)

    return uc + du_x + du_y, vc + dv_x + dv_y


def integrate_drift(
    pc: dict,
    alpha_c: float = 1.15,
    alpha_w: float = 0.0,
    theta_deg: float = 0.0,
    use_spatial: bool = True,
    n_steps: int = 48,
) -> Tuple[float, float]:
    """Deterministic RK2 midpoint Lagrangian integration from t_start_h to t_end_h starting at (0, 0)."""
    assert alpha_w == 0.0, "Sealed model freezes alpha_w = 0.0"
    t0 = pc["t_start_h"]
    dt = (pc["t_end_h"] - t0) / n_steps
    x, y = 0.0, 0.0
    for k in range(n_steps):
        tk = t0 + k * dt
        uc1, vc1 = sample_current_uv_scalar(pc, x, y, tk, use_spatial)
        u1 = alpha_c * uc1
        v1 = alpha_c * vc1

        xm = x + 0.5 * dt * u1
        ym = y + 0.5 * dt * v1
        tm = tk + 0.5 * dt
        uc2, vc2 = sample_current_uv_scalar(pc, xm, ym, tm, use_spatial)
        u2 = alpha_c * uc2
        v2 = alpha_c * vc2

        x += dt * u2
        y += dt * v2
    return x, y


def predict_case(
    lat0: float,
    lon0: float,
    hours_utc: list,
    marine_stencil: Dict[str, dict],
    t_start: str,
    t_end: str,
) -> dict:
    """Compute main prediction (alpha_c=1.15) and alternative predictions (plain_current, part_way_75)."""
    pc = build_stencil_uv(lat0, lon0, hours_utc, marine_stencil, t_start, t_end)
    x_main, y_main = integrate_drift(pc, alpha_c=1.15, alpha_w=0.0, theta_deg=0.0, use_spatial=True, n_steps=48)
    lat_main, lon_main = xy_km_to_latlon(x_main, y_main, lat0, lon0)

    x_plain, y_plain = integrate_drift(pc, alpha_c=1.0, alpha_w=0.0, theta_deg=0.0, use_spatial=True, n_steps=48)
    lat_plain, lon_plain = xy_km_to_latlon(x_plain, y_plain, lat0, lon0)

    lat_75, lon_75 = xy_km_to_latlon(0.75 * x_main, 0.75 * y_main, lat0, lon0)

    return {
        "lat_pred": round(lat_main, 5),
        "lon_pred": round(lon_main, 5),
        "alt_predictions": {
            "plain_current": {"lat": round(lat_plain, 5), "lon": round(lon_plain, 5)},
            "part_way_75": {"lat": round(lat_75, 5), "lon": round(lon_75, 5)},
        },
    }


def polyline_length(pts: np.ndarray) -> float:
    if len(pts) < 2:
        return 0.0
    diffs = np.diff(pts, axis=0)
    return float(np.sum(np.hypot(diffs[:, 0], diffs[:, 1])))


def truncate_polyline(pts: np.ndarray, max_len: float) -> np.ndarray:
    out = [pts[0].copy()]
    rem = max_len
    for i in range(len(pts) - 1):
        seg = pts[i + 1] - pts[i]
        L = float(math.hypot(seg[0], seg[1]))
        if L <= 1e-12:
            continue
        if L <= rem:
            out.append(pts[i + 1].copy())
            rem -= L
            if rem <= 1e-9:
                break
        else:
            frac = rem / L
            out.append(pts[i] + frac * seg)
            rem = 0.0
            break
    arr = np.array(out, dtype=np.float64)
    assert polyline_length(arr) <= max_len + 1e-5, f"Track exceeded fuel: {polyline_length(arr)}"
    return arr


def expanding_square_track(cx: float, cy: float, fuel_km: float = FUEL_KM, spacing_km: float = TRACK_SPACING_KM) -> np.ndarray:
    """Standard IAMSAR expanding square search centered at (cx, cy), truncated to exact fuel_km."""
    pts = [[cx, cy]]
    dirs = [(0.0, 1.0), (1.0, 0.0), (0.0, -1.0), (-1.0, 0.0)]  # N, E, S, W
    x, y = cx, cy
    total = 0.0
    step_mult = 1
    d_idx = 0
    while total < fuel_km - 1e-9:
        for _ in range(2):
            leg = step_mult * spacing_km
            dx, dy = dirs[d_idx % 4]
            x += dx * leg
            y += dy * leg
            pts.append([x, y])
            total += leg
            d_idx += 1
            if total >= fuel_km - 1e-9:
                break
        step_mult += 1
    return truncate_polyline(np.array(pts, dtype=np.float64), fuel_km)


def transit_adjusted_track(origin: Tuple[float, float], target_track: np.ndarray, fuel_km: float = FUEL_KM) -> np.ndarray:
    p0 = np.array([[origin[0], origin[1]]], dtype=np.float64)
    return truncate_polyline(np.vstack([p0, target_track]), fuel_km)


def min_dist_points_to_polyline(points: np.ndarray, track: np.ndarray) -> np.ndarray:
    n = len(points)
    min_d2 = np.full(n, np.inf, dtype=np.float64)
    for i in range(len(track) - 1):
        a = track[i]
        b = track[i + 1]
        ab = b - a
        ab2 = float(ab[0] * ab[0] + ab[1] * ab[1])
        ap = points - a
        if ab2 <= 1e-12:
            d2 = ap[:, 0] ** 2 + ap[:, 1] ** 2
        else:
            t = np.clip((ap[:, 0] * ab[0] + ap[:, 1] * ab[1]) / ab2, 0.0, 1.0)
            proj_x = a[0] + t * ab[0]
            proj_y = a[1] + t * ab[1]
            d2 = (points[:, 0] - proj_x) ** 2 + (points[:, 1] - proj_y) ** 2
        min_d2 = np.minimum(min_d2, d2)
    return np.sqrt(min_d2)


def point_to_polyline_dist(px: float, py: float, track: np.ndarray) -> float:
    return float(min_dist_points_to_polyline(np.array([[px, py]], dtype=np.float64), track)[0])


def score_search_pair(
    lat0: float,
    lon0: float,
    lat_pred: float,
    lon_pred: float,
    lat_true: float,
    lon_true: float,
    fuel_km: float = FUEL_KM,
    r_sight_km: float = R_SIGHT_KM,
    spacing_km: float = TRACK_SPACING_KM,
    travel_paid: bool = True,
) -> dict:
    """Compute misses and found flags for strategy (a) and strategy (b) on a single buoy."""
    x_pred, y_pred = latlon_to_xy_km(lat_pred, lon_pred, lat0, lon0)
    x_true, y_true = latlon_to_xy_km(lat_true, lon_true, lat0, lon0)

    trk_a = expanding_square_track(0.0, 0.0, fuel_km, spacing_km)
    trk_b = expanding_square_track(x_pred, y_pred, fuel_km, spacing_km)
    if travel_paid:
        trk_b = transit_adjusted_track((0.0, 0.0), trk_b, fuel_km)

    da = point_to_polyline_dist(x_true, y_true, trk_a)
    db = point_to_polyline_dist(x_true, y_true, trk_b)

    return {
        "miss_last_seen_km": round(haversine_km(lat0, lon0, lat_true, lon_true), 2),
        "miss_app_km": round(haversine_km(lat_pred, lon_pred, lat_true, lon_true), 2),
        "found_a": bool(da <= r_sight_km),
        "found_b": bool(db <= r_sight_km),
    }


def score_single_target(
    lat0: float,
    lon0: float,
    lat_alt: float,
    lon_alt: float,
    lat_true: float,
    lon_true: float,
    fuel_km: float = FUEL_KM,
    r_sight_km: float = R_SIGHT_KM,
    spacing_km: float = TRACK_SPACING_KM,
    travel_paid: bool = True,
) -> dict:
    """Score an alternative prediction with the same fuel tank and travel_paid rule."""
    x_alt, y_alt = latlon_to_xy_km(lat_alt, lon_alt, lat0, lon0)
    x_true, y_true = latlon_to_xy_km(lat_true, lon_true, lat0, lon0)
    trk = expanding_square_track(x_alt, y_alt, fuel_km, spacing_km)
    if travel_paid:
        trk = transit_adjusted_track((0.0, 0.0), trk, fuel_km)
    d = point_to_polyline_dist(x_true, y_true, trk)
    return {
        "miss_km": round(haversine_km(lat_alt, lon_alt, lat_true, lon_true), 2),
        "found": bool(d <= r_sight_km),
    }
