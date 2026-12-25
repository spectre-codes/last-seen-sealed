"""LAST SEEN, next drift formula and line search. Plain Python, no libraries.
Self-test:  python3 new_method.py      (needs reference_cases.json beside it)
Units: km, hours, m/s. x = east, y = north, last seen point = (0, 0).
Coefficients: least squares on 7,329 cases of the TUNE half (see RESULTS.md)."""
import json, math, os

A = complex(0.6562627, 0.0218214)   # share of the current path
B = complex(0.5849722, -0.1572428)  # km of drift in 24 h for each m/s of mean wind
STENCIL_KM = 0.35 * 111.32          # centre, N, S, E, W points are 0.35 degrees away

def current_path(u, v):
    """u, v: 5 lists (centre, N, S, E, W) of 25 hourly currents in m/s. RK2, 48 half-hour steps, factor 1.0."""
    def at(q, x, y, t):
        i = min(int(t), 23); f = t - i
        c, n, s, e, w = [k[i] * (1 - f) + k[i + 1] * f for k in q]
        fx = max(-1.5, min(1.5, x / STENCIL_KM)); fy = max(-1.5, min(1.5, y / STENCIL_KM))
        return 3.6 * (c + (e - w) / 2 * fx + (n - s) / 2 * fy)
    x = y = 0.0
    for k in range(48):
        t = k * 0.5
        mx, my = x + at(u, x, y, t) * 0.25, y + at(v, x, y, t) * 0.25
        x, y = x + at(u, mx, my, t + 0.25) * 0.5, y + at(v, mx, my, t + 0.25) * 0.5
    return x, y

def predict(u, v, wind_u, wind_v, lat):
    """wind_u, wind_v: 24 hourly 10 m winds at the start point, direction the wind blows TOWARDS."""
    c = complex(*current_path(u, v)); w = complex(sum(wind_u) / len(wind_u), sum(wind_v) / len(wind_v))
    if lat < 0: c, w = c.conjugate(), w.conjugate()
    p = A * c + B * w
    if lat < 0: p = p.conjugate()
    return p.real, p.imag

def cut(points, tank):
    out, left = [points[0]], tank
    for a, b in zip(points, points[1:]):
        d = math.dist(a, b)
        if d >= left:
            f = left / d if d else 0
            return out + [(a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)]
        out.append(b); left -= d
    return out

def search_path(px, py, lat, tank=120.0):
    """Way points from the last seen point: travel, then square (short drift) or lines across the drift."""
    D = math.hypot(px, py); k = math.sqrt(tank / 120)
    if D < 7:
        x, y, pts, leg, j = px, py, [(0.0, 0.0), (px, py)], 4.0, 0
        while sum(math.dist(a, b) for a, b in zip(pts, pts[1:])) < tank:
            dx, dy = ((1, 0), (0, 1), (-1, 0), (0, -1))[j % 4]
            x += dx * leg; y += dy * leg; pts.append((x, y)); j += 1
            if j % 2 == 0: leg += 4.0
        return cut(pts, tank)
    ux, uy = px / D, py / D; m = -1 if lat < 0 else 1
    half = (6.0 if D > 22 else 8.0) * k; along = max(D - 8 * k, 0); pts = [(0.0, 0.0)]; side = 1
    for j in range(60):
        for c in (-side * half, side * half):
            pts.append((ux * along - uy * c * m, uy * along + ux * c * m))
        along += 4.0; side = -side
    return cut(pts, tank)

def closest(path, tx, ty):
    best = 1e9
    for (ax, ay), (bx, by) in zip(path, path[1:]):
        dx, dy = bx - ax, by - ay; q = dx * dx + dy * dy
        t = max(0, min(1, ((tx - ax) * dx + (ty - ay) * dy) / q)) if q else 0
        best = min(best, math.hypot(tx - ax - t * dx, ty - ay - t * dy))
    return best

if __name__ == '__main__':
    R = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'reference_cases.json')))
    for r in R['cases']:
        p = predict(r['u'], r['v'], r['wind_u'], r['wind_v'], r['lat0'])
        assert math.dist(p, r['predicted_km']) < 0.05, (r['buoy'], p, r['predicted_km'])
        assert (closest(search_path(*p, r['lat0']), *r['true_km']) <= 2) == r['found'], r['buoy']
    print(len(R['cases']), 'reference cases agree')
