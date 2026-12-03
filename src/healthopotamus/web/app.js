/* Healthopotamus dashboard. No framework, no build step: reads api/dashboard.json (relative URL,
   so it works under `healthopotamus serve`, a Home Assistant ingress panel, or a static host)
   and draws everything as SVG. Every chart has a table twin and keyboard access. */
"use strict";

const NS = "http://www.w3.org/2000/svg";
const DAY = 864e5;
const $ = (id) => document.getElementById(id);
const state = { data: null, days: 90, idx: null, renderers: [] };

// ---------------------------------------------------------------- formatting
const nf0 = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1, minimumFractionDigits: 1 });
const compact = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });
const dateLong = new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric", timeZone: "UTC" });
const dateMed = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
const dateShort = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
const monthFmt = new Intl.DateTimeFormat(undefined, { month: "short", timeZone: "UTC" });
const monthYear = new Intl.DateTimeFormat(undefined, { month: "short", year: "numeric", timeZone: "UTC" });

const toMs = (d) => Date.parse(d + "T00:00:00Z");
const isNum = (v) => typeof v === "number" && Number.isFinite(v);
const hours = (s) => (isNum(s) ? s / 3600 : null);
const hm = (h) => { const m = Math.round(h * 60); return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`; };
const mean = (xs) => { const v = xs.filter(isNum); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };

function el(tag, attrs = {}, parent, text) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) e.setAttribute(k, v);
  if (text != null) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}
function svgEl(tag, attrs = {}, parent, text) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) e.setAttribute(k, v);
  if (text != null) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}

// ---------------------------------------------------------------- metrics
// One place that knows what each metric means, how to show it, and which domain hue it wears.
const METRICS = {
  readiness: { label: "Readiness", unit: "", cls: "sleep", fmt: (v) => nf0.format(v), get: (d, i) => d.readiness[i] },
  sleep_h: { label: "Sleep", unit: "", cls: "sleep", fmt: (v) => hm(v), axis: (v) => `${nf0.format(v)}h`, get: (d, i) => hours(d.sleep_s[i]) },
  hrv: { label: "HRV", unit: "ms", cls: "sleep", fmt: (v) => nf0.format(v), get: (d, i) => d.hrv[i] },
  rhr: { label: "Resting heart rate", unit: "bpm", cls: "sleep", fmt: (v) => nf0.format(v), get: (d, i) => d.rhr[i] },
  sleep_score: { label: "Sleep score", unit: "", cls: "sleep", fmt: (v) => nf0.format(v), get: (d, i) => d.sleep_score[i] },
  steps: { label: "Steps", unit: "", cls: "sleep", fmt: (v) => nf0.format(v), axis: (v) => compact.format(v), get: (d, i) => d.steps[i] },
  kcal: { label: "Calories", unit: "kcal", cls: "food", fmt: (v) => nf0.format(v), axis: (v) => compact.format(v), get: (d, i) => d.kcal[i] },
  protein: { label: "Protein", unit: "g", cls: "food", fmt: (v) => nf0.format(v), get: (d, i) => d.protein[i] },
  weight: { label: "Weight", unit: "lb", cls: "body", fmt: (v) => nf1.format(v), get: (d, i) => d.weight_lb[i] },
  body_fat: { label: "Body fat", unit: "%", cls: "body", fmt: (v) => nf1.format(v), get: (d, i) => d.body_fat[i] },
};

function series(key, idx) {
  const d = state.data.daily, m = METRICS[key];
  return { dates: idx.map((i) => toMs(d.day[i])), values: idx.map((i) => { const v = m.get(d, i); return isNum(v) ? v : null; }) };
}

function rangeIdx() {
  const days = state.data.daily.day;
  if (!days.length) return [];
  if (!state.days) return days.map((_, i) => i);
  const from = toMs(days[days.length - 1]) - (state.days - 1) * DAY;
  const out = [];
  days.forEach((d, i) => { if (toMs(d) >= from) out.push(i); });
  return out;
}

function rolling(dates, values, windowDays, minCount = 3) {
  const out = new Array(values.length).fill(null);
  let lo = 0, sum = 0, n = 0;
  for (let i = 0; i < values.length; i++) {
    if (isNum(values[i])) { sum += values[i]; n++; }
    while (dates[lo] <= dates[i] - windowDays * DAY) { if (isNum(values[lo])) { sum -= values[lo]; n--; } lo++; }
    if (n >= minCount) out[i] = sum / n;
  }
  return out;
}

function niceTicks(min, max, count = 4) {
  if (min === max) { min -= 1; max += 1; }
  const raw = (max - min) / count, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((s) => s * mag).find((s) => s >= raw);
  const ticks = [];
  const end = Math.ceil(max / step - 1e-9) * step;
  for (let t = Math.floor(min / step + 1e-9) * step; t <= end + 1e-9; t += step) ticks.push(+t.toFixed(10));
  return ticks;
}

// ---------------------------------------------------------------- tooltip
const tip = () => $("tooltip");
function showTip(clientX, clientY, title, rows) {
  const t = tip();
  t.replaceChildren();
  el("div", { class: "tt-date" }, t, title);
  for (const r of rows) {
    const row = el("div", { class: `tt-row ${r.cls || ""}` }, t);
    if (r.cls) el("span", { class: "tt-key" }, row);
    el("b", {}, row, r.value);
    el("span", {}, row, r.label);
  }
  t.hidden = false;
  const w = t.offsetWidth, h = t.offsetHeight;
  let x = clientX + 14, y = clientY - h - 12;
  if (x + w > innerWidth - 8) x = clientX - w - 14;
  if (y < 8) y = clientY + 16;
  t.style.left = `${Math.max(8, x)}px`;
  t.style.top = `${y}px`;
}
const hideTip = () => { tip().hidden = true; };

// ---------------------------------------------------------------- table twin
function tableToggle(parent, build) {
  const btn = el("button", { type: "button", class: "table-toggle", "aria-expanded": "false" }, parent, "Show table");
  const box = el("div", { class: "chart-table", hidden: "" }, parent);
  btn.addEventListener("click", () => {
    const open = btn.getAttribute("aria-expanded") === "true";
    btn.setAttribute("aria-expanded", String(!open));
    btn.textContent = open ? "Show table" : "Hide table";
    box.hidden = open;
    if (!open && !box.firstChild) build(box);
  });
}
function table(box, head, rows, numericCols = []) {
  const t = el("table", {}, box), tr = el("tr", {}, el("thead", {}, t));
  head.forEach((h, j) => el("th", { scope: "col", class: numericCols.includes(j) ? "num" : null }, tr, h));
  const tb = el("tbody", {}, t);
  for (const r of rows) {
    const row = el("tr", {}, tb);
    r.forEach((c, j) => el("td", { class: numericCols.includes(j) ? "num" : null }, row, c ?? ""));
  }
}

// ---------------------------------------------------------------- line chart
/* dates/values arrays (values may contain nulls); draws the daily values faintly and a rolling
   average on top, with an end label, crosshair tooltip and keyboard stepping. */
function lineChart(host, { title, dates, values, cls, fmt, axisFmt, unit = "", windowDays = 7, avgLabel = "7-day average",
  height = 168, yZero = false, pointLabel = "That day", maxGapDays = 10 }) {
  const head = el("div", { class: "panel-row" }, host);
  el(host.tagName === "FIGURE" ? "figcaption" : "div", { class: host.tagName === "FIGURE" ? "panel-title" : "panel-sub" }, head, title);
  const valueBox = el("div", { class: "panel-value" }, head);
  const chart = el("div", { class: `chart ${cls}`, tabindex: "0", role: "img" }, host);
  const avg = rolling(dates, values, windowDays);
  const lastI = [...avg.keys()].reverse().find((i) => isNum(avg[i])) ?? [...values.keys()].reverse().find((i) => isNum(values[i]));
  const u = unit ? ` ${unit}` : "";

  if (lastI == null) {
    el("p", { class: "empty" }, chart, "No data in this range.");
    return;
  }
  const latest = isNum(avg[lastI]) ? avg[lastI] : values[lastI];
  el("strong", {}, valueBox, fmt(latest));
  valueBox.append(`${u} ${isNum(avg[lastI]) ? "avg" : ""}`);
  chart.setAttribute("aria-label", `${title}: ${avgLabel} ${fmt(latest)}${u} as of ${dateMed.format(dates[lastI])}. ` +
    "Use left and right arrow keys to read individual days.");

  const draw = () => {
    chart.querySelector("svg")?.remove();
    const W = Math.max(240, chart.clientWidth), H = height;
    const m = { l: 38, r: 48, t: 10, b: 22 };
    const finite = values.filter(isNum).concat(avg.filter(isNum));
    let lo = Math.min(...finite), hi = Math.max(...finite);
    if (yZero) lo = 0;
    const pad = (hi - lo) * 0.08 || 1;
    if (!yZero) lo -= pad;
    hi += pad;
    const ticks = niceTicks(lo, hi, 3);
    lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks[ticks.length - 1]);
    const x0 = dates[0], x1 = dates[dates.length - 1] || x0 + DAY;
    const X = (t) => m.l + ((t - x0) / Math.max(DAY, x1 - x0)) * (W - m.l - m.r);
    const Y = (v) => m.t + (1 - (v - lo) / (hi - lo)) * (H - m.t - m.b);
    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, height: H, "aria-hidden": "true" }, chart);

    for (const t of ticks) {
      svgEl("line", { class: "gridline", x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t) }, svg);
      svgEl("text", { class: "tick", x: m.l - 6, y: Y(t) + 4, "text-anchor": "end" }, svg, (axisFmt || fmt)(t));
    }
    svgEl("line", { class: "baseline", x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b }, svg);
    monthTicks(x0, x1, (W - m.l - m.r) / 70).forEach((t) =>
      svgEl("text", { class: "tick", x: X(t.ms), y: H - 6, "text-anchor": "middle" }, svg, t.label));

    const path = (vals) => {
      let d = "", prev = null;
      vals.forEach((v, i) => {
        if (!isNum(v)) return;
        const gap = prev != null && dates[i] - dates[prev] > maxGapDays * DAY;
        d += `${prev == null || gap ? "M" : "L"}${X(dates[i]).toFixed(1)},${Y(v).toFixed(1)}`;
        prev = i;
      });
      return d;
    };
    const dots = svgEl("g", { class: "raw-dots series-fill" }, svg);
    const r = values.length > 400 ? 1.3 : 1.8;
    values.forEach((v, i) => { if (isNum(v)) svgEl("circle", { cx: X(dates[i]).toFixed(1), cy: Y(v).toFixed(1), r }, dots); });
    svgEl("path", { class: "avg series", d: path(avg) }, svg);
    svgEl("circle", { class: "series-fill focus-dot", cx: X(dates[lastI]), cy: Y(latest), r: 4 }, svg);
    svgEl("text", { class: "endlabel", x: X(dates[lastI]) + 8, y: Y(latest) + 4 }, svg, fmt(latest));

    // crosshair layer
    const cross = svgEl("line", { class: "crosshair", y1: m.t, y2: H - m.b, visibility: "hidden" }, svg);
    const dot = svgEl("circle", { class: "series-fill focus-dot", r: 4.5, visibility: "hidden" }, svg);
    let cur = null;
    const show = (i, cx, cy) => {
      cur = i;
      const v = isNum(avg[i]) ? avg[i] : values[i];
      cross.setAttribute("x1", X(dates[i])); cross.setAttribute("x2", X(dates[i]));
      cross.setAttribute("visibility", "visible");
      if (isNum(v)) { dot.setAttribute("cx", X(dates[i])); dot.setAttribute("cy", Y(v)); dot.setAttribute("visibility", "visible"); }
      else dot.setAttribute("visibility", "hidden");
      const rect = svg.getBoundingClientRect();
      const px = cx ?? rect.left + (X(dates[i]) / W) * rect.width, py = cy ?? rect.top + (Y(isNum(v) ? v : lo) / H) * rect.height;
      showTip(px, py, dateMed.format(dates[i]), [
        { value: isNum(values[i]) ? `${fmt(values[i])}${u}` : "No reading", label: pointLabel, cls },
        { value: isNum(avg[i]) ? `${fmt(avg[i])}${u}` : "n/a", label: avgLabel },
      ]);
    };
    const nearest = (clientX) => {
      const rect = svg.getBoundingClientRect(), t = x0 + ((clientX - rect.left) / rect.width * W - m.l) / (W - m.l - m.r) * (x1 - x0);
      let lo2 = 0, hi2 = dates.length - 1;
      while (hi2 - lo2 > 1) { const mid = (lo2 + hi2) >> 1; (dates[mid] < t ? (lo2 = mid) : (hi2 = mid)); }
      return Math.abs(dates[lo2] - t) < Math.abs(dates[hi2] - t) ? lo2 : hi2;
    };
    const clear = () => { cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); hideTip(); };
    svg.addEventListener("pointermove", (e) => show(nearest(e.clientX), e.clientX, e.clientY));
    svg.addEventListener("pointerleave", clear);
    chart.onkeydown = (e) => {
      const step = { ArrowLeft: -1, ArrowRight: 1, Home: -Infinity, End: Infinity }[e.key];
      if (e.key === "Escape") { clear(); return; }
      if (step == null) return;
      e.preventDefault();
      const i = Math.max(0, Math.min(dates.length - 1, (cur ?? dates.length - 1) + (Number.isFinite(step) ? step : step > 0 ? dates.length : -dates.length)));
      show(i);
    };
    chart.onblur = clear;
  };
  state.renderers.push(draw);
  draw();
  tableToggle(host, (box) => {
    const rows = [];
    for (let i = dates.length - 1; i >= 0 && rows.length < 400; i--) {
      if (!isNum(values[i]) && !isNum(avg[i])) continue;
      rows.push([dateMed.format(dates[i]), isNum(values[i]) ? fmt(values[i]) : "", isNum(avg[i]) ? fmt(avg[i]) : ""]);
    }
    table(box, ["Date", `${title}${unit ? ` (${unit})` : ""}`, avgLabel], rows, [1, 2]);
  });
}

function monthTicks(x0, x1, maxTicks) {
  const out = [], start = new Date(x0), span = x1 - x0;
  let y = start.getUTCFullYear(), mo = start.getUTCMonth() + 1;
  const months = [];
  for (;;) {
    if (mo > 11) { mo = 0; y++; }
    const ms = Date.UTC(y, mo, 1);
    if (ms > x1) break;
    months.push(ms);
    mo++;
  }
  if (span < 45 * DAY) { // short ranges: weekly-ish day ticks
    const step = Math.max(1, Math.ceil(span / DAY / Math.max(2, maxTicks)));
    for (let t = x0; t <= x1; t += step * DAY) out.push({ ms: t, label: dateShort.format(t) });
    return out;
  }
  const every = Math.max(1, Math.ceil(months.length / Math.max(2, maxTicks)));
  const multiYear = span > 300 * DAY;
  months.forEach((ms, k) => {
    if (k % every) return;
    const d = new Date(ms);
    out.push({ ms, label: multiYear && d.getUTCMonth() === 0 ? String(d.getUTCFullYear()) : (multiYear && k === 0 ? monthYear.format(ms) : monthFmt.format(ms)) });
  });
  return out;
}

function sparkline(host, values, cls) {
  const W = 160, H = 36, v = values.map((x) => (isNum(x) ? x : null)), f = v.filter(isNum);
  if (f.length < 2) return;
  const lo = Math.min(...f), hi = Math.max(...f), X = (i) => 2 + (i / (v.length - 1)) * (W - 8), Y = (x) => 4 + (1 - (x - lo) / (hi - lo || 1)) * (H - 8);
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", class: cls, "aria-hidden": "true" }, host);
  let d = "", pen = false;
  v.forEach((x, i) => { if (!isNum(x)) return; d += `${pen ? "L" : "M"}${X(i).toFixed(1)},${Y(x).toFixed(1)}`; pen = true; });
  svgEl("path", { class: "avg series", d, "vector-effect": "non-scaling-stroke" }, svg);
  const li = v.length - 1 - [...v].reverse().findIndex(isNum);
  svgEl("circle", { class: "series-fill", cx: X(li), cy: Y(v[li]), r: 3 }, svg);
}

// ---------------------------------------------------------------- brief + vitals
function renderBrief() {
  const d = state.data.daily, n = d.day.length;
  if (!n) { $("brief-date").textContent = "No data yet"; $("brief-text").textContent = "Connect a source to get your first morning brief."; return; }
  let i = n - 1;
  while (i > 0 && !isNum(d.readiness[i])) i--;
  const day = toMs(d.day[i]);
  const window30 = (key) => mean(d.day.map((x, j) => (toMs(x) < day && toMs(x) >= day - 30 * DAY ? d[key][j] : null)));
  const r = d.readiness[i], hrv = d.hrv[i], hrv30 = window30("hrv"), sleep = hours(d.sleep_s[i]);
  const mood = !isNum(r) ? "Here's where things stand." : r >= 85 ? "Ready to push." : r >= 70 ? "Recovered." : r >= 60 ? "Running a little low." : "Take it easy today.";

  $("brief-date").textContent = dateLong.format(day);
  const text = $("brief-text");
  text.replaceChildren();
  el("span", { class: "lede" }, text, mood);
  const parts = [];
  if (isNum(r)) parts.push(`Readiness ${nf0.format(r)}`);
  if (isNum(hrv) && isNum(hrv30)) {
    const pct = Math.round(((hrv - hrv30) / hrv30) * 100);
    parts.push(`HRV ${nf0.format(hrv)} ms, ${Math.abs(pct)}% ${pct >= 0 ? "above" : "below"} your 30-day normal`);
  }
  let s = parts.join(", ") + ".";
  if (isNum(sleep)) s += ` You slept ${hm(sleep)}.`;
  const y = d.day.indexOf(new Date(day - DAY).toISOString().slice(0, 10));
  if (y >= 0 && d.workouts[y]) s += ` Yesterday was ${d.workout_type[y]} day, ${nf0.format(d.sets[y] || 0)} working sets.`;
  else if (y >= 0) s += " Yesterday was a rest day.";
  text.append(s);
  text.classList.add("ready");

  const vitals = $("vitals");
  vitals.replaceChildren();
  const last30 = d.day.map((_, j) => j).filter((j) => toMs(d.day[j]) > day - 30 * DAY && toMs(d.day[j]) <= day);
  const tile = (label, key, value, unit, delta, cls, getter) => {
    const box = el("div", { class: "vital" }, vitals);
    el("dt", {}, box, label);
    const dd = el("dd", {}, box);
    const val = el("div", { class: "value" }, dd, value ?? "n/a");
    if (unit && value != null) el("span", { class: "unit" }, val, unit);
    const del = el("div", { class: "delta" }, dd);
    if (delta) { const sp = el("span", { class: delta.cls }, del, delta.text); if (delta.rest) del.append(delta.rest); }
    sparkline(dd, last30.map((j) => getter(d, j)), cls);
  };
  const vsAvg = (now, avg, unit, upIsGood, digits = 0) => {
    if (!isNum(now) || !isNum(avg)) return null;
    const diff = now - avg, f = digits ? nf1 : nf0;
    if (Math.abs(diff) < (digits ? 0.05 : 0.5)) return { text: "Level", rest: " with your 30-day average", cls: "" };
    const up = diff > 0, good = up === upIsGood;
    return { text: `${up ? "▲" : "▼"} ${f.format(Math.abs(diff))}${unit}`, rest: " vs 30-day average",
      cls: upIsGood == null ? "" : good ? "up-good" : "up-bad" };
  };
  tile("Readiness", "readiness", isNum(r) ? nf0.format(r) : null, "", vsAvg(r, window30("readiness"), "", true), "sleep", METRICS.readiness.get);
  tile("Sleep", "sleep", isNum(sleep) ? hm(sleep) : null, "", vsAvg(sleep && sleep * 60, mean(last30.map((j) => hours(d.sleep_s[j]))) * 60, " min", true),
    "sleep", METRICS.sleep_h.get);
  tile("HRV", "hrv", isNum(hrv) ? nf0.format(hrv) : null, "ms", vsAvg(hrv, hrv30, " ms", true), "sleep", METRICS.hrv.get);
  let wi = i; while (wi > 0 && !isNum(d.weight_lb[wi])) wi--;
  const w = d.weight_lb[wi];
  const w30 = d.day.findIndex((x, j) => toMs(x) >= toMs(d.day[wi]) - 30 * DAY && isNum(d.weight_lb[j]));
  const wDelta = isNum(w) && w30 >= 0 && isNum(d.weight_lb[w30]) ? w - d.weight_lb[w30] : null;
  tile("Weight", "weight", isNum(w) ? nf1.format(w) : null, "lb",
    isNum(wDelta) ? { text: `${wDelta > 0 ? "▲" : "▼"} ${nf1.format(Math.abs(wDelta))} lb`, rest: " over 30 days", cls: "" } : null,
    "body", METRICS.weight.get);
}

// ---------------------------------------------------------------- sections
function renderTrends(idx) {
  const grid = $("trend-grid");
  grid.replaceChildren();
  for (const key of ["readiness", "sleep_h", "hrv", "rhr", "sleep_score", "steps"]) {
    const m = METRICS[key], s = series(key, idx);
    const fig = el("figure", { class: "panel" }, grid);
    lineChart(fig, { title: m.label, ...s, cls: m.cls, fmt: m.fmt, axisFmt: m.axis, unit: m.unit, yZero: key === "steps" });
  }
}

function renderBody(idx) {
  const grid = $("body-grid");
  grid.replaceChildren();
  const cutoff = state.data.meta.min_logged_kcal;
  if (cutoff) $("food-note").textContent = `Days with less than ${nf0.format(cutoff)} kcal logged count as partly logged and are left out of the food charts.`;
  for (const key of ["kcal", "protein", "weight", "body_fat"]) {
    const m = METRICS[key], s = series(key, idx);
    const fig = el("figure", { class: "panel" }, grid);
    lineChart(fig, { title: m.label, ...s, cls: m.cls, fmt: m.fmt, axisFmt: m.axis, unit: m.unit,
      pointLabel: key === "weight" || key === "body_fat" ? "Morning weigh-in" : "Logged that day" });
  }
}

function volumeBins() {
  const v = state.data.daily.volume_lb.filter((x) => isNum(x) && x > 0).sort((a, b) => a - b);
  const q = (p) => v[Math.floor(p * (v.length - 1))] ?? 0;
  return [q(0.25), q(0.5), q(0.75)];
}
const binOf = (v, bins) => (!isNum(v) || v <= 0 ? 0 : v <= bins[0] ? 1 : v <= bins[1] ? 2 : v <= bins[2] ? 3 : 4);

function renderTraining(idx) {
  const d = state.data.daily;
  const bins = volumeBins();
  const lastDay = idx.length ? toMs(d.day[idx[idx.length - 1]]) : Date.now();
  const spanDays = state.days || 371;
  const weeks = Math.min(53, Math.max(5, Math.ceil(spanDays / 7)));
  const byDay = new Map(d.day.map((x, i) => [x, i]));

  // calendar
  const cal = $("calendar");
  const drawCal = () => {
    cal.replaceChildren();
    const W = Math.max(280, cal.clientWidth), left = 36, top = 18;
    const cell = Math.max(6, Math.min(30, Math.floor((W - left) / weeks) - 2)), gap = 2, H = top + 7 * (cell + gap);
    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img",
      "aria-label": `Workout calendar for the last ${weeks} weeks. Use the table below for every day.` }, cal);
    const endDow = (new Date(lastDay).getUTCDay() + 6) % 7; // Monday = 0
    const firstMonday = lastDay - endDow * DAY - (weeks - 1) * 7 * DAY;
    ["Mon", "Wed", "Fri"].forEach((lbl, k) => svgEl("text", { class: "tick", x: 0, y: top + (k * 2) * (cell + gap) + cell / 2 + 4 }, svg, lbl));
    let lastMonth = -1;
    const g = svgEl("g", { class: "month" }, svg);
    for (let w = 0; w < weeks; w++) {
      const x = left + w * (cell + gap), weekStart = firstMonday + w * 7 * DAY, mo = new Date(weekStart).getUTCMonth();
      if (mo !== lastMonth && w < weeks - 1) { svgEl("text", { x, y: 11 }, g, monthFmt.format(weekStart)); lastMonth = mo; }
      for (let dow = 0; dow < 7; dow++) {
        const t = weekStart + dow * DAY;
        if (t > lastDay) continue;
        const key = new Date(t).toISOString().slice(0, 10), i = byDay.get(key);
        const vol = i != null ? d.volume_lb[i] : null, b = binOf(vol, bins);
        const r = svgEl("rect", { class: "day", x, y: top + dow * (cell + gap), width: cell, height: cell, rx: 3 }, svg);
        r.style.fill = `var(--vol-${b})`;
        r.addEventListener("pointermove", (e) => showTip(e.clientX, e.clientY, dateMed.format(t), i != null && d.workouts[i]
          ? [{ value: `${d.workout_type[i]}`, label: "workout", cls: "train" },
             { value: `${nf0.format(d.sets[i] || 0)} sets`, label: `${compact.format(vol || 0)} lb volume` }]
          : [{ value: "Rest day", label: "" }]));
        r.addEventListener("pointerleave", hideTip);
      }
    }
  };
  state.renderers.push(drawCal);
  drawCal();
  const legend = $("calendar-legend");
  legend.replaceChildren();
  legend.append("Rest");
  el("i", {}, legend).style.background = "var(--vol-0)";
  legend.append(" Less");
  for (let b = 1; b <= 4; b++) el("i", {}, legend).style.background = `var(--vol-${b})`;
  legend.append("More");
  const legendWrap = legend.parentElement;
  legendWrap.querySelector(".table-toggle")?.remove();
  legendWrap.querySelector(".chart-table")?.remove();
  tableToggle(legendWrap, (box) => table(box, ["Date", "Workout", "Working sets", "Volume (lb)", "Minutes"],
    idx.filter((i) => d.workouts[i]).reverse().slice(0, 400).map((i) => [dateMed.format(toMs(d.day[i])), d.workout_type[i],
      nf0.format(d.sets[i] || 0), nf0.format(d.volume_lb[i] || 0), isNum(d.training_min[i]) ? nf0.format(d.training_min[i]) : ""]),
    [2, 3, 4]));

  // stats
  const wk = idx.filter((i) => d.workouts[i]);
  const spanWeeks = Math.max(1, idx.length ? (toMs(d.day[idx[idx.length - 1]]) - toMs(d.day[idx[0]])) / DAY / 7 : 1);
  const count = (t) => wk.filter((i) => (d.workout_type[i] || "").split(",").includes(t)).length;
  const runs = state.data.runs.filter((r) => toMs(r[0]) >= (idx.length ? toMs(d.day[idx[0]]) : 0));
  const longest = runs.reduce((a, r) => Math.max(a, r[1]), 0);
  const stats = [
    ["Workouts", nf0.format(wk.length), ""],
    ["Per week", nf1.format(wk.length / spanWeeks), ""],
    ["Sets per workout", wk.length ? nf0.format(mean(wk.map((i) => d.sets[i]))) : "n/a", ""],
    ["Volume lifted", compact.format(wk.reduce((a, i) => a + (d.volume_lb[i] || 0), 0)), " lb"],
    ["Push days", nf0.format(count("push")), ""],
    ["Pull days", nf0.format(count("pull")), ""],
    ["Leg days", nf0.format(count("legs")), ""],
    longest ? ["Longest run", nf1.format(longest), " mi"] : ["Runs", "0", ""],
  ];
  const dl = $("training-stats");
  dl.replaceChildren();
  for (const [label, value, unit] of stats) {
    const box = el("div", {}, dl);
    el("dt", {}, box, label);
    const dd = el("dd", {}, box, value);
    if (unit) el("small", {}, dd, unit);
  }

  renderWeeklyVolume(idx);
  renderExercise(idx);
}

function renderWeeklyVolume(idx) {
  const host = $("weekly-volume"), d = state.data.daily;
  host.replaceChildren();
  const head = el("div", { class: "panel-row" }, host);
  el("figcaption", { class: "panel-title" }, head, "Weekly volume");
  el("div", { class: "panel-value" }, head, "lb lifted per week");
  const weeks = new Map();
  for (const i of idx) {
    const t = toMs(d.day[i]), monday = t - ((new Date(t).getUTCDay() + 6) % 7) * DAY;
    const w = weeks.get(monday) || { vol: 0, n: 0 };
    w.vol += d.volume_lb[i] || 0; w.n += d.workouts[i] ? 1 : 0;
    weeks.set(monday, w);
  }
  const rows = [...weeks.entries()].sort((a, b) => a[0] - b[0]);
  const chart = el("div", { class: "chart train", role: "img",
    "aria-label": `Weekly training volume for ${rows.length} weeks. The table below lists every week.` }, host);
  const draw = () => {
    chart.replaceChildren();
    if (!rows.length) { el("p", { class: "empty" }, chart, "No workouts in this range."); return; }
    const W = Math.max(240, chart.clientWidth), H = 168, m = { l: 38, r: 8, t: 10, b: 22 };
    const max = Math.max(...rows.map((r) => r[1].vol)) || 1, ticks = niceTicks(0, max, 3), top = ticks[ticks.length - 1];
    const Y = (v) => m.t + (1 - v / top) * (H - m.t - m.b), band = (W - m.l - m.r) / rows.length;
    const bw = Math.max(1, Math.min(24, band - 2));
    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, height: H, "aria-hidden": "true" }, chart);
    ticks.forEach((t) => { svgEl("line", { class: "gridline", x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t) }, svg);
      svgEl("text", { class: "tick", x: m.l - 6, y: Y(t) + 4, "text-anchor": "end" }, svg, compact.format(t)); });
    rows.forEach(([monday, w], k) => {
      const x = m.l + k * band + (band - bw) / 2, y = Y(w.vol), h = H - m.b - y;
      const r = Math.min(4, bw / 2, h);
      const p = h <= 0 ? "" : `M${x},${H - m.b}V${y + r}Q${x},${y} ${x + r},${y}H${x + bw - r}Q${x + bw},${y} ${x + bw},${y + r}V${H - m.b}Z`;
      const bar = svgEl("path", { class: "series-fill", d: p }, svg);
      const hit = svgEl("rect", { x: m.l + k * band, y: m.t, width: band, height: H - m.t - m.b, fill: "transparent" }, svg);
      hit.addEventListener("pointermove", (e) => { bar.style.opacity = 0.75; showTip(e.clientX, e.clientY, `Week of ${dateMed.format(monday)}`,
        [{ value: `${compact.format(w.vol)} lb`, label: "volume", cls: "train" }, { value: nf0.format(w.n), label: w.n === 1 ? "workout" : "workouts" }]); });
      hit.addEventListener("pointerleave", () => { bar.style.opacity = ""; hideTip(); });
    });
    svgEl("line", { class: "baseline", x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b }, svg);
    const span = rows[rows.length - 1][0] - rows[0][0];
    monthTicks(rows[0][0], rows[rows.length - 1][0], (W - m.l - m.r) / 70).forEach((t) => {
      const k = Math.round(((t.ms - rows[0][0]) / Math.max(DAY, span)) * (rows.length - 1));
      svgEl("text", { class: "tick", x: m.l + k * band + band / 2, y: H - 6, "text-anchor": "middle" }, svg, t.label);
    });
  };
  state.renderers.push(draw);
  draw();
  tableToggle(host, (box) => table(box, ["Week of", "Volume (lb)", "Workouts"],
    rows.slice().reverse().map(([m, w]) => [dateMed.format(m), nf0.format(w.vol), nf0.format(w.n)]), [1, 2]));
}

function renderExercise(idx) {
  const select = $("exercise-select"), host = $("exercise-chart"), ex = state.data.exercises;
  const from = idx.length ? state.data.daily.day[idx[0]] : "0000";
  if (!select.options.length) {
    ex.forEach((e, k) => el("option", { value: String(k) }, select, e.name));
    select.addEventListener("change", () => renderExercise(rangeIdx()));
  }
  host.replaceChildren();
  const e = ex[+select.value || 0];
  if (!e) { el("p", { class: "empty" }, host, "No strength workouts yet."); return; }
  const pts = e.points.filter((p) => p[0] >= from);
  const fig = el("div", {}, host);
  lineChart(fig, { title: "Estimated 1-rep max", dates: pts.map((p) => toMs(p[0])), values: pts.map((p) => p[2]),
    cls: "train", fmt: (v) => nf0.format(v), unit: "lb", windowDays: 28, avgLabel: "4-week average",
    pointLabel: "Best set that day", maxGapDays: 21 });
}

// ---------------------------------------------------------------- recovery drivers
const DRIVERS = [
  { a: "protein", lag: 1, b: "hrv", title: "Protein the day before", unitA: "g", outcome: "HRV", unitB: "ms" },
  { a: "alcohol", lag: 1, b: "hrv", title: "Alcohol the day before", unitA: "g", outcome: "HRV", unitB: "ms", binary: ["no alcohol", "any alcohol"] },
  { a: "sleep_h", lag: 0, b: "readiness", title: "How long you slept", unitA: "h", outcome: "readiness", unitB: "" },
  { a: "volume_lb", lag: 1, b: "readiness", title: "Training volume the day before", unitA: "lb", outcome: "readiness", unitB: "" },
  { a: "kcal", lag: 1, b: "hrv", title: "Calories the day before", unitA: "kcal", outcome: "HRV", unitB: "ms" },
  { a: "sets", lag: 1, b: "rhr", title: "Working sets the day before", unitA: "sets", outcome: "resting heart rate", unitB: "bpm" },
];
const pick = (key, i) => {
  const d = state.data.daily;
  if (key === "sleep_h") return hours(d.sleep_s[i]);
  if (key === "alcohol") return isNum(d.kcal[i]) ? (d.alcohol[i] || 0) : null; // only on fully logged days
  if (key === "volume_lb" || key === "sets") return d.workouts[i] ? d[key][i] : (isNum(d.readiness[i]) ? 0 : null);
  return d[key][i];
};

function pearson(pairs) {
  const n = pairs.length, mx = mean(pairs.map((p) => p[0])), my = mean(pairs.map((p) => p[1]));
  let sxy = 0, sxx = 0, syy = 0;
  for (const [x, y] of pairs) { sxy += (x - mx) * (y - my); sxx += (x - mx) ** 2; syy += (y - my) ** 2; }
  return sxx && syy ? sxy / Math.sqrt(sxx * syy) : 0;
}

function analyse(def, idx) {
  const d = state.data.daily, byDay = new Map(d.day.map((x, i) => [x, i])), pairs = [];
  for (const i of idx) {
    const a = pick(def.a, i);
    if (!isNum(a)) continue;
    const j = def.lag ? byDay.get(new Date(toMs(d.day[i]) + def.lag * DAY).toISOString().slice(0, 10)) : i;
    if (j == null) continue;
    const b = d[def.b][j];
    if (isNum(b)) pairs.push([a, b]);
  }
  if (pairs.length < 30) return { def, n: pairs.length, why: `Not enough days with both measurements in this range (${pairs.length} of the 30 needed).` };
  pairs.sort((p, q) => p[0] - q[0]);
  const zeros = pairs.filter((p) => p[0] === 0).length;
  let groups;
  if (def.binary || zeros / pairs.length > 0.4) {
    const none = pairs.filter((p) => p[0] === 0), some = pairs.filter((p) => p[0] > 0);
    if (none.length < 10 || some.length < 10) {
      return { def, n: pairs.length, why: `Too few days in each group to compare (${none.length} with ${def.binary?.[0] ?? "none"}, ` +
        `${some.length} with ${def.binary?.[1] ?? "some"}; 10 of each needed). Try a longer range.` };
    }
    groups = [{ label: def.binary?.[0] ?? "none", rows: none }, { label: def.binary?.[1] ?? "some", rows: some }];
  } else {
    const k = Math.floor(pairs.length / 3);
    groups = [{ label: "low", rows: pairs.slice(0, k) }, { label: "middle", rows: pairs.slice(k, pairs.length - k) },
      { label: "high", rows: pairs.slice(pairs.length - k) }];
  }
  groups.forEach((g) => { g.b = mean(g.rows.map((p) => p[1])); g.lo = g.rows[0][0]; g.hi = g.rows[g.rows.length - 1][0]; });
  return { def, n: pairs.length, r: pearson(pairs), groups };
}

function fmtA(def, v) {
  if (def.a === "sleep_h") return hm(v);
  if (def.a === "volume_lb") return `${compact.format(v)} lb`;
  return `${nf0.format(v)} ${def.unitA}`;
}

function renderDrivers(idx) {
  const list = $("driver-list");
  list.replaceChildren();
  const results = DRIVERS.map((d) => analyse(d, idx)).sort((x, y) => Math.abs(y.r ?? -1) - Math.abs(x.r ?? -1));
  for (const res of results) {
    const li = el("li", { class: "driver" }, list), text = el("div", {}, li), def = res.def;
    el("h3", {}, text, def.title);
    if (!res.groups) {
      el("p", {}, text, res.why);
      continue;
    }
    const g = res.groups, first = g[0], last = g[g.length - 1], ub = def.unitB ? ` ${def.unitB}` : "";
    const when = def.lag ? "After" : "On";
    const fmtB = (v) => (def.b === "readiness" ? nf0.format(v) : nf1.format(v));
    const sentence = g.length === 2
      ? `${when} days with ${first.label === "no alcohol" ? "no alcohol" : first.label}, your ${def.outcome} averaged ${fmtB(first.b)}${ub}. ` +
        `${when} days with ${last.label === "any alcohol" ? "some alcohol" : last.label}, ${fmtB(last.b)}${ub}.`
      : `${when} your highest days (${fmtA(def, last.lo)} or more), your ${def.outcome} averaged ${fmtB(last.b)}${ub}. ` +
        `${when} your lowest (up to ${fmtA(def, first.hi)}), ${fmtB(first.b)}${ub}.`;
    el("p", {}, text, sentence);
    const a = Math.abs(res.r), word = a < 0.1 ? "No clear link" : a < 0.3 ? "Weak link" : a < 0.5 ? "Moderate link" : "Strong link";
    const st = el("span", { class: "strength" }, text);
    el("b", {}, st, word);
    st.append(` (r = ${res.r.toFixed(2)}, ${nf0.format(res.n)} days)`);

    // Mini chart: groups left to right (low -> high), height = the outcome's average in that group.
    const W = 300, H = 92, padX = 42, top = 22, bottom = 22, vals = g.map((x) => x.b);
    let lo = Math.min(...vals), hi = Math.max(...vals);
    const spread = Math.max(hi - lo, def.b === "readiness" ? 4 : 3);
    const midV = (lo + hi) / 2; lo = midV - spread * 0.6; hi = midV + spread * 0.6;
    const X = (k) => padX + (g.length === 1 ? 0 : (k / (g.length - 1)) * (W - 2 * padX));
    const Y = (v) => top + (1 - (v - lo) / (hi - lo)) * (H - top - bottom);
    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: METRICS[def.b]?.cls || "sleep", role: "img",
      "aria-label": `${def.outcome} by group: ${g.map((x) => `${x.label} ${fmtB(x.b)}`).join(", ")}` }, li);
    svgEl("line", { class: "baseline", x1: padX - 16, x2: W - padX + 16, y1: H - bottom, y2: H - bottom }, svg);
    svgEl("path", { class: "avg series", d: g.map((x, k) => `${k ? "L" : "M"}${X(k)},${Y(x.b)}`).join("") }, svg);
    g.forEach((x, k) => {
      svgEl("circle", { class: "series-fill focus-dot", cx: X(k), cy: Y(x.b), r: 5 }, svg);
      svgEl("text", { class: "dot-value", x: X(k), y: Y(x.b) - 10, "text-anchor": "middle" }, svg, fmtB(x.b));
      svgEl("text", { class: "dot-label", x: X(k), y: H - 6, "text-anchor": "middle" }, svg, x.label);
    });
  }
}

// ---------------------------------------------------------------- sources
const ICONS = {
  ok: "M3 8.5l3 3 7-7", stale: "M8 4v5M8 11.5v.5", off: "M4 8h8", demo: "M8 3v5l3 2",
};
function renderSources() {
  const body = $("sources-body"), demo = state.data.meta.dataset === "demo", today = Date.now();
  body.replaceChildren();
  let missing = false;
  for (const s of state.data.sources) {
    const tr = el("tr", {}, body);
    el("td", {}, tr, s.name);
    el("td", {}, tr, s.what);
    el("td", {}, tr, s.rows ? `${nf0.format(s.rows)} days, ${monthYear.format(toMs(s.first))} to ${monthYear.format(toMs(s.last))}` : "None yet");
    const at = s.last_update?.at ? Date.parse(s.last_update.at) : null;
    el("td", {}, tr, at ? relTime(at) : "Never");
    let kind, label;
    if (demo) { kind = "demo"; label = "Demo data"; }
    else if (!s.rows) { kind = "off"; label = "Not connected"; missing = true; }
    else if (s.last_update?.status === "error") { kind = "stale"; label = "Last sync failed"; }
    else if (today - toMs(s.last) > 3 * DAY) { kind = "stale"; label = s.kind === "import" ? "Import a newer export" : "Behind"; }
    else { kind = "ok"; label = "Up to date"; }
    const cell = el("td", {}, tr), st = el("span", { class: `status ${kind}` }, cell);
    const svg = svgEl("svg", { viewBox: "0 0 16 16", "aria-hidden": "true" }, st);
    svgEl("circle", { cx: 8, cy: 8, r: 7, fill: "none", stroke: "currentColor", "stroke-width": 1.5 }, svg);
    svgEl("path", { d: ICONS[kind], fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round" }, svg);
    st.append(label);
  }
  $("onboard").hidden = !(demo || missing);
}
function relTime(ms) {
  const mins = Math.round((Date.now() - ms) / 60000);
  if (mins < 2) return "Just now";
  if (mins < 60) return `${mins} minutes ago`;
  const h = Math.round(mins / 60);
  if (h < 36) return `${h} hours ago`;
  return dateMed.format(ms);
}

// ---------------------------------------------------------------- page
function renderRange() {
  state.renderers = [];
  const idx = rangeIdx(), d = state.data.daily;
  document.querySelectorAll("#range-options button").forEach((b) =>
    b.setAttribute("aria-checked", String(+b.dataset.days === state.days)));
  $("range-span").textContent = idx.length
    ? `${dateMed.format(toMs(d.day[idx[0]]))} to ${dateMed.format(toMs(d.day[idx[idx.length - 1]]))}` : "";
  renderTrends(idx);
  renderTraining(idx);
  renderDrivers(idx);
  renderBody(idx);
}

function setupRange() {
  const buttons = [...document.querySelectorAll("#range-options button")];
  buttons.forEach((b, k) => {
    b.addEventListener("click", () => { state.days = +b.dataset.days; renderRange(); b.focus(); });
    b.addEventListener("keydown", (e) => {
      const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      buttons[(k + step + buttons.length) % buttons.length].click();
    });
  });
}

function setupTheme() {
  const modes = ["auto", "light", "dark"], btn = $("theme-toggle");
  const apply = (m) => {
    if (m === "auto") delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = m;
    btn.textContent = `Theme: ${m}`;
  };
  let mode = "auto";
  try { mode = localStorage.getItem("hp-theme") || "auto"; } catch { /* storage blocked: stay on auto */ }
  apply(mode);
  btn.addEventListener("click", () => {
    mode = modes[(modes.indexOf(mode) + 1) % modes.length];
    try { localStorage.setItem("hp-theme", mode); } catch { /* ignore */ }
    apply(mode);
  });
}

let resizeTimer;
addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => state.renderers.forEach((r) => r()), 120);
});

async function main() {
  setupTheme();
  setupRange();
  const mainEl = $("main");
  mainEl.setAttribute("aria-busy", "true");
  try {
    const res = await fetch("api/dashboard.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}: ${(await res.text()).slice(0, 200)}`);
    state.data = await res.json();
  } catch (err) {
    $("brief-date").textContent = "Couldn't load your data";
    const box = el("div", { class: "load-error" });
    el("p", {}, box, "The dashboard couldn't read api/dashboard.json. If you're running it yourself, start it with " +
      "healthopotamus serve and open the address it prints.");
    el("p", {}, box, `Details: ${err.message}`);
    $("brief-text").replaceWith(box);
    mainEl.removeAttribute("aria-busy");
    return;
  }
  const meta = state.data.meta;
  $("demo-note").hidden = meta.dataset !== "demo";
  if (meta.dataset === "demo") document.title = "Healthopotamus demo";
  $("generated").textContent = meta.last_day
    ? `Data through ${dateMed.format(toMs(meta.last_day))}. Page built ${relTime(Date.parse(meta.generated_at)).toLowerCase()}.` : "";
  renderBrief();
  renderSources();
  renderRange();
  mainEl.removeAttribute("aria-busy");
}

main();
