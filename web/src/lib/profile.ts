// Height profile on the road page: height (m) against km, from the DEM samples in the road file.
import type { Strings } from "./i18n";
import { type Road, formatKm } from "./roads";

const esc = (x: string) => x.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);

export function renderProfile(el: HTMLElement, road: Road, s: Strings, lang: string) {
  const p = road.profile;
  if (!p) return;
  const pts = p.km.map((k, i) => [k, p.h[i]] as const);
  const valid = pts.filter((q): q is readonly [number, number] => q[0] != null && q[1] != null);
  if (valid.length < 2) return;
  const kmMin = Math.min(...valid.map((q) => q[0])), kmMax = Math.max(...valid.map((q) => q[0]));
  const hMin = Math.min(...valid.map((q) => q[1])), hMax = Math.max(...valid.map((q) => q[1]));
  const pad = Math.max((hMax - hMin) * 0.08, 5);
  const lo = Math.floor((hMin - pad) / 10) * 10, hi = Math.ceil((hMax + pad) / 10) * 10;

  const width = Math.max(el.clientWidth || 600, 280), height = 170;
  const left = 44, right = 8, top = 10, bottom = 22;
  const x = (k: number) => left + ((k - kmMin) / Math.max(kmMax - kmMin, 0.001)) * (width - left - right);
  const y = (h: number) => top + (1 - (h - lo) / Math.max(hi - lo, 1)) * (height - top - bottom);

  // one path per continuous piece (null marks a gap between pieces)
  const pieces: (readonly [number, number])[][] = [[]];
  for (const q of pts) {
    if (q[0] == null || q[1] == null) { pieces.push([]); continue; }
    pieces.at(-1)!.push(q as readonly [number, number]);
  }
  const base = y(lo);
  let paths = "";
  for (const pc of pieces.filter((pc) => pc.length > 1)) {
    const line = pc.map(([k, h], i) => `${i ? "L" : "M"}${x(k).toFixed(1)},${y(h).toFixed(1)}`).join("");
    paths += `<path d="${line}L${x(pc.at(-1)![0]).toFixed(1)},${base}L${x(pc[0][0]).toFixed(1)},${base}Z" class="pf-area"/>`
      + `<path d="${line}" class="pf-line"/>`;
  }
  const locale = ({ ro: "ro-RO", hu: "hu-HU" } as Record<string, string>)[lang] ?? "en-GB";
  const n = (v: number) => Math.round(v).toLocaleString(locale);
  let grid = "";
  const hStep = [10, 20, 50, 100, 200, 250, 500].find((st) => (hi - lo) / st <= 5) ?? 1000;
  for (let h = Math.ceil(lo / hStep) * hStep; h <= hi; h += hStep) {
    grid += `<line x1="${left}" x2="${width - right}" y1="${y(h)}" y2="${y(h)}" class="grid"/>`
      + `<text x="${left - 4}" y="${y(h) + 3}" class="tick" text-anchor="end">${n(h)}</text>`;
  }
  const span = kmMax - kmMin;
  const kStep = [1, 2, 5, 10, 20, 25, 50, 100].find((st) => span / st <= 8) ?? 200;
  for (let k = Math.ceil(kmMin / kStep) * kStep; k <= kmMax + 1e-9; k += kStep) {
    grid += `<text x="${x(k)}" y="${height - 6}" class="tick" text-anchor="middle">${span < 5 ? formatKm(k) : Math.round(k)}</text>`;
  }
  el.innerHTML = `<svg class="profile" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img"
      aria-label="${esc(s.profile_title)}">${grid}${paths}</svg>
    <p class="rp-note">${esc(s.profile_minmax.replace("{min}", n(hMin)).replace("{max}", n(hMax)))} ·
      ${esc(s.profile_climb.replace("{up}", n(p.up)).replace("{down}", n(p.down)))}.</p>
    <p class="rp-note">${esc(s.gradient_note)} Produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved.</p>`;
}

export function liveProfile(el: HTMLElement, road: Road, s: Strings, lang: string) {
  renderProfile(el, road, s, lang);
  new ResizeObserver(() => renderProfile(el, road, s, lang)).observe(el);
}
