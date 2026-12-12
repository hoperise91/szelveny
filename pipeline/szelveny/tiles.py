"""Export the network for the static website (web/public/data/).

  szelveny.pmtiles        vector tiles: roads (by category, km quality) and attribute layers
                       (surface class, maxspeed, aadt, width in m, lanes) for the map
  roads/<key>.json     one file per road: official data, calibrated segments for the km lookup,
                       attributes along the km, counties passed through.
                       key: 'M1', '8', '4512' for national roads; settlement-name for local roads.
  index.json           every road, for search and county browsing:
                       [key, ref, county, category, route, bbox, status, counties passed through]
  sources.json         every source with licence, date and attribution
  downloads/           the QA tables

Run after `make lrs attributes qa`. The files are generated, not committed.
"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import psycopg

from szelveny.config import CRS_METRIC, DATA_OUT, PG_DSN, ROOT
from szelveny.hungary import CATEGORIES, county_code

WEB_DATA = ROOT / "web" / "public" / "data"
MIN_ZOOM = {"M": 5, "F": 5, "OK": 8, "BK": 10, "ramp": 11, "rest": 11, "cycle": 11, "local": 11}
OBJECT_MIN_ZOOM = {"border": 6, "ferry": 6, "junction": 8, "toll": 8, "rest_area": 9,
                   "level_crossing": 11, "bridge": 11, "km_post": 12}
# Attribute layers that only make sense closer in (keeps the PMTiles lean): gradient stretches
# are short and many.
LAYER_MIN_ZOOM = {"gradient": 8}
COORD_DECIMALS = 6          # ~0.1 m
SIMPLIFY_M = 2              # per-road JSON geometry, in EOV

# OSM surface tags and NAP's pavement types ('hengerelt aszfalt, aszfaltbeton (…)', 'makadám-,
# zúzottkő-, salak-kötőréteg (…)', 'földút') -> map classes.
SURFACE_CLASS_SQL = """
    CASE WHEN value ILIKE '%%aszfalt%%' OR value IN ('beton', 'kő, keramit') THEN 'paved'
         WHEN value ILIKE 'makadám-%%' THEN 'gravel'
         WHEN value ILIKE '%%földút' THEN 'earth'
         WHEN value IN ('asphalt', 'concrete', 'concrete:plates', 'concrete:lanes', 'paved',
                        'paving_stones', 'sett', 'cobblestone', 'unhewn_cobblestone', 'chipseal')
              THEN 'paved'
         WHEN value IN ('gravel', 'fine_gravel', 'compacted', 'pebblestone', 'rock') THEN 'gravel'
         WHEN value IN ('dirt', 'ground', 'earth', 'grass', 'mud', 'sand', 'soil') THEN 'earth'
         WHEN value = 'unpaved' THEN 'unpaved' ELSE 'other' END"""

# OSM width as tagged ('7', '7 m', '6,5') -> metres; implausible road widths dropped.
WIDTH_M_SQL = """
    CASE WHEN replace(substring(value from '^[0-9]+(?:[.,][0-9]+)?'), ',', '.')::numeric
              BETWEEN 2.5 AND 40
         THEN replace(substring(value from '^[0-9]+(?:[.,][0-9]+)?'), ',', '.')::numeric END"""

ROAD_KEY_SQL = "CASE WHEN r.settlement IS NULL THEN r.ref ELSE r.settlement || '-' || r.ref END"

# Where NAP has a value type on a road, NAP's events (and the general speed limits derived from
# NAP, 'kresz') are shown and OSM's of that type are not (all stay in the database, each with
# its source).
OFFICIAL = "('nap', 'kresz')"
PREFERRED_SQL = f"""(e.source_id IN {OFFICIAL} OR NOT EXISTS (
    SELECT 1 FROM szelveny.attribute_event n
    WHERE n.road_id = e.road_id AND n.type = e.type AND n.source_id IN {OFFICIAL}))"""

# Geometry of each attribute event: the part of each overlapping segment between its km, on the
# event's own carriageway (NAP pkod) when it has one.
EVENT_GEOM_SQL = """
    SELECT e.road_id, e.type, e.value, e.source_id, e.km_from, e.km_to, r.category,
           ST_LineSubstring(s.geom,
               ((greatest(e.km_from, s.km_from) - s.km_from) / (s.km_to - s.km_from))::float8,
               ((least(e.km_to, s.km_to) - s.km_from) / (s.km_to - s.km_from))::float8) AS geom
    FROM szelveny.attribute_event e
    JOIN szelveny.road r USING (road_id)
    JOIN szelveny.road_segment s ON s.road_id = e.road_id
         AND s.km_to > e.km_from AND s.km_from < e.km_to AND s.km_to > s.km_from
         AND s.carriageway = coalesce(e.carriageway, s.carriageway)
    WHERE e.type = %s AND """ + PREFERRED_SQL


# NAP's expressway class (autópálya or autóút) of each road segment, for the map's hover: the
# road_class event covering the segment where the road has several classes, else the road's.
EXPRESSWAY_CLASSES = ("autópálya", "autóút")
SEGMENT_EXPRESSWAY_SQL = f"""(SELECT c FROM (SELECT coalesce(
        (SELECT e.value FROM szelveny.attribute_event e
         WHERE e.road_id = s.road_id AND e.type = 'road_class'
           AND e.km_from <= s.km_from + 0.001 AND e.km_to >= s.km_to - 0.001
           AND coalesce(e.carriageway, s.carriageway) = s.carriageway
         ORDER BY e.km_to - e.km_from LIMIT 1),
        r.road_class) AS c) x
    WHERE c IN {EXPRESSWAY_CLASSES!r})"""


def class_mix(events: list) -> list:
    """[[km_from, km_to, class, source], …] -> [[class, km], …], longest first.

    Only for roads with more than one class (they alone have road_class events)."""
    km: dict[str, float] = {}
    for f, t, value, _src in events:
        km[value] = km.get(value, 0.0) + (t - f)
    return [[c, round(k, 1)] for c, k in sorted(km.items(), key=lambda kv: -kv[1])]


def expressway_heading(category: str, road_class: str | None, mix: list) -> str | None:
    """The M road's kind for headings: 'autópálya', 'autóút', or 'autóút / autópálya' (longest
    first) where the road has stretches of both. None for other roads."""
    if category != "M":
        return None
    kinds = [c for c, _ in mix if c in EXPRESSWAY_CLASSES] or (
        [road_class] if road_class in EXPRESSWAY_CLASSES else [])
    return " / ".join(kinds) or None


def _geojsonseq(conn, path: Path, sql: str, params=()) -> int:
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        for (feature,) in conn.execute(sql, params):
            f.write(json.dumps(feature, separators=(",", ":"), ensure_ascii=False) + "\n")
            n += 1
    return n


def export_tiles(conn, tmp: Path) -> None:
    minzoom = "CASE r.category " + " ".join(
        f"WHEN '{c}' THEN {z}" for c, z in MIN_ZOOM.items()) + " ELSE 10 END"
    layers = {}
    layers["roads"] = _geojsonseq(conn, tmp / "roads.geojsonl", f"""
        SELECT json_build_object(
            'type', 'Feature',
            'tippecanoe', json_build_object('minzoom', {minzoom}),
            'properties', json_strip_nulls(json_build_object(
                'k', {ROAD_KEY_SQL}, 'r', r.ref, 't', r.category,
                'q', s.km_quality, 'f', s.km_from, 'e', s.km_to, 'c', {SEGMENT_EXPRESSWAY_SQL})),
            'geometry', ST_AsGeoJSON(s.geom, {COORD_DECIMALS})::json)
        FROM szelveny.road_segment s JOIN szelveny.road r USING (road_id)""")
    for layer, typ, value in (("surface", "surface", SURFACE_CLASS_SQL),
                              ("maxspeed", "maxspeed", "value"),
                              ("aadt", "aadt", "value::int"),
                              ("width", "width", WIDTH_M_SQL),
                              ("lanes", "lanes", "nullif(substring(value from '^[0-9]+'), '')::int"),
                              ("gradient", "gradient",
                               ("array_position(ARRAY['0_3','3_5','5_7','7_10','10_'], "
                                "split_part(value, ':', 1)) - 1"))):
        layers[layer] = _geojsonseq(conn, tmp / f"{layer}.geojsonl", f"""
            SELECT json_build_object(
                'type', 'Feature',
                'tippecanoe', json_build_object('minzoom', greatest(
                    {minzoom.replace('r.category', 'x.category')}, {LAYER_MIN_ZOOM.get(layer, 0)})),
                'properties', json_build_object('v', {value}, 't', x.category, 's', x.source_id),
                'geometry', ST_AsGeoJSON(x.geom, {COORD_DECIMALS})::json)
            FROM ({EVENT_GEOM_SQL}) x
            WHERE NOT ST_IsEmpty(x.geom) AND {value} IS NOT NULL
              -- gradient: only from 3 percent; the map draws the rest of the road in the flat colour
              AND (x.type <> 'gradient' OR split_part(x.value, ':', 1) <> '0_3')""", (typ,))
    # Point objects (level crossings, interchanges, borders, tolls) with their road and km.
    layers["objects"] = _geojsonseq(conn, tmp / "objects.geojsonl", f"""
        SELECT json_build_object(
            'type', 'Feature',
            'tippecanoe', json_build_object('minzoom', CASE p.type {" ".join(
                f"WHEN '{k}' THEN {z}" for k, z in OBJECT_MIN_ZOOM.items())} ELSE 11 END),
            'properties', json_strip_nulls(json_build_object(
                'y', p.type, 'n', p.props->>'name', 'x', p.props->>'ref',
                'k', {ROAD_KEY_SQL}, 'r', r.ref, 'm', p.km)),
            'geometry', ST_AsGeoJSON(p.geom, {COORD_DECIMALS})::json)
        FROM szelveny.point_object p JOIN szelveny.road r USING (road_id)""")
    # Ferry crossings, drawn as dashed lines when ferries are ticked.
    if conn.execute("SELECT to_regclass('raw.osm_ferries') IS NOT NULL").fetchone()[0]:
        layers["ferries"] = _geojsonseq(conn, tmp / "ferries.geojsonl", f"""
            SELECT json_build_object(
                'type', 'Feature', 'tippecanoe', json_build_object('minzoom', 6),
                'properties', json_strip_nulls(json_build_object('n', f.name)),
                'geometry', ST_AsGeoJSON(f.geom, {COORD_DECIMALS})::json)
            FROM raw.osm_ferries f
            WHERE EXISTS (SELECT 1 FROM szelveny.point_object p
                          WHERE p.type = 'ferry' AND (p.props->>'osm_id')::bigint = f.osm_id)""")
    # Motorways, expressways and main roads under construction (not part of the network).
    layers["construction"] = _geojsonseq(conn, tmp / "construction.geojsonl", f"""
        SELECT json_build_object(
            'type', 'Feature',
            'tippecanoe', json_build_object('minzoom', {minzoom.replace('r.category', 'x.category')}),
            'properties', json_build_object('r', x.ref, 't', x.category,
                                            'o', w.tags->>'opening_date'),
            'geometry', ST_AsGeoJSON(w.geom, {COORD_DECIMALS})::json)
        FROM szelveny.osm_way_ref x JOIN raw.osm_roads w USING (osm_id)
        WHERE w.highway = 'construction' AND x.category IN ('M', 'F')
          AND coalesce(w.tags->>'construction', '') NOT IN ('service', 'track', 'path', 'footway')""")
    print("tiles: features " + ", ".join(f"{k} {v:,}" for k, v in layers.items()), flush=True)
    out = WEB_DATA / "szelveny.pmtiles"
    subprocess.run(
        ["tippecanoe", "-o", str(out), "--force", "-Z5", "-z13", "--quiet",
         "--drop-densest-as-needed", "--extend-zooms-if-still-dropping",
         "--attribution", "© OpenStreetMap contributors (ODbL) · Szelvény",
         *[a for k in layers for a in ("-L", f"{k}:{tmp / (k + '.geojsonl')}")]],
        check=True,
    )
    print(f"tiles: {out.name} {out.stat().st_size / 1e6:.1f} MB")


# Local roads (~100k streets, local.py) are on the map but get no road file or index row yet:
# a static file per street and a 100k-row search index need a Phase 4 decision.
FILE_CATEGORIES_SQL = "r.category <> 'local'"


def export_roads(conn) -> int:
    roads_dir = WEB_DATA / "roads"
    if roads_dir.exists():
        shutil.rmtree(roads_dir)
    roads_dir.mkdir(parents=True)

    segments: dict[int, list] = {}
    for road_id, f, t, q, coords in conn.execute(f"""
            SELECT s.road_id, s.km_from, s.km_to, s.km_quality,
                   ST_AsGeoJSON(ST_Transform(ST_SimplifyPreserveTopology(
                       ST_Transform(s.geom, {CRS_METRIC}), {SIMPLIFY_M}), 4326), {COORD_DECIMALS})::json
                       -> 'coordinates'
            FROM szelveny.road_segment s JOIN szelveny.road r USING (road_id)
            WHERE {FILE_CATEGORIES_SQL} ORDER BY road_id, sequence"""):
        segments.setdefault(road_id, []).append([float(f), float(t), q, coords])

    attrs: dict[int, dict] = {}
    # The road page's strip shows one value per km: undivided and right-carriageway values.
    for road_id, typ, f, t, value, source in conn.execute(f"""
            SELECT e.road_id, e.type, e.km_from, e.km_to, e.value, e.source_id
            FROM szelveny.attribute_event e
            WHERE coalesce(e.carriageway, 0) IN (0, 1) AND {PREFERRED_SQL}
            ORDER BY e.road_id, e.type, e.km_from"""):
        attrs.setdefault(road_id, {}).setdefault(typ, []).append(
            [float(f), float(t), value, source])

    # [km, type, name, ref, details]: details are the object's other properties (bridge load
    # limits, rest-area places); km posts carry none and only the right carriageway's.
    objects: dict[int, list] = {}
    for road_id, km, typ, name, ref, extra in conn.execute("""
            SELECT road_id, km, type, props->>'name', props->>'ref',
                   CASE WHEN type <> 'km_post' THEN nullif(props - 'name' - 'ref' - 'osm_id', '{}'::jsonb) END
            FROM szelveny.point_object
            WHERE NOT (type = 'km_post' AND props->>'carriageway' = '2')
            ORDER BY road_id, km"""):
        objects.setdefault(road_id, []).append([float(km), typ, name, ref, extra])

    sister: dict[int, list] = {}
    for road_id, km, site, key, ref, category in conn.execute("""
            SELECT road_id, km, sister, key, ref, category FROM szelveny.sister_link
            ORDER BY road_id, km"""):
        sister.setdefault(road_id, []).append([float(km), site, key, ref, category])

    profiles: dict[int, dict] = {}
    for road_id, km, h, up, down in conn.execute(
            "SELECT road_id, km, h, up_m, down_m FROM szelveny.road_profile"):
        profiles[road_id] = {"km": [None if v is None else round(v, 3) for v in km],
                             "h": [None if v is None else round(v) for v in h],
                             "up": up, "down": down}

    geo_counties: dict[int, list[str]] = {}
    for road_id, names in conn.execute("""
            SELECT s.road_id, array_agg(DISTINCT c.name)
            FROM szelveny.road_segment s JOIN szelveny.road r USING (road_id)
            JOIN raw.osm_counties c ON ST_Intersects(s.geom, c.geom)
            GROUP BY 1"""):
        geo_counties[road_id] = sorted(county_code(n) for n in names)

    index = []
    for (road_id, key, ref, county, category, road_class, administrator, route, km_from, km_to, length,
         status, path_km, orientation, n_ctrl, n_ms, controls_km, bbox) in conn.execute(f"""
            SELECT r.road_id, {ROAD_KEY_SQL}, r.ref, r.county, r.category, r.road_class,
                   r.administrator, r.route_desc,
                   r.km_from_official, r.km_to_official, r.length_official,
                   l.status, l.path_km, l.orientation, l.n_junction, l.n_milestone, l.controls_km,
                   (SELECT ARRAY[round(ST_XMin(b)::numeric, 4), round(ST_YMin(b)::numeric, 4),
                                 round(ST_XMax(b)::numeric, 4), round(ST_YMax(b)::numeric, 4)]
                    FROM (SELECT ST_Extent(geom)::geometry AS b FROM szelveny.road_segment s
                          WHERE s.road_id = r.road_id) e WHERE b IS NOT NULL)
            FROM szelveny.road r LEFT JOIN szelveny.lrs_road l USING (road_id)
            WHERE {FILE_CATEGORIES_SQL}"""):
        num = (lambda v: None if v is None else float(v))
        doc = {
            "key": key, "ref": ref, "county": county, "category": category, "route": route,
            "road_class": road_class, "administrator": administrator,
            "km_from": num(km_from), "km_to": num(km_to), "length_official": num(length),
            "lrs": {"status": status, "path_km": num(path_km), "orientation": orientation,
                    "control_points": (n_ctrl or 0) + (n_ms or 0),
                    "controls": [float(k) for k in controls_km or []]},
            "bbox": [float(v) for v in bbox] if bbox else None,
            "segments": segments.get(road_id, []),
            "attributes": attrs.get(road_id, {}),
            "objects": objects.get(road_id, []),  # [km, type, name, ref, details]
        }
        if road_id in sister:
            doc["sister"] = sister[road_id]  # [km, site, key, ref, category]: continues abroad
        if road_id in profiles:
            doc["profile"] = profiles[road_id]  # km, h (m, None between pieces), up/down (m)
        mix = class_mix(doc["attributes"].get("road_class", []))
        if len(mix) > 1:
            doc["road_classes"] = mix  # [[class, km], …], longest first
        heading = expressway_heading(category, road_class, mix)
        if heading:
            doc["expressway"] = heading
        short = route.split(" | ")[0] if route else ""
        through = geo_counties.get(road_id, []) if county is None else []
        if through:
            doc["through"] = through
        row = [key, ref, county, category, short[:140], doc["bbox"], status or "no_geometry", through]
        if heading:
            row.append(heading)  # M roads: 'autópálya', 'autóút' or 'autóút / autópálya'
        index.append(row)
        (roads_dir / f"{key}.json").write_text(
            json.dumps(doc, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")

    index.sort(key=lambda r: (CATEGORIES.index(r[3]) if r[3] in CATEGORIES else 9,
                              r[2] or "", len(r[1]), r[1]))
    (WEB_DATA / "index.json").write_text(
        json.dumps(index, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    return len(index)


def export_sources(conn) -> None:
    rows = conn.execute("""SELECT source_id, name, url, licence, attribution, retrieved_at, notes
                           FROM szelveny.source ORDER BY source_id""").fetchall()
    doc = [{"id": r[0], "name": r[1], "url": r[2], "licence": r[3], "attribution": r[4],
            "retrieved": r[5].date().isoformat(), "version": (r[6] or "").removeprefix("version ")}
           for r in rows]
    (WEB_DATA / "sources.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False),
                                           encoding="utf-8")


def export_downloads() -> None:
    dl = WEB_DATA / "downloads"
    dl.mkdir(parents=True, exist_ok=True)
    holdout = DATA_OUT / "lrs" / "holdout.json"
    if holdout.exists():
        shutil.copy(holdout, WEB_DATA / "accuracy.json")
    for src, name in ((DATA_OUT / "qa" / "attribute_coverage.csv", "qa_attribute_coverage.csv"),
                      (DATA_OUT / "qa" / "gaps.csv", "qa_gaps.csv"),
                      (DATA_OUT / "qa" / "osm_refs_not_in_network.csv",
                       "qa_osm_refs_not_in_network.csv")):
        if src.exists():
            shutil.copy(src, dl / name)


def main() -> int:
    WEB_DATA.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(PG_DSN) as conn, tempfile.TemporaryDirectory() as tmp:
        print("tiles: exporting road files…", flush=True)
        n = export_roads(conn)
        print(f"tiles: {n:,} road files + index.json")
        export_sources(conn)
        export_downloads()
        export_tiles(conn, Path(tmp))
    size = sum(p.stat().st_size for p in WEB_DATA.rglob("*") if p.is_file())
    print(f"tiles: web/public/data is {size / 1e6:.0f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
