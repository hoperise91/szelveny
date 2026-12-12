"""Roadmap step 10: links to the sister site across the border (Szelvény ↔ Bornă).

A road that ends at the national border (a piece end within BORDER_M of it) and a road of the
sister site that ends within LINK_M of that point continue each other: "continues as DN1 in
Bornă →". The sister's roads come from its own public files (index.json, then the road files
of the candidates near each border end: a few dozen requests a week). Only the sister's road key,
number and category are kept (szelveny.sister_link); nothing of its data is republished.
Shared with Bornă: keep the two copies alike (SCHEMA, SISTER, the own boundary).

Run after `make lrs`. Without the network, or if the sister's files don't answer, the links are
left as they were and the step says so: it never fails the build.
"""

import math
import sys

import psycopg
import requests

from szelveny.config import CRS_METRIC, PG_DSN

SCHEMA = "szelveny"
SISTER = {"id": "borna", "name": "Bornă", "data": "https://data.bornakm.ro",
          "site": "https://bornakm.ro"}
# own national boundary: the union of the county polygons
BOUNDARY_SQL = "SELECT ST_Boundary(ST_Union(geom)) FROM raw.osm_counties"
# road categories never linked (no km, or not a through road)
EXCLUDE = ('local', 'cycle', 'rest', 'ramp')
BORDER_M = 400     # a road end this close to the border is a border end
LINK_M = 500       # a sister road end this close to it continues the road
NEAR_DEG = 0.03    # bbox prefilter on the sister index (~2-3 km)


def _dist_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Distance in metres between two lon/lat points (equirectangular: fine at a few km)."""
    lat = math.radians((a[1] + b[1]) / 2)
    return math.hypot((a[0] - b[0]) * math.cos(lat), a[1] - b[1]) * 111_320


def border_ends(conn) -> list[tuple]:
    """(road_id, km, lon, lat) of every road piece end near the national border."""
    conn.execute(f"""
        CREATE TEMP TABLE border_line AS
        SELECT ST_Subdivide(ST_Transform(b, {CRS_METRIC}), 64) AS g FROM ({BOUNDARY_SQL}) x(b)""")
    conn.execute("CREATE INDEX ON border_line USING gist (g)")
    rows = conn.execute(f"""
        WITH seg AS (
            SELECT s.* FROM {SCHEMA}.road_segment s JOIN {SCHEMA}.road r USING (road_id)
            WHERE r.category <> ALL(%s)
        ), ends AS (
            SELECT road_id, km_from AS km, ST_StartPoint(geom) AS p FROM seg
            UNION ALL
            SELECT road_id, km_to, ST_EndPoint(geom) FROM seg
        )
        SELECT DISTINCT ON (e.road_id, round(e.km, 1)) e.road_id, e.km, ST_X(e.p), ST_Y(e.p)
        FROM ends e
        WHERE EXISTS (SELECT 1 FROM border_line b
                      WHERE ST_DWithin(b.g, ST_Transform(e.p, {CRS_METRIC}), {BORDER_M}))
        ORDER BY e.road_id, round(e.km, 1), e.km""", (list(EXCLUDE),)).fetchall()
    conn.execute("DROP TABLE border_line")
    return rows


def sister_ends(road: dict) -> list[tuple[float, float]]:
    out = []
    for seg in road.get("segments", []):
        coords = seg[3]
        if coords:
            out += [tuple(coords[0]), tuple(coords[-1])]
    return out


def find_links(ends: list[tuple], index: list, fetch) -> list[tuple]:
    """(road_id, km, sister key, ref, category, distance m) for every border end with a match.
    `fetch(key)` returns the sister's road file (dict) or None."""
    cache: dict[str, dict | None] = {}
    links = []
    for road_id, km, lon, lat in ends:
        best = None
        for row in index:
            key, ref, _, category, *_ = row
            bbox = row[5]
            if not bbox or not (bbox[0] - NEAR_DEG <= lon <= bbox[2] + NEAR_DEG
                                and bbox[1] - NEAR_DEG <= lat <= bbox[3] + NEAR_DEG):
                continue
            if key not in cache:
                cache[key] = fetch(key)
            road = cache[key]
            if not road:
                continue
            d = min((_dist_m((lon, lat), p) for p in sister_ends(road)), default=math.inf)
            if d <= LINK_M and (best is None or d < best[5]):
                best = (road_id, float(km), key, ref, category, round(d))
        if best:
            links.append(best)
    # one link per road and sister road: the closest (both ends of a short road can be near)
    closest: dict[tuple, tuple] = {}
    for link in links:
        k = (link[0], link[2])
        if k not in closest or link[5] < closest[k][5]:
            closest[k] = link
    return sorted(closest.values(), key=lambda x: (x[0], x[1]))


def main() -> int:
    http = requests.Session()

    def fetch(key: str):
        r = http.get(f"{SISTER['data']}/roads/{requests.utils.quote(key)}.json", timeout=30)
        return r.json() if r.ok else None

    try:
        index = http.get(f"{SISTER['data']}/index.json", timeout=60).json()
    except (requests.RequestException, ValueError) as e:
        print(f"sister: {SISTER['name']} index not available ({e}); links left as they were",
              file=sys.stderr)
        return 0
    with psycopg.connect(PG_DSN) as conn:
        ends = border_ends(conn)
        try:
            links = find_links(ends, index, fetch)
        except (requests.RequestException, ValueError) as e:
            print(f"sister: {SISTER['name']} road files not available ({e}); links left as they were",
                  file=sys.stderr)
            return 0
        conn.execute(f"DELETE FROM {SCHEMA}.sister_link WHERE sister = %s", (SISTER["id"],))
        with conn.cursor() as cur:
            cur.executemany(f"""
                INSERT INTO {SCHEMA}.sister_link (road_id, km, sister, key, ref, category, distance_m)
                VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                [(rid, km, SISTER["id"], key, ref, cat, d) for rid, km, key, ref, cat, d in links])
        conn.commit()
        names = dict(conn.execute(f"SELECT road_id, ref FROM {SCHEMA}.road").fetchall())
    print(f"sister: {len(ends)} road ends at the border, {len(links)} continue in {SISTER['name']}")
    for rid, km, key, ref, _, d in sorted(links, key=lambda x: names.get(x[0], "")):
        print(f"  {names.get(rid)} km {km:.3f} → {ref} ({d} m)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
