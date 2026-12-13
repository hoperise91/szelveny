// The road page: official data, the strip diagram, a small map, and every value with its source.
import * as maplibregl from "maplibre-gl";
import type { LngLatLike } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";
import { countyName } from "../lib/counties";
import { MAPLIBRE_HU, type Strings } from "../lib/i18n";
import {
  CATEGORY_COLOR, type Quality, type Road, type Source, fetchRoad, fetchSources,
  formatKm, formatLength, hasStaticPage, parseQuery, qualityShares, classLabel, classSummary, roadHeading,
  sisterHref, SISTER_SITES, locate, measure,
} from "../lib/roads";
import { liveStrip } from "../lib/strip";
import { liveProfile } from "../lib/profile";

const BASEMAP = "https://tiles.openfreemap.org/styles/positron";
const esc = (v: unknown) => String(v ?? "").replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
const ATTR_ORDER = ["surface", "width", "lanes", "maxspeed", "aadt", "built_up", "oneway", "truck_restriction",
  "bridge", "tunnel", "road_class", "administrator", "eroad"];
// Objects along the road, in this order; km posts are only counted.
const OBJECT_ORDER = ["junction", "rest_area", "bridge", "level_crossing", "border", "toll", "ferry"];

export async function initRoadPage(root: HTMLElement) {
  // Precision details are for the maintainer only (?detalii=1 on the map turns them on).
  const details = (() => { try { return localStorage.getItem("szelveny.details") === "1"; } catch { return false; } })();
  const s: Strings = JSON.parse(root.dataset.strings!);
  const lang = root.dataset.lang!;
  const mapUrl = root.dataset.mapUrl!;
  const S = s as Record<string, string>;
  const roadUrl = root.dataset.roadUrl!;
  const prerendered = !!root.dataset.key; // /ut/KEY/: the basics are already in the HTML
  const key = root.dataset.key || new URLSearchParams(location.search).get("r");
  // Client links (/ut/?r=KEY) move to the road's own page, which search engines index.
  const staticUrl = (k: string) => `${roadUrl}${encodeURIComponent(k)}/`;
  if (!prerendered && key && lang === "hu") { location.replace(staticUrl(key)); return; }

  let road: Road;
  let sources: Source[] = [];
  try {
    if (!key) throw new Error("no road");
    [road, sources] = await Promise.all([fetchRoad(key), fetchSources().catch(() => [])]);
  } catch {
    if (prerendered) { document.getElementById("road-loading")?.remove(); return; }
    root.innerHTML = `<p class="msg">${esc(s.road_not_found)}</p><p><a href="${mapUrl}">← ${esc(s.nav_map)}</a></p>`;
    return;
  }
  if (!prerendered && hasStaticPage(lang, road.category)) { location.replace(staticUrl(road.key)); return; }
  const src = new Map(sources.map((x) => [x.id, x]));
  if (!prerendered) document.title = `${road.ref}${road.county ? ` (${countyName(road.county)})` : ""} · Szelvény`;

  const onMap = road.segments.length > 0;
  const shares = qualityShares(road);
  const statusText = S[`status_${road.lrs.status ?? "no_geometry"}`] ?? "";

  root.innerHTML = `
    <p class="small"><a href="${mapUrl}?r=${encodeURIComponent(road.key)}">← ${esc(s.open_on_map)}</a></p>
    <div class="rp-head">
      <span class="shield lg" data-cat="${esc(road.category)}">${esc(road.ref)}</span>
      <div><h1><span class="visually-hidden">${esc(road.ref)} · </span>${esc(roadHeading(road.category, road.expressway, lang, S))}</h1>
        <div class="muted">${esc(road.county ? countyName(road.county) : s.national_road)}</div></div>
    </div>
    <p class="rp-route">${esc(road.route ?? "")}</p>
    ${road.lrs.status === "osm_only" ? `<p class="rp-note" style="margin:-12px 0 18px">${esc(s.osm_only_note)}</p>` : ""}

    <div class="rp-grid">
      <div class="rp-plan">
        <div class="rp-map" id="rp-map">${onMap ? "" : `<p class="msg" style="padding:16px">${esc(s.not_on_map)}</p>`}</div>
        ${onMap && road.profile ? `<div class="card rp-profile"><h2 class="rp-profile-h">${esc(s.profile_title)}</h2>
          <div id="rp-profile"></div></div>` : ""}
      </div>
      <div class="card">
        <dl class="rp-facts">
          <dt>${esc(s.official_length)}</dt><dd>${formatLength(road.length_official, lang)}</dd>
          <dt>${esc(s.official_km)}</dt><dd class="mono">${formatKm(road.km_from)} – ${formatKm(road.km_to)}</dd>
          ${details ? `<dt>${esc(s.on_map)}</dt><dd>${onMap ? `${formatLength(road.lrs.path_km, lang)}<br><span class="small muted">${esc(statusText)}</span>` : esc(s.not_on_map)}</dd>` : ""}
          ${onMap && details ? `<dt>${esc(s.km_quality)}</dt><dd>${(["official", "calibrated", "interpolated", "estimated"] as Quality[])
            .filter((q) => shares[q] > 0.005)
            .map((q) => `<span class="q" data-q="${q}">${Math.round(shares[q] * 100)}% ${esc(S[`q_${q}`])}</span>`).join("<br>")}</dd>` : ""}
          ${road.road_class ? `<dt>${esc(s.road_class)}</dt><dd>${esc(classSummary(road, lang))}</dd>` : ""}
          ${road.administrator ? `<dt>${esc(s.administrator)}</dt><dd>${esc(road.administrator)}</dd>` : ""}
          ${(road.sister ?? []).map(([k, site, key, ref, c]) => { const href = sisterHref(site, key, c, lang);
            return href ? `<dt>${esc(s.continues_abroad)}</dt><dd><a href="${esc(href)}" rel="noopener">${esc(
              s.continues_as.replace("{ref}", ref).replace("{site}", SISTER_SITES[site].name))} →</a><br><span class="mono small muted">km ${formatKm(k)}</span></dd>` : ""; }).join("")}
          ${road.through?.length ? `<dt>${esc(s.through)}</dt><dd>${road.through.map((c) => esc(countyName(c))).join(", ")}</dd>` : ""}
        </dl>
        ${onMap ? `<form class="rp-goto" id="rp-goto"><input inputmode="decimal" aria-label="${esc(s.go_to_km)}"
          placeholder="${esc(s.go_to_km)}, ${formatKm(((road.km_from ?? 0) + (road.km_to ?? 0)) / 2)}"/>
          <button class="btn primary">${esc(s.go)}</button></form>` : ""}
      </div>
    </div>

    ${onMap ? `<h2>${esc(s.strip_title)}</h2>
      <div class="card rp-strip"><div id="rp-strip"></div></div>
      <p class="rp-note">${esc(s.strip_note)}</p>` : ""}

    ${objectsSection(road, s)}

    ${Object.keys(road.attributes).length ? `<h2>${esc(s.details_all)}</h2>
      ${ATTR_ORDER.filter((t) => road.attributes[t]?.length).map((t) => {
        const ev = road.attributes[t];
        return `<details class="attr"><summary>${esc(S[t] ?? t)} <span class="n">${ev.length}</span></summary>
          <div class="table-wrap"><table><thead><tr><th class="num">${esc(s.km_from)}</th><th class="num">${esc(s.km_to)}</th>
            <th>${esc(s.value)}</th><th>${esc(s.source)}</th><th>${esc(s.date)}</th><th>${esc(s.licence)}</th></tr></thead><tbody>
          ${ev.map(([f, to, v, sid]) => {
            const so = src.get(sid);
            return `<tr><td class="num">${formatKm(f)}</td><td class="num">${formatKm(to)}</td><td>${esc(t === "road_class" ? classLabel(v, lang) : v)}</td>
              <td>${esc(so?.name ?? sid)}</td><td class="mono small">${esc(so?.version ?? "")}</td><td class="small">${esc(so?.licence ?? "")}</td></tr>`;
          }).join("")}</tbody></table></div></details>`;
      }).join("")}` : ""}
  `;

  if (!onMap) return;
  liveStrip(root.querySelector<HTMLElement>("#rp-strip")!, road, s, { hide: details ? [] : ["quality"] });
  root.querySelector("#rp-goto")!.addEventListener("submit", (e) => {
    e.preventDefault();
    const v = (e.currentTarget as HTMLFormElement).querySelector("input")!.value;
    const p = parseQuery(`${road.ref} ${v}`);
    if (p.km != null) location.href = `${mapUrl}?r=${encodeURIComponent(road.key)}&km=${p.km}`;
  });

  // The profile first: it works even where the map can't start (no WebGL).
  let showOnMap: (km: number | null) => void = () => {};
  const profileEl = root.querySelector<HTMLElement>("#rp-profile");
  const profile = profileEl ? liveProfile(profileEl, road, s, lang, (km) => showOnMap(km)) : null;

  maplibregl.setWorkerUrl(workerUrl);
  const map = new maplibregl.Map({
    locale: lang === "hu" ? MAPLIBRE_HU : undefined,
    container: root.querySelector<HTMLElement>("#rp-map")!,
    style: BASEMAP,
    bounds: road.bbox ? [[road.bbox[0], road.bbox[1]], [road.bbox[2], road.bbox[3]]] : undefined,
    fitBoundsOptions: { padding: 30 },
    attributionControl: { compact: true, customAttribution: "© OpenStreetMap contributors (ODbL) · Szelvény" },
    cooperativeGestures: true,
  });
  map.addControl(new maplibregl.NavigationControl({ visualizePitch: false }), "top-right");

  // Map and longitudinal profile follow each other: the mouse on one shows the same km on the other.
  const cursor = new maplibregl.Marker({ element: Object.assign(document.createElement("div"), { className: "km-cursor" }) });
  showOnMap = (km) => {
    const at = km == null ? null : locate(road, km);
    if (at) cursor.setLngLat(at.point as LngLatLike).addTo(map); else cursor.remove();
  };
  map.on("mousemove", (e) => {
    const m = measure(road, [e.lngLat.lng, e.lngLat.lat]);
    const near = m && Math.hypot(...(() => { const q = map.project(m.point as LngLatLike); return [q.x - e.point.x, q.y - e.point.y]; })()) <= 20;
    if (m && near) { cursor.setLngLat(m.point as LngLatLike).addTo(map); profile?.setCursor(m.km); }
    else { cursor.remove(); profile?.setCursor(null); }
  });
  map.getCanvasContainer().addEventListener("mouseleave", () => { cursor.remove(); profile?.setCursor(null); });
  map.on("load", () => {
    map.addSource("road", {
      type: "geojson",
      data: {
        type: "FeatureCollection",
        features: road.segments.map(([f, t, q, coords]) => ({
          type: "Feature", properties: { q, f, t }, geometry: { type: "LineString", coordinates: coords },
        })),
      },
    });
    const before = map.getStyle().layers.find((l) => l.type === "symbol")?.id;
    map.addLayer({ id: "road-halo", type: "line", source: "road", layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": "#ffcf33", "line-width": 11, "line-opacity": 0.85 } }, before);
    map.addLayer({ id: "road-line", type: "line", source: "road", layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": CATEGORY_COLOR[road.category] ?? "#7c7c7c", "line-width": 4 } }, before);
    const ends = road.segments.length
      ? [road.segments[0][3][0], road.segments[road.segments.length - 1][3].at(-1)!] : [];
    ends.forEach((p, i) => {
      const el = Object.assign(document.createElement("div"), { className: "km-end" });
      el.textContent = `km ${formatKm(i === 0 ? road.segments[0][0] : road.segments[road.segments.length - 1][1])}`;
      new maplibregl.Marker({ element: el, anchor: "bottom" }).setLngLat(p as LngLatLike).addTo(map);
    });
  });
}


/** One table per object type along the road (km, name, details), nearest km first. */
function objectsSection(road: Road, s: Strings): string {
  const S = s as Record<string, string>;
  const objs = road.objects ?? [];
  const posts = objs.filter((o) => o[1] === "km_post").length;
  const detail = (type: string, d: Record<string, unknown> | null): string => {
    if (!d) return "";
    if (type === "bridge") {
      const limits = (d.limits as string[] | undefined) ?? [];
      return [d.kind, d.capacity ? `${s.capacity}: ${d.capacity}` : "", ...limits].filter(Boolean).join(" · ");
    }
    if (type === "rest_area") {
      const places = [["car", s.places_car], ["truck", s.places_truck], ["bus", s.places_bus]]
        .filter(([k]) => d[k] != null).map(([k, l]) => `${d[k]} ${l}`);
      return [d.side, places.length ? `${s.places}: ${places.join(", ")}` : ""].filter(Boolean).join(" · ");
    }
    return [d.operator, d.barrier].filter(Boolean).join(" · ");
  };
  const tables = OBJECT_ORDER.map((type) => {
    const rows = objs.filter((o) => o[1] === type);
    if (!rows.length) return "";
    return `<details class="attr"><summary>${esc(S[`obj_${type}`] ?? type)} <span class="n">${rows.length}</span></summary>
      <div class="table-wrap"><table><thead><tr><th class="num">${esc(s.km_short)}</th><th>${esc(s.name)}</th>
        <th>${esc(s.details)}</th></tr></thead><tbody>
      ${rows.map(([km, t, name, ref, d]) => `<tr><td class="num">${formatKm(km)}</td>
        <td>${esc([ref && t === "junction" ? ref : "", name].filter(Boolean).join(" ") || "—")}</td>
        <td class="small">${esc(detail(t, d))}</td></tr>`).join("")}
      </tbody></table></div></details>`;
  }).join("");
  if (!tables && !posts) return "";
  return `<h2>${esc(s.along_road)}</h2>
    ${posts ? `<p class="rp-note" style="margin:0 0 8px">${esc(s.km_posts_count.replace("{n}", posts.toLocaleString()))}</p>` : ""}
    ${tables}`;
}
