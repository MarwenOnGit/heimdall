"use strict";
// Line charts in plain SVG: one measure per chart, reference lines for limits
// and alert thresholds, and a crosshair that also works from the keyboard.

const SVG = "http://www.w3.org/2000/svg";
function s(tag, attrs = {}, ...kids) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) el.setAttribute(k, v);
  el.append(...kids.filter((k) => k != null));
  return el;
}

const trim = (n, digits) => String(+n.toFixed(digits));
const FORMAT = {
  percent: (v) => `${trim(v, v < 10 ? 1 : 0)}%`,
  ms: (v) => (v >= 1000 ? `${trim(v / 1000, 2)} s` : `${trim(v, v < 10 ? 1 : 0)} ms`),
  rate: (v) => `${trim(v, v < 10 ? 1 : 0)}/s`,
  bytes: (v) => (v >= 2 ** 30 ? `${trim(v / 2 ** 30, 2)} GiB` : `${trim(v / 2 ** 20, 0)} MiB`),
  cpu: (v) => `${trim(v * 1000, 0)}m`,
  count: (v) => trim(v, v < 10 ? 1 : 0),
};

// Every measure Heimdall's alert rules and verification look at.
const PANELS = {
  errors: { title: "Error rate", unit: "percent", refs: [["alert above", 5]] },
  p95: { title: "Latency, p95", unit: "ms", refs: [["alert above", 1000]] },
  requests: { title: "Requests", unit: "rate" },
  memory: { title: "Memory", unit: "bytes", limit: "memory_limit", limitName: "limit" },
  cpu: { title: "CPU", unit: "cpu", limit: "cpu_limit", limitName: "limit" },
  restarts: { title: "Restarts in 10 min", unit: "count" },
  ready: { title: "Ready replicas", unit: "count", limit: "replicas", limitName: "wanted" },
};

const clock = (seconds) => new Date(seconds * 1000).toISOString().slice(11, 19);

function niceTop(max, unit) {
  // Memory ticks fall on round MiB, everything else on round decimals.
  const scale = unit === "bytes" ? 2 ** 20 : unit === "cpu" ? 0.001 : 1;
  const v = max / scale || 1;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 4, 5, 10].map((m) => m * p).find((t) => t >= v * 1.05) * scale || 10 * p * 2 * scale;
}

const last = (points) => {
  for (let i = points.length - 1; i >= 0; i--) if (points[i][1] != null) return points[i][1];
  return null;
};

/** No container can use more memory than its own limit, so a higher number is
 *  an old pod still running during a rollout, next to a new, lower limit. */
const otherPod = (used, limit) => (used > limit ? " on another pod" : "");

function path(points, x, y, step) {
  let d = "", pen = false, before = null;
  for (const [t, v] of points) {
    if (v == null || (before && t - before[0] > step * 2.5)) pen = false;
    if (v != null) {
      d += pen ? `L${x(t).toFixed(1)} ${y(v).toFixed(1)}` : `M${x(t).toFixed(1)} ${y(v).toFixed(1)}`;
      pen = true;
      before = [t, v];
    }
  }
  return d;
}

/** One chart. `data` is what /api/metrics returned; `extra` adds reference
 *  lines ([name, value]); `marks` are numbered events ([number, seconds]). */
function chart(key, data, { start, end, extra = [], marks = [], width = 320 }) {
  const panel = PANELS[key];
  const format = FORMAT[panel.unit];
  const points = data[key] || [];
  const limit = (panel.limit && data[panel.limit]) || [];
  const now = last(points);
  const figure = document.createElement("figure");
  figure.className = "chart";

  const caption = document.createElement("figcaption");
  const title = document.createElement("h3");
  title.textContent = panel.title;
  const value = document.createElement("b");
  value.textContent = now == null ? "" : format(now);
  caption.append(title, value);

  const constants = [...(panel.refs || []), ...extra];
  const refs = document.createElement("div");
  refs.className = "refs";
  refs.textContent = [
    ...(last(limit) != null ? [`${panel.limitName} ${format(last(limit))}${key === "memory" ? otherPod(now, last(limit)) : ""}`] : []),
    ...constants.map(([name, v]) => `${name} ${format(v)}`),
  ].join(", ");
  figure.append(caption, refs);

  if (now == null) {
    const none = document.createElement("div");
    none.className = "none";
    none.textContent = "No data in this period";
    figure.append(none);
    return figure;
  }

  const H = 140, left = 46, right = 8, top = 14, bottom = 20;
  const peak = Math.max(0, ...points.map((p) => p[1] ?? 0));
  // A reference far above the data would flatten it; then it is only named.
  const near = (v) => v != null && v > 0 && v <= Math.max(peak * 4, 0);
  const shown = constants.filter(([, v]) => near(v));
  const showLimit = panel.unit === "count" || near(last(limit));
  const highest = Math.max(
    peak, ...shown.map((r) => r[1]), ...(showLimit ? limit.map((p) => p[1] ?? 0).filter((v) => v <= peak * 8 || panel.unit === "count") : []),
  );
  const yMax = niceTop(highest, panel.unit);
  const x = (t) => left + ((t - start) / (end - start)) * (width - left - right);
  const y = (v) => H - bottom - (Math.min(v, yMax) / yMax) * (H - top - bottom);
  const step = points.length > 1 ? points[1][0] - points[0][0] : 15;

  const root = s("svg", {
    viewBox: `0 0 ${width} ${H}`, role: "img", tabindex: "0",
    "aria-label": `${panel.title}: now ${format(now)}, highest ${format(peak)}. ${refs.textContent}`,
  });
  for (const v of [0, yMax / 2, yMax]) {
    root.append(
      s("line", { x1: left, x2: width - right, y1: y(v), y2: y(v), stroke: "#2a2e34" }),
      s("text", { x: left - 8, y: y(v) + 4, "text-anchor": "end" }, format(v)),
    );
  }
  root.append(
    s("text", { x: left, y: H - 4 }, clock(start).slice(0, 5)),
    s("text", { x: width - right, y: H - 4, "text-anchor": "end" }, clock(end).slice(0, 5)),
  );
  for (const [number, t] of marks) {
    if (t < start || t > end) continue;
    root.append(
      s("line", { x1: x(t), x2: x(t), y1: top, y2: H - bottom, stroke: "#5b626d" }),
      s("text", { x: x(t), y: top - 4, "text-anchor": "middle" }, String(number)),
    );
  }
  const dashed = { stroke: "#a0a7b1", "stroke-width": 1.5, "stroke-dasharray": "6 4", fill: "none" };
  for (const [, v] of shown) root.append(s("line", { x1: left, x2: width - right, y1: y(v), y2: y(v), ...dashed }));
  if (showLimit) root.append(s("path", { d: path(limit, x, y, step), ...dashed }));
  root.append(
    s("path", { d: path(points, x, y, step), fill: "none", stroke: "#338ced", "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }),
  );
  const end_ = points.findLast((p) => p[1] != null);
  root.append(s("circle", { cx: x(end_[0]), cy: y(end_[1]), r: 4, fill: "#338ced", stroke: "#16181b", "stroke-width": 2 }));

  // Hover and arrow keys read out one point in time.
  const cross = s("line", { y1: top, y2: H - bottom, stroke: "#a0a7b1", visibility: "hidden" });
  const dot = s("circle", { r: 4, fill: "#338ced", stroke: "#16181b", "stroke-width": 2, visibility: "hidden" });
  root.append(cross, dot);
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.hidden = true;
  let at = points.length - 1;
  const show = (i) => {
    at = Math.max(0, Math.min(points.length - 1, i));
    const [t, v] = points[at];
    cross.setAttribute("x1", x(t));
    cross.setAttribute("x2", x(t));
    cross.setAttribute("visibility", "visible");
    dot.setAttribute("visibility", v == null ? "hidden" : "visible");
    if (v != null) { dot.setAttribute("cx", x(t)); dot.setAttribute("cy", y(v)); }
    const strong = document.createElement("b");
    strong.textContent = v == null ? "no data" : format(v);
    const limitThen = limit.find((p) => p[0] === t);
    tip.replaceChildren(strong, ` at ${clock(t)}${limitThen?.[1] != null ? `, ${panel.limitName} ${format(limitThen[1])}` : ""}`);
    tip.hidden = false;
    const scale = root.clientWidth / width || 1;
    const rightHalf = x(t) > width / 2;
    tip.style.left = rightHalf ? "auto" : `${x(t) * scale + 10}px`;
    tip.style.right = rightHalf ? `${(width - x(t)) * scale + 10}px` : "auto";
    tip.style.bottom = "64px";
  };
  const hide = () => {
    tip.hidden = true;
    cross.setAttribute("visibility", "hidden");
    dot.setAttribute("visibility", "hidden");
  };
  root.addEventListener("pointermove", (e) => {
    const box = root.getBoundingClientRect();
    const t = start + ((((e.clientX - box.left) / box.width) * width - left) / (width - left - right)) * (end - start);
    let best = 0;
    points.forEach((p, i) => { if (Math.abs(p[0] - t) < Math.abs(points[best][0] - t)) best = i; });
    show(best);
  });
  root.addEventListener("pointerleave", hide);
  root.addEventListener("focus", () => root.matches(":focus-visible") && show(at));
  root.addEventListener("blur", hide);
  root.addEventListener("keydown", (e) => {
    if (e.key === "ArrowLeft") show(at - 1);
    else if (e.key === "ArrowRight") show(at + 1);
    else return;
    e.preventDefault();
  });
  figure.append(root, tip);
  return figure;
}

/** The same numbers as text, for anyone who cannot use the lines. */
function valuesTable(keys, data) {
  const rows = new Map();
  for (const key of keys) for (const [t, v] of data[key] || []) rows.set(t, { ...rows.get(t), [key]: v });
  const times = [...rows.keys()].sort((a, b) => b - a);
  const every = Math.ceil(times.length / 40) || 1;
  const table = document.createElement("table");
  const line = (cells, tag) => {
    const tr = document.createElement("tr");
    cells.forEach((text, i) => {
      const cell = document.createElement(tag);
      if (i) cell.className = "r";
      cell.textContent = text;
      tr.append(cell);
    });
    return tr;
  };
  table.append(line(["Time (UTC)", ...keys.map((k) => PANELS[k].title)], "th"));
  times.filter((_, i) => i % every === 0).forEach((t) => {
    const row = rows.get(t);
    table.append(line([clock(t), ...keys.map((k) => (row[k] == null ? "-" : FORMAT[PANELS[k].unit](row[k])))], "td"));
  });
  return table;
}
