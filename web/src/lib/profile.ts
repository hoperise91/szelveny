// Longitudinal profile on the road page: height (m) against km, from the DEM samples in the road
// file. It shows a cursor (km, height) and reports the km under the mouse, so the road map next to
// it can follow, and the map can move the cursor here in turn.
import type { Strings } from "./i18n";
import { type Road, formatKm } from "./roads";

const esc = (x: string) => x.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);

type Pt = readonly [number, number];

export interface Profile {
  /** Show the cursor at a km (null hides it). */
  setCursor(km: number | null): void;
}

/** Continuous pieces of the profile (null marks a gap between pieces of the road). */
function pieces(road: Road): Pt[][] {
  const p = road.profile!;
  const out: Pt[][] = [[]];
  p.km.forEach((k, i) => {
    const h = p.h[i];
    if (k == null || h == null) { if (out.at(-1)!.length) out.push([]); return; }
    out.at(-1)!.push([k, h]);
  });
  return out.filter((pc) => pc.length > 1);
}

/** Height at a km (linear between samples), or null off the profile. */
function heightAt(ps: Pt[][], km: number): number | null {
  for (const pc of ps) {
    const lo = Math.min(pc[0][0], pc.at(-1)![0]), hi = Math.max(pc[0][0], pc.at(-1)![0]);
    if (km < lo || km > hi) continue;
    for (let i = 1; i < pc.length; i++) {
      const [k0, h0] = pc[i - 1], [k1, h1] = pc[i];
      if ((km - k0) * (km - k1) <= 0) return k1 === k0 ? h0 : h0 + ((km - k0) / (k1 - k0)) * (h1 - h0);
    }
  }
  return null;
}

export function liveProfile(el: HTMLElement, road: Road, s: Strings, lang: string,
                            onHover?: (km: number | null) => void): Profile | null {
  if (!road.profile) return null;
  const ps = pieces(road);
  const all = ps.flat();
  if (all.length < 2) return null;
  const kmMin = Math.min(...all.map((q) => q[0])), kmMax = Math.max(...all.map((q) => q[0]));
  const hMin = Math.min(...all.map((q) => q[1])), hMax = Math.max(...all.map((q) => q[1]));
  const pad = Math.max((hMax - hMin) * 0.08, 5);
  const lo = Math.floor((hMin - pad) / 10) * 10, hi = Math.ceil((hMax + pad) / 10) * 10;
  const locale = ({ ro: "ro-RO", hu: "hu-HU" } as Record<string, string>)[lang] ?? "en-GB";
  const n = (v: number) => Math.round(v).toLocaleString(locale);
  const height = 170, left = 44, right = 8, top = 10, bottom = 22;
  let width = 0;
  let cursorKm: number | null = null;
  const x = (k: number) => left + ((k - kmMin) / Math.max(kmMax - kmMin, 0.001)) * (width - left - right);
  const y = (h: number) => top + (1 - (h - lo) / Math.max(hi - lo, 1)) * (height - top - bottom);
  const kmAtX = (px: number) => kmMin + ((px - left) / Math.max(width - left - right, 1)) * (kmMax - kmMin);

  function render() {
    width = Math.max(el.clientWidth || 600, 280);
    const base = y(lo);
    let paths = "";
    for (const pc of ps) {
      const line = pc.map(([k, h], i) => `${i ? "L" : "M"}${x(k).toFixed(1)},${y(h).toFixed(1)}`).join("");
      paths += `<path d="${line}L${x(pc.at(-1)![0]).toFixed(1)},${base}L${x(pc[0][0]).toFixed(1)},${base}Z" class="pf-area"/>`
        + `<path d="${line}" class="pf-line"/>`;
    }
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
    const p = road.profile!;
    el.innerHTML = `<svg class="profile" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img"
        aria-label="${esc(s.profile_title)}">${grid}${paths}
        <g class="pf-cursor" visibility="hidden"><line y1="${top}" y2="${base}"/><circle r="4"/>
          <text class="pf-label" y="${top + 10}"></text></g>
        <rect class="pf-hit" x="${left}" y="0" width="${Math.max(width - left - right, 0)}" height="${height}"/></svg>
      <p class="rp-note">${esc(s.profile_minmax.replace("{min}", n(hMin)).replace("{max}", n(hMax)))} ·
        ${esc(s.profile_climb.replace("{up}", n(p.up)).replace("{down}", n(p.down)))}.</p>
      <p class="rp-note">${esc(s.gradient_note)} Produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved.</p>`;
    const hit = el.querySelector<SVGRectElement>(".pf-hit")!;
    const svg = el.querySelector<SVGSVGElement>("svg")!;
    const move = (e: PointerEvent) => {
      const r = svg.getBoundingClientRect();
      const km = kmAtX(((e.clientX - r.left) / r.width) * width);
      const shown = draw(km);
      onHover?.(shown ? km : null);
    };
    hit.addEventListener("pointermove", move);
    hit.addEventListener("pointerdown", move);
    hit.addEventListener("pointerleave", () => { draw(null); onHover?.(null); });
    draw(cursorKm);
  }

  /** Draw the cursor; false when the km is off the profile (a gap between pieces). */
  function draw(km: number | null): boolean {
    cursorKm = km;
    const g = el.querySelector<SVGGElement>(".pf-cursor");
    if (!g) return false;
    const h = km == null ? null : heightAt(ps, km);
    if (km == null || h == null) { g.setAttribute("visibility", "hidden"); return false; }
    const cx = x(km), cy = y(h);
    g.setAttribute("visibility", "visible");
    const line = g.querySelector("line")!;
    line.setAttribute("x1", String(cx)); line.setAttribute("x2", String(cx));
    const c = g.querySelector("circle")!;
    c.setAttribute("cx", String(cx)); c.setAttribute("cy", String(cy));
    const t = g.querySelector<SVGTextElement>(".pf-label")!;
    t.textContent = `km ${formatKm(km)} · ${n(h)} m`;
    const flip = cx > width - 140; // keep the label inside the chart
    t.setAttribute("x", String(flip ? cx - 6 : cx + 6));
    t.setAttribute("text-anchor", flip ? "end" : "start");
    return true;
  }

  render();
  new ResizeObserver(() => { if ((el.clientWidth || 600) !== width) render(); }).observe(el);
  return { setCursor: (km) => { draw(km); } };
}
