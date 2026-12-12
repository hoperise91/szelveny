"""Plan 2026-12-12 steps 2-3: gradient (NVDB Lutning) and height profiles, from Copernicus DEM
GLO-30 along Szelvény's centrelines. Shared with Bornă: keep the two copies alike.

Each road's centreline is sampled every STEP_M (metric CRS) and the DEM height read there
(bilinear). On bridges and in tunnels the DEM shows the valley or the mountain, not the deck, so
the height there is interpolated linearly between the structure's ends (bridge/tunnel events).
Heights go through a running median over MEDIAN_M (drops DEM spikes where a road runs along a
cliff or a forest edge), then are averaged over SMOOTH_M (SMOOTH_ENGINEERED_M on motorways and expressways); the gradient at a sample is the height change over
±GRADIENT_HALF_M, signed in the km direction (+ = uphill towards higher km).

Gradient stretches: samples grouped by NVDB class (CLASSES) and, above the flattest class, by
direction; stretches shorter than MIN_M join their longer neighbour. Each becomes an
attribute_event of type 'gradient', value '<class>:<mean %, signed>' ('5_7:+6.2').
Height profiles (szelveny.road_profile): the smoothed heights every PROFILE_STEP_M (coarser on long
roads, at most PROFILE_MAX points), with the total climb in each direction.

About ±1 % on open ground: a 30 m terrain model smooths cuttings and embankments.
Run after `make attributes` (bridges and tunnels); skipped when the DEM is not downloaded.
"""

import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import psycopg
import rasterio
from pyproj import Transformer

from szelveny import sources
from szelveny.config import CRS_METRIC, CRS_STORAGE, DATA_RAW, PG_DSN
from szelveny.curves import _pieces

SCHEMA = "szelveny"
STEP_M = 15.0
SMOOTH_M = 100.0
MEDIAN_M = 150.0
# Motorways and expressways are built smooth: embankments and viaducts fill the valleys the DEM
# still shows (where OSM has no bridge), so they get a longer window.
SMOOTH_ENGINEERED_M = 300.0
ENGINEERED = ("M",)
GRADIENT_HALF_M = 50.0
MIN_M = 50.0
STRUCTURE_PAD_M = 20.0   # read the ends of a bridge or tunnel this far outside it
CLASSES = [(3, "0_3"), (5, "3_5"), (7, "5_7"), (10, "7_10"), (math.inf, "10_")]
PROFILE_STEP_M = 100.0
PROFILE_MAX = 800
DEM_DIR = DATA_RAW / "copdem"
NODATA = -32767.0


def gradient_class(pct: float) -> int:
    return next(i for i, (bound, _) in enumerate(CLASSES) if abs(pct) < bound)


def tile_name(lat: int, lon: int) -> str:
    ns, ew = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
    return f"Copernicus_DSM_COG_10_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM.tif"


def sample_dem(lon: np.ndarray, lat: np.ndarray, dem_dir: Path = DEM_DIR) -> np.ndarray:
    """Bilinear DEM height at each point (NaN outside the downloaded tiles). One tile in memory
    at a time: points are grouped by tile."""
    h = np.full(len(lon), np.nan)
    tlat, tlon = np.floor(lat).astype(int), np.floor(lon).astype(int)
    for la, lo in set(zip(tlat.tolist(), tlon.tolist())):
        path = dem_dir / tile_name(la, lo)
        if not path.exists():
            continue
        idx = np.flatnonzero((tlat == la) & (tlon == lo))
        with rasterio.open(path) as ds:
            z = ds.read(1).astype(np.float64)
            inv = ~ds.transform
            col, row = inv * (lon[idx], lat[idx])
        z[z <= NODATA + 1] = np.nan
        # pixel centres sit at +0.5; clamp so the 2×2 window stays inside the tile
        c, r = np.clip(col - 0.5, 0, z.shape[1] - 1.001), np.clip(row - 0.5, 0, z.shape[0] - 1.001)
        c0, r0 = c.astype(int), r.astype(int)
        fc, fr = c - c0, r - r0
        h[idx] = (z[r0, c0] * (1 - fc) * (1 - fr) + z[r0, c0 + 1] * fc * (1 - fr)
                  + z[r0 + 1, c0] * (1 - fc) * fr + z[r0 + 1, c0 + 1] * fc * fr)
    return h


def bridge_heights(km: np.ndarray, h: np.ndarray, structures: list[tuple[float, float]]) -> np.ndarray:
    """Heights on bridges and in tunnels replaced by a straight line between their ends."""
    h = h.copy()
    pad = STRUCTURE_PAD_M / 1000
    for f, t in structures:
        inside = (km >= f - pad) & (km <= t + pad)
        if not inside.any():
            continue
        i, j = np.flatnonzero(inside)[[0, -1]]
        a, b = max(i - 1, 0), min(j + 1, len(km) - 1)
        if a == i or b == j or np.isnan(h[a]) or np.isnan(h[b]):
            continue  # the structure runs off the line's end: nothing to anchor it to
        h[i:j + 1] = np.interp(km[i:j + 1], [km[a], km[b]], [h[a], h[b]])
    return h


def median(h: np.ndarray, window_m: float = MEDIAN_M, step_m: float = STEP_M) -> np.ndarray:
    """Running median: drops short spikes (a cliff edge or trees beside the road in the DEM)."""
    pad = min(round(window_m / step_m) // 2, (len(h) - 1) // 2)
    if pad < 1:
        return h
    hp = np.concatenate([np.full(pad, h[0]), h, np.full(pad, h[-1])])
    return np.median(np.lib.stride_tricks.sliding_window_view(hp, 2 * pad + 1), axis=1)


def smooth(h: np.ndarray, window_m: float = SMOOTH_M, step_m: float = STEP_M) -> np.ndarray:
    """Running median (MEDIAN_M), then a moving average over window_m; NaN gaps filled linearly
    first. The ends are padded by point reflection, so a steady slope stays steady to the end."""
    ok = ~np.isnan(h)
    if not ok.any():
        return h
    x = np.arange(len(h))
    h = median(np.interp(x, x[ok], h[ok]), step_m=step_m)
    pad = min(round(window_m / step_m) // 2, len(h) - 1)
    if pad < 1:
        return h
    hp = np.concatenate([2 * h[0] - h[pad:0:-1], h, 2 * h[-1] - h[-2:-pad - 2:-1]])
    cs = np.concatenate([[0.0], np.cumsum(hp)])
    k = 2 * pad + 1
    return (cs[k:] - cs[:-k]) / k


def gradient_pct(km: np.ndarray, hs: np.ndarray) -> np.ndarray:
    """Signed gradient (%) at each sample, over ±GRADIENT_HALF_M (shorter at the ends)."""
    n = len(km)
    k = max(round(GRADIENT_HALF_M / STEP_M), 1)
    i = np.arange(n)
    a, b = np.maximum(i - k, 0), np.minimum(i + k, n - 1)
    dist = (km[b] - km[a]) * 1000
    with np.errstate(invalid="ignore", divide="ignore"):
        g = np.where(dist > 0, (hs[b] - hs[a]) / dist * 100, 0.0)
    return g


def stretches(km: np.ndarray, g: np.ndarray) -> list[tuple[float, float, int, float]]:
    """(km_from, km_to, class index, mean signed %) runs; short runs join a neighbour."""
    cls = np.searchsorted([b for b, _ in CLASSES[:-1]], np.abs(g), side="right")
    key = np.where(cls == 0, 0, cls * np.sign(g)).astype(int)  # flat: direction does not matter
    runs: list[list] = []  # [start index, end index (excl.), key]
    start = 0
    for i in range(1, len(km) + 1):
        if i == len(km) or key[i] != key[start]:
            runs.append([start, i, int(key[start])])
            start = i

    def length(r):
        return (km[min(r[1], len(km) - 1)] - km[r[0]]) * 1000

    # absorb short runs into the longer neighbour, shortest first, until none is left
    while len(runs) > 1:
        short = [i for i, r in enumerate(runs) if length(r) < MIN_M]
        if not short:
            break
        i = min(short, key=lambda i: length(runs[i]))
        left = runs[i - 1] if i > 0 else None
        right = runs[i + 1] if i + 1 < len(runs) else None
        into = left if right is None or (left is not None and length(left) >= length(right)) else right
        into[0], into[1] = min(into[0], runs[i][0]), max(into[1], runs[i][1])
        del runs[i]
        # neighbours with the same key are now adjacent: join them
        j = 1
        while j < len(runs):
            if runs[j][2] == runs[j - 1][2]:
                runs[j - 1][1] = runs[j][1]
                del runs[j]
            else:
                j += 1
    out = []
    for s, e, _ in runs:
        f, t = km[s], km[min(e, len(km) - 1)]
        if t <= f:
            continue
        mean = float(np.mean(g[s:e]))
        out.append((float(f), float(t), gradient_class(mean), mean))
    return out


def profile_points(km: np.ndarray, hs: np.ndarray, road_km: float) -> list[tuple[float, float]]:
    step = max(PROFILE_STEP_M, road_km * 1000 / PROFILE_MAX)
    every = max(round(step / STEP_M), 1)
    idx = np.unique(np.concatenate([np.arange(0, len(km), every), [len(km) - 1]]))
    return [(round(float(km[i]), 3), round(float(hs[i]), 1)) for i in idx]


def road_samples(segs, to_lonlat: Transformer):
    """[(km array, lon, lat)] per continuous piece of a road, every STEP_M."""
    out = []
    for xy, km in _pieces(segs):
        d = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(xy, axis=0).T))])
        if d[-1] < STEP_M:
            continue
        s = np.append(np.arange(0.0, d[-1], STEP_M), d[-1])
        x, y = np.interp(s, d, xy[:, 0]), np.interp(s, d, xy[:, 1])
        lon, lat = to_lonlat.transform(x, y)
        out.append((np.interp(s, d, km), np.asarray(lon), np.asarray(lat)))
    return out


def main() -> int:
    manifest = sources.read_manifest("copdem")
    if not sources.files_present(manifest):
        print("gradient: no DEM (make download SOURCES=copdem), skipped", file=sys.stderr)
        return 0
    from szelveny.attributes import load_roads

    to_lonlat = Transformer.from_crs(CRS_METRIC, CRS_STORAGE, always_xy=True)
    with psycopg.connect(PG_DSN) as conn:
        sources.register(conn, manifest)
        roads, _ = load_roads(conn)
        category = dict(conn.execute(f"SELECT road_id, category FROM {SCHEMA}.road").fetchall())
        structures: dict[int, list] = defaultdict(list)
        for rid, f, t in conn.execute(f"""
                SELECT road_id, km_from, km_to FROM {SCHEMA}.attribute_event
                WHERE type IN ('bridge', 'tunnel') ORDER BY road_id, km_from"""):
            structures[rid].append((float(f), float(t)))

        # every sample of every road, then the DEM once per tile
        pieces = []
        for rid, road in roads.items():
            for km, lon, lat in road_samples(road.segs, to_lonlat):
                pieces.append((rid, km, lon, lat))
        print(f"gradient: {sum(len(p[1]) for p in pieces):,} samples on {len(roads):,} roads",
              flush=True)
        h_all = sample_dem(np.concatenate([p[2] for p in pieces]),
                           np.concatenate([p[3] for p in pieces]))

        events, profiles = [], defaultdict(lambda: {"pts": [], "up": 0.0, "down": 0.0})
        at = 0
        for rid, km, _, _ in pieces:
            h = h_all[at:at + len(km)]
            at += len(km)
            if np.isnan(h).all():
                continue
            hs = smooth(bridge_heights(km, h, structures.get(rid, [])),
                        SMOOTH_ENGINEERED_M if category.get(rid) in ENGINEERED else SMOOTH_M)
            for f, t, c, mean in stretches(km, gradient_pct(km, hs)):
                events.append((rid, round(f, 3), round(t, 3), f"{CLASSES[c][1]}:{mean:+.1f}"))
            p = profiles[rid]
            if p["pts"]:
                p["pts"].append(None)  # a gap between pieces
            road_km = float(km[-1] - km[0])
            p["pts"].extend(profile_points(km, hs, road_km))
            dh = np.diff(hs[::max(round(PROFILE_STEP_M / STEP_M), 1)])
            p["up"] += float(dh[dh > 0].sum())
            p["down"] -= float(dh[dh < 0].sum())

        conn.execute(f"DELETE FROM {SCHEMA}.attribute_event WHERE type = 'gradient'")
        licence = f"{manifest['licence']}; geometry ODbL-1.0"
        with conn.cursor().copy(
                f"COPY {SCHEMA}.attribute_event (road_id, km_from, km_to, type, value, source_id, "
                "source_date, licence) FROM STDIN") as copy:
            for rid, f, t, v in events:
                if t > f:
                    copy.write_row((rid, f, t, "gradient", v, "copdem",
                                    manifest["retrieved_at"][:10], licence))
        conn.execute(f"DELETE FROM {SCHEMA}.road_profile")
        with conn.cursor().copy(
                f"COPY {SCHEMA}.road_profile (road_id, km, h, up_m, down_m, source_id, "
                "source_date, licence) FROM STDIN") as copy:
            for rid, p in profiles.items():
                km_list = [None if q is None else q[0] for q in p["pts"]]
                h_list = [None if q is None else q[1] for q in p["pts"]]
                copy.write_row((rid, km_list, h_list, round(p["up"]), round(p["down"]), "copdem",
                                manifest["retrieved_at"][:10], licence))
        conn.commit()
        summary = conn.execute(f"""
            SELECT r.category, split_part(e.value, ':', 1), round(sum(e.km_to - e.km_from))
            FROM {SCHEMA}.attribute_event e JOIN {SCHEMA}.road r USING (road_id)
            WHERE e.type = 'gradient' GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    print(f"gradient: {len(events):,} stretches, {len(profiles):,} profiles")
    by_cat: dict[str, dict] = defaultdict(dict)
    for cat, c, km in summary:
        by_cat[cat][c] = float(km)
    for cat, d in by_cat.items():
        tot = sum(d.values()) or 1
        print(f"  {cat:<3}" + "  ".join(f"{c} {100 * d.get(c, 0) / tot:4.1f}%"
                                         for _, c in CLASSES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
