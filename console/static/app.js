"use strict";
// Text from the cluster (logs, commit messages, model output) is untrusted.
// It only ever becomes text nodes: nothing here builds HTML from strings.

const $ = (q, root = document) => root.querySelector(q);

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "style") el.style.cssText = v; // the page's policy blocks style attributes
    else if (k === "value" || k === "disabled" || k === "open" || k === "selected") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(Infinity).filter((k) => k != null && k !== false));
  return el;
}

async function api(path, body) {
  const options = body && {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Heimdall-Console": "1" },
    body: JSON.stringify(body),
  };
  let reply;
  try {
    reply = await fetch(path, options);
  } catch {
    throw new Error("The console server does not answer. Is `make console` still running?");
  }
  const data = await reply.json().catch(() => null);
  if (!reply.ok) {
    const detail = data?.detail;
    throw new Error(Array.isArray(detail) ? detail.map((d) => d.msg).join("; ") : detail || `HTTP ${reply.status}`);
  }
  return data;
}

/** Rebuild `el` only when its data changed, so reading, scrolling and focus
 *  survive the five-second refresh. */
function patch(el, data, build) {
  const key = JSON.stringify(data);
  if (el.dataset.ready && el.patchKey === key) return;
  const open = [...el.querySelectorAll("details[open][data-k]")].map((d) => d.dataset.k);
  const focused = el.contains(document.activeElement) ? document.activeElement.dataset.f : null;
  el.patchKey = key;
  el.dataset.ready = "1";
  el.replaceChildren(...[build()].flat(Infinity).filter(Boolean));
  for (const d of el.querySelectorAll("details[data-k]")) if (open.includes(d.dataset.k)) d.open = true;
  if (focused) el.querySelector(`[data-f="${CSS.escape(focused)}"]`)?.focus();
}

// ---------------------------------------------------------------- words

const time = (iso) => new Date(iso).toISOString().slice(11, 19);
const day = (iso) => new Date(iso).toISOString().slice(0, 10);
const when = (iso) => (day(iso) === day(Date.now()) ? time(iso) : `${day(iso)} ${time(iso)}`);
const words = (x) => String(x ?? "").replaceAll("_", " ");
const sentence = (x) => words(x).replace(/^./, (c) => c.toUpperCase());
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

const FINISHED = ["resolved", "escalated", "failed"];
/** Nobody is working on it any more. A person may still be, after Heimdall stopped. */
const closed = (x) => FINISHED.includes(x.state) && !(x.state === "escalated" && x.owner);
const STATE_LOOK = {
  awaiting_approval: ["warning", "Needs your decision"],
  escalated: ["serious", "Handed to a human"],
  failed: ["critical", "Failed"],
  resolved: ["good", "Resolved"],
  mitigated: ["good", "Mitigated"],
  rolled_back: ["warning", "Rolled back"],
};

function icon(kind) {
  const color = { good: "#0aac23", warning: "#fbb315", serious: "#f18a59", critical: "#dc3c3d", busy: "#338ced" }[kind] || "#a0a7b1";
  const shape = {
    good: s("path", { d: "M3 7.5l3 3 5-6.5", fill: "none", stroke: color, "stroke-width": 2 }),
    warning: s("path", { d: "M7 1.5l6 11H1z", fill: color }),
    serious: s("path", { d: "M7 1l6 6-6 6-6-6z", fill: color }),
    critical: s("path", { d: "M4.5 1h5L13 4.5v5L9.5 13h-5L1 9.5v-5z", fill: color }),
  }[kind] || s("circle", { cx: 7, cy: 7, r: 4, fill: color });
  return s("svg", { width: 14, height: 14, viewBox: "0 0 14 14", "aria-hidden": "true" }, shape);
}
const state = (kind, ...text) => h("span", { class: "state" }, icon(kind), h("span", {}, text));
const incidentState = (x) => state(...(STATE_LOOK[x] || ["busy", sentence(x)]));

function describe(p) {
  const limits = Object.entries(p.limits || {}).map(([k, v]) => `${k} limit to ${v}`).join(" and ");
  return {
    patch_resources: `Set ${p.name}'s ${limits}`,
    scale_deployment: `Scale ${p.name} to ${plural(p.replicas, "replica")}`,
    rollback_deployment: `Roll ${p.name} back to revision ${p.to_revision}`,
    restart_deployment: `Restart ${p.name}`,
    open_pr: `Open a pull request${p.name ? ` for ${p.name}` : ""}`,
    escalate: "Hand over to a human",
    none: "Do nothing",
  }[p.type] || sentence(p.type);
}

const notice = (kind, ...text) => h("div", { class: "notice" }, icon(kind), h("p", {}, text));
const external = (tool, path, text) =>
  h("a", { href: `/open/${tool}?path=${encodeURIComponent(path)}`, target: "_blank", rel: "noopener" }, text);
const commitLink = (sha) => external("gitea", `/heimdall/gitops/commit/${sha}`, String(sha).slice(0, 10));

/** Grafana's query page, on one service's series. */
function grafana(expr, text, datasource = "prometheus") {
  // By id or by name; Grafana drops a query that names its source by name.
  const pane = {
    datasource, range: { from: "now-1h", to: "now" },
    queries: [{ refId: "A", expr }],
  };
  return external("grafana", `/explore?schemaVersion=1&orgId=1&panes=${encodeURIComponent(JSON.stringify({ a: pane }))}`, text);
}

// --------------------------------------------------------------- dialogs

function dialog(title, body, buttons) {
  const box = $("#dialog");
  box.replaceChildren(
    h("div", { class: "body" }, h("h2", { id: "dialog-title" }, title), body, h("div", { class: "row" }, buttons)),
  );
  box.showModal();
  return box;
}
const closeButton = (text = "Close") => h("button", { type: "button", onclick: () => $("#dialog").close() }, text);

/** Ask, then run `action`. A failure is shown in the dialog, which stays open. */
function confirmThen(title, text, label, action) {
  const error = h("div", { role: "alert" });
  const go = h("button", {
    type: "button", class: "primary",
    onclick: async () => {
      go.disabled = true;
      go.textContent = "Working…";
      try {
        await action();
        $("#dialog").close();
      } catch (e) {
        error.replaceChildren(notice("critical", e.message));
        go.textContent = label;
        go.disabled = false;
      }
    },
  }, label);
  dialog(title, [text, error], [closeButton("Cancel"), go]);
}

/** `stay`: it is about something that waits for the reader, so it does not leave by itself. */
function toast(text, href, label, stay = false) {
  const el = h("div", { class: "toast" },
    h("p", {}, text, href && [" ", h("a", { href, onclick: () => el.remove() }, label)]),
    h("button", { type: "button", class: "link", "aria-label": "Dismiss", onclick: () => el.remove() }, "Dismiss"));
  $("#toasts").append(el);
  while ($("#toasts").children.length > 4) $("#toasts").firstChild.remove();
  if (!stay) setTimeout(() => el.remove(), 20000);
}

// ----------------------------------------------------------------- shell

const PAGES = [
  ["incidents", "Incidents"], ["services", "Services"], ["logs", "Logs"],
  ["webhooks", "Webhooks"], ["simulations", "Simulations"], ["settings", "Settings"],
];
let S = null; // the latest /api/state
const route = () => {
  const [page, ...rest] = location.hash.replace(/^#\/?/, "").split("/");
  return { page: PAGES.some(([p]) => p === page) ? page : "incidents", arg: rest.join("/") };
};
const seen = {
  get: () => Number(localStorage.getItem("webhooks-seen") || 0),
  set: (id) => localStorage.setItem("webhooks-seen", String(id)),
};

function shell() {
  const { page } = route();
  const waiting = S?.heimdall?.approvals.length || 0;
  const fresh = (S?.heimdall?.webhooks || []).filter((w) => w.id > seen.get()).length;
  patch($("#nav"), [page, waiting, fresh], () => PAGES.map(([id, name]) =>
    h("a", { href: `#/${id}`, "aria-current": id === page && "page", "data-f": id }, name,
      id === "incidents" && waiting > 0 && h("span", { class: "count urgent", title: "waiting for your decision" }, String(waiting)),
      id === "webhooks" && fresh > 0 && h("span", { class: "count", title: "new since you last looked" }, String(fresh)))));
  document.title = waiting ? `(${waiting}) Decision needed: Heimdall` : "Heimdall";

  const H = S?.heimdall, A = S?.argo;
  const firing = S?.alerts?.filter((a) => a.state === "firing").length;
  patch($("#status"), [S?.reachable, H?.mode, H?.frozen, A?.sync, A?.health, firing], () => {
    if (!S) return [];
    if (!S.reachable) return state("critical", "Cluster not reachable");
    return [
      H ? state(H.mode === "live" ? "warning" : "", `${{ dry_run: "Dry run", live: "Live", observe: "Observe only" }[H.mode] || H.mode}`) : state("critical", "Heimdall not reachable"),
      H?.frozen && state("critical", "Actions frozen"),
      firing != null && state(firing ? "critical" : "good", firing ? `${plural(firing, "alert")} firing` : "No alerts firing"),
      A && state(A.sync === "Synced" && A.health === "Healthy" ? "good" : "warning", `Argo CD: ${A.sync}, ${A.health}`),
    ];
  });
}

const OFFLINE = [
  "docker start heimdall-registry heimdall-control-plane heimdall-worker heimdall-worker2",
  "kind export kubeconfig --name heimdall",
  "make reset && make up",
].join("\n");

/** What to show in place of `part` when it could not be read. */
function missing(part, what) {
  if (S.reachable) return notice("critical", `${what} could not be read: ${S.errors[part]}`);
  return h("div", { class: "panel" }, h("div", { class: "body stack" },
    h("h2", {}, "The cluster is not running"),
    h("p", { class: "muted" }, "Live data and approvals come back when it is. Past simulation runs are still available. To start it:"),
    h("pre", {}, OFFLINE),
    h("p", { class: "muted" }, `kubectl said: ${S.errors[part]}`)));
}

// ------------------------------------------------------------- incidents

const detail = { id: null, data: null, error: null, metrics: null, metricsError: null, service: null, metricsAt: 0 };

const FOCUS = {
  patch_resources: ["memory", "errors", "restarts", "p95"],
  scale_deployment: ["ready", "errors", "p95", "requests"],
  rollback_deployment: ["errors", "p95", "restarts", "ready"],
  restart_deployment: ["restarts", "errors", "p95", "memory"],
};
const BYTES = { Ki: 2 ** 10, Mi: 2 ** 20, Gi: 2 ** 30, k: 1e3, M: 1e6, G: 1e9 };
const quantity = (q) => {
  const [, n, unit] = String(q).match(/^([\d.]+)([A-Za-z]*)$/) || [];
  return n && (unit === "m" ? n / 1000 : n * (BYTES[unit] || 1));
};

const events = (type) => (detail.data?.events || []).filter((e) => e.type === type);

/** What the open incident is about: the change Heimdall wants, if any. */
function subject() {
  const approval = S.heimdall?.approvals.find((a) => a.incident_id === detail.id);
  const plan = events("proposal").at(-1)?.payload.proposals || [];
  const proposal = approval?.proposal || plan.find((p) => p.name) || null;
  const cause = events("diagnosis").at(-1)?.payload.diagnosis.root_causes[0];
  const services = [...new Set([proposal?.name, cause?.affected_resource?.name, ...(detail.data?.services || [])].filter(Boolean))]
    .filter((n) => n in (S.dependencies || {}));
  let panels = FOCUS[proposal?.type] || ["errors", "p95", "restarts", "memory"];
  if (proposal?.limits?.cpu && !proposal.limits.memory) panels = ["cpu", ...panels.filter((p) => p !== "memory")];
  return { approval, proposal, services, panels };
}

async function loadIncident(id) {
  if (detail.id !== id) Object.assign(detail, { id, data: null, error: null, metrics: null, metricsError: null, service: null, metricsAt: 0 });
  const row = S.heimdall.incidents.find((i) => i.id === id);
  const settled = detail.data && closed(detail.data) && detail.data.updated_at === row?.updated_at;
  if (!settled) {
    try {
      const data = await api(`/api/incidents/${id}`);
      if (detail.id !== id) return;
      Object.assign(detail, { data, error: null });
    } catch (e) {
      detail.error = e.message;
    }
  }
  if (detail.data) await loadIncidentMetrics(settled);
}

async function loadIncidentMetrics(settled) {
  const { services } = subject();
  detail.service ??= services[0];
  if (!detail.service) return;
  if (detail.metricsAt && (settled || Date.now() - detail.metricsAt < 15000)) return;
  const { id, service } = detail;
  const open = Date.parse(detail.data.opened_at) / 1000;
  const last = closed(detail.data) ? Date.parse(detail.data.updated_at) / 1000 + 600 : Infinity;
  const start = open - 900, end = Math.min(Date.now() / 1000, last);
  try {
    const data = await api(`/api/metrics?service=${service}&start=${start}&end=${end}`);
    if (detail.id !== id || detail.service !== service) return;
    Object.assign(detail, { metrics: { data, start, end }, metricsError: null, metricsAt: Date.now() });
  } catch (e) {
    Object.assign(detail, { metricsError: e.message, metricsAt: Date.now() });
  }
}

const VIEWS = {};

VIEWS.incidents = {
  build: () => [h("div", { class: "ops" },
    h("section", { class: "panel incidents", id: "list", "aria-label": "Incidents" }),
    h("div", { class: "stack", id: "detail" },
      h("div", { id: "title" }), h("section", { class: "panel", id: "steps", hidden: true, "aria-label": "Progress" }),
      h("section", { class: "panel", id: "handover", hidden: true, "aria-label": "Handover" }),
      h("section", { class: "panel", id: "decision", hidden: true, "aria-label": "Fix and metrics" }),
      h("section", { class: "panel", id: "diagnosis", hidden: true, "aria-label": "Diagnosis" }),
      h("section", { class: "panel", id: "plan", hidden: true, "aria-label": "Plan" }),
      h("section", { class: "panel", id: "timeline", hidden: true, "aria-label": "Timeline" })))],

  async update(arg) {
    const H = S.heimdall;
    const list = [...(H?.incidents || [])].reverse();
    // With nothing chosen, open what needs a decision, else the newest.
    const id = arg || H?.approvals[0]?.incident_id || list[0]?.id;
    patch($("#list"), [H && list.map((i) => [i.id, i.state, i.owner]), id], () => {
      if (!list.length) return h("p", { class: "empty", style: "padding:16px" }, H ? "No incidents yet." : "No data.");
      return h("ul", {}, list.map((i) => h("li", {},
        h("a", { href: `#/incidents/${i.id}`, "aria-current": i.id === id && "true", "data-f": i.id },
          h("span", {}, i.services.join(", ") || "cluster"),
          incidentState(i.state),
          h("small", {}, h("span", { class: "num" }, when(i.opened_at)), i.owner && i.state === "escalated" && h("span", {}, `${i.owner.by} has it`), i.flapping && h("span", {}, "flapping"))))));
    });
    if (!H) return patch($("#title"), S.errors.heimdall, () => missing("heimdall", "Heimdall"));
    if (!id) return patch($("#title"), "none", () => h("p", { class: "empty" },
      "Nothing has gone wrong yet. Alerts open incidents here; a simulation can raise one."));
    if (detail.id !== id) for (const part of ["steps", "handover", "decision", "diagnosis", "plan", "timeline"]) $(`#${part}`).hidden = true;
    await loadIncident(id);
    if (route().page !== "incidents" || detail.id !== id) return;
    drawIncident();
  },
};

function drawIncident() {
  const D = detail.data;
  if (!D) return patch($("#title"), [detail.id, detail.error], () =>
    detail.error ? notice("critical", `This incident could not be read: ${detail.error}`) : h("p", { class: "empty" }, "Loading…"));
  const from = Math.floor(Date.parse(D.opened_at) / 1000);
  patch($("#title"), [D.id, D.state, D.services, detail.error], () => h("div", { class: "stack" },
    h("div", { class: "row", style: "justify-content:space-between" },
      h("div", {}, h("h1", {}, D.services.join(", ") || "Cluster"),
        h("p", { class: "muted" }, `${D.id}, opened ${when(D.opened_at)} UTC`)),
      h("div", { class: "row" }, incidentState(D.state),
        h("a", { href: `/incidents/${D.id}/postmortem`, target: "_blank", rel: "noopener" }, "Report"),
        external("argocd", "/applications/argocd/boutique", "Argo CD"),
        external("gitea", "/heimdall/gitops/commits/branch/main", "Commits"),
        external("alertmanager", "/#/alerts?filter=%7Bheimdall%3D%22true%22%7D", "Alertmanager"))),
    detail.error && notice("warning", `Showing the last data read. Refresh failed: ${detail.error}`)));
  drawSteps(D);
  drawHandover(D);
  drawDecision(D, from);
  drawDiagnosis();
  drawPlan();
  drawTimeline(D);
}

function drawSteps(D) {
  const reached = (to) => events("state_transition").find((e) => e.payload.to === to)?.at;
  const ran = events("action_executed").find((e) => ["executed", "dry_run", "pr_opened"].includes(e.payload.status));
  const policy = events("policy_decision").at(-1);
  const answer = events("approval").at(-1);
  const waiting = D.state === "awaiting_approval";
  const asked = events("policy_decision").some((e) => e.payload.decision === "require_approval");
  const steps = [
    ["Alert", D.opened_at],
    ["Investigation", reached("investigating")],
    ["Diagnosis", events("diagnosis").at(-1)?.at],
    ["Plan", events("proposal").at(-1)?.at],
    ["Policy", policy?.at, policy && { allow: "allowed", deny: "denied", require_approval: "asks you" }[policy.payload.decision]],
    ["Your decision", answer?.at, answer ? (answer.payload.expired ? "expired" : answer.payload.approved ? "approved" : "denied") : asked ? null : "not needed"],
    [ran?.payload.dry_run ? "Dry run" : "Execution", ran?.at],
    ["Verification", events("verification").at(-1)?.at],
    [STATE_LOOK[D.state] && !waiting ? STATE_LOOK[D.state][1] : "Outcome", FINISHED.includes(D.state) || D.state === "mitigated" ? reached(D.state) : null],
  ];
  const now = { open: 0, investigating: 1, diagnosed: 2, planning: 3, awaiting_approval: 5, executing: 6, verifying: 7 }[D.state];
  $("#steps").hidden = false;
  patch($("#steps"), [steps, now], () => h("ol", { class: "steps" }, steps.map(([name, at, note], i) =>
    h("li", { class: i === now ? "now" : at ? "done" : "", "aria-current": i === now && "step" }, name,
      h("time", { class: "num" }, [at && time(at), note].filter(Boolean).join(", ") || "\u00a0")))));
}

function drawHandover(D) {
  const box = $("#handover");
  const end = events("state_transition").at(-1)?.payload;
  const byHand = D.state === "resolved" && end?.by;
  box.hidden = D.state !== "escalated" && !byHand;
  if (box.hidden) return;
  const { owner } = D, frozen = S.heimdall.frozen;
  const rehearsed = events("action_executed").some((e) => e.payload.status === "dry_run");
  patch(box, [D.id, D.state, owner, frozen, end, rehearsed], () => byHand
    ? [h("header", {}, h("h2", {}, `Resolved by ${end.by}`)), h("div", { class: "body" }, h("p", { class: "note" }, end.reason))]
    : [h("header", {}, h("h2", {}, owner ? `${owner.by} has this incident` : "This incident needs a person"),
         owner && h("span", { class: "muted" }, `since ${when(owner.at)} UTC`)),
       h("div", { class: "body stack" },
         rehearsed && notice("warning", "The fix below was only rehearsed. Heimdall is in dry run, so nothing in the cluster changed and the problem may still be there."),
         h("p", {}, !owner ? "Heimdall has stopped working on it, and nobody has taken it yet."
           : frozen ? "Heimdall is frozen meanwhile: it investigates new alerts but changes nothing."
           : "Actions were unfrozen in Settings, so Heimdall may change things while this is open."),
         h("dl", { class: "facts" }, h("dt", {}, "Why it stopped"), h("dd", {}, end?.reason)),
         h("div", { class: "row" },
           !owner && h("button", { type: "button", class: "primary", "data-f": "take", onclick: () => takeOver(D) }, "Take over"),
           h("button", { type: "button", class: owner && "primary", "data-f": "resolve", onclick: () => markResolved(D) }, "Mark resolved")))]);
}

const nameField = () => h("input", { required: true, maxlength: 60, autocomplete: "name", value: localStorage.getItem("name") || "" });
/** The trimmed text of a field; the message is what the dialog shows. */
function filled(input, message) {
  const text = input.value.trim();
  if (!text) { input.focus(); throw new Error(message); }
  return text;
}

function takeOver(D) {
  const name = nameField();
  confirmThen("Take over this incident?",
    h("div", { class: "stack" },
      h("p", { class: "muted" }, "Your name goes on the incident, and Heimdall is frozen: it will change nothing, on any incident, until you mark this one resolved."),
      h("label", { class: "field" }, "Your name", name)),
    "Take over", async () => {
      const by = filled(name, "Write your name, so others know who has it.");
      await api(`/api/incidents/${D.id}/take`, { by });
      localStorage.setItem("name", by);
      await refresh(true);
    });
}

function markResolved(D) {
  const name = nameField(), note = h("textarea", { required: true, maxlength: 1000, rows: 4 });
  confirmThen("Mark this incident resolved?",
    h("div", { class: "stack" },
      h("p", { class: "muted" }, "This goes into the report, and Heimdall reads it when something similar happens. It cannot be changed afterwards."),
      h("label", { class: "field" }, "Your name", name),
      h("label", { class: "field" }, "What was wrong, and what did you do?", note)),
    "Mark resolved", async () => {
      const by = filled(name, "Write your name.");
      await api(`/api/incidents/${D.id}/resolve`, { by, note: filled(note, "Write what you did, even if it was nothing.") });
      localStorage.setItem("name", by);
      await refresh(true);
      toast(S.heimdall?.frozen ? "Resolved. Heimdall is still frozen." : "Resolved. Heimdall may act again.");
    });
}

function drawDecision(D, opened) {
  const { approval, proposal, services, panels } = subject();
  const box = $("#decision");
  box.hidden = !services.length;
  box.classList.toggle("decision", Boolean(approval));
  if (box.hidden) return;
  if (!box.dataset.built) {
    box.dataset.built = "1";
    box.append(h("header", { id: "ask" }), h("div", { class: "body stack" }, h("div", { id: "pick" }), h("div", { id: "charts" }), h("div", { id: "why" })), h("footer", { id: "answer" }));
  }
  const H = S.heimdall;
  const policy = events("policy_decision").findLast((e) => e.payload.decision === "require_approval");

  patch($("#ask"), [approval?.id, D.state], () => approval
    ? [h("div", {}, h("p", { class: "action" }, describe(approval.proposal)), h("code", { class: "muted" }, approval.action)),
       h("p", {}, "Expires in ", h("b", { class: "num", "data-expires": approval.expires_at }))]
    : h("h2", {}, "Metrics around this incident"));
  tick();

  patch($("#why"), [approval?.id, policy?.payload.reasons], () => approval && h("dl", { class: "facts" },
    h("dt", {}, "Why it needs you"), h("dd", {}, sentence((policy?.payload.reasons || []).join("; ") || "the policy asks for a human")),
    h("dt", {}, "Why Heimdall wants it"), h("dd", {}, approval.proposal.justification),
    h("dt", {}, "Expected effect"), h("dd", {}, approval.proposal.expected_effect),
    h("dt", {}, "Checked afterwards"), h("dd", {}, approval.checks.join("; "))));

  patch($("#pick"), [services, detail.service], () => h("div", { class: "row" },
    h("label", { class: "row" }, h("span", { class: "muted" }, "Service"),
      h("select", { "data-f": "service", onchange: async (e) => {
        Object.assign(detail, { service: e.target.value, metricsAt: 0 });
        $("#charts").classList.add("stale");
        await loadIncidentMetrics(false);
        drawIncident();
      } }, services.map((n) => h("option", { value: n, selected: n === detail.service }, n)))),
    h("a", { href: `#/services/${detail.service}` }, "All metrics"),
    h("a", { href: `#/logs/${detail.service}` }, "Logs"),
    grafana(`{__name__=~"heimdall:service_.*",service="${detail.service}"}`, "Open in Grafana")));

  const marks = [[1, opened]];
  const asked = events("proposal").at(-1)?.at;
  if (asked) marks.push([2, Date.parse(asked) / 1000]);
  const answered = events("approval").at(-1)?.at;
  if (answered) marks.push([3, Date.parse(answered) / 1000]);
  const charts = $("#charts");
  // Do not pull a chart away from under the pointer.
  if (!charts.dataset.ready || charts.classList.contains("stale") || !charts.matches(":hover")) {
    charts.classList.remove("stale");
    patch(charts, [detail.id, detail.service, detail.metricsAt, detail.metricsError, panels, marks.length, innerWidth], () => {
      if (detail.metricsError) return notice("critical", `Metrics could not be read, so there is nothing to judge this fix by: ${detail.metricsError}`);
      if (!detail.metrics) return h("p", { class: "empty" }, "Reading metrics…");
      const onTarget = proposal && proposal.name === detail.service;
      const wanted = (kind) => (onTarget && proposal.limits?.[kind] ? [["after the fix", quantity(proposal.limits[kind])]] : []);
      return [
        chartGrid(charts, panels, detail.metrics, marks, { memory: wanted("memory"), cpu: wanted("cpu") }),
        h("p", { class: "muted", style: "margin-top:10px" }, "1 first alert", asked && ", 2 fix proposed", answered && ", 3 decision", ". Times are UTC."),
      ];
    });
  }

  const answer = $("#answer");
  answer.hidden = !approval;
  patch(answer, [approval?.id, H.mode, H.frozen], () => approval && [
    h("p", {}, H.frozen ? "Actions are frozen: an approved fix will be refused until you unfreeze them in Settings."
      : H.mode === "live" ? "Live mode: approving changes the cluster. Heimdall then checks the service and undoes the change if it did not help."
      : "Dry run: approving sends the change to the API server as a rehearsal. Nothing in the cluster changes."),
    h("div", { class: "row" },
      h("button", { type: "button", "data-f": "deny", onclick: () => decide(approval, "reject") }, "Deny"),
      h("button", { type: "button", class: "primary", "data-f": "approve", onclick: () => decide(approval, "approve") }, "Approve")),
  ]);
}

function decide(approval, decision) {
  const yes = decision === "approve";
  confirmThen(
    yes ? "Approve this fix?" : "Deny this fix?",
    [h("p", { class: "action" }, describe(approval.proposal)),
     h("p", { class: "muted" }, !yes ? "Heimdall stops here and hands the incident to a human. This cannot be taken back."
       : S.heimdall.mode === "live" ? "The change is applied to the running cluster now."
       : "Heimdall is in dry run, so this is a rehearsal: nothing in the cluster changes.")],
    yes ? "Approve" : "Deny",
    async () => {
      await api(`/api/approvals/${approval.id}`, { decision });
      toast(yes ? "Approved. Heimdall is carrying on with the plan." : "Denied.");
      await refresh(true);
    },
  );
}

function chartGrid(box, keys, { data, start, end }, marks = [], extra = {}) {
  // The same columns the stylesheet makes, so a chart is drawn at its real size.
  const style = getComputedStyle(box);
  const inner = box.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  const columns = Math.min(keys.length, Math.max(1, Math.floor((inner + 24) / (230 + 24))));
  const width = Math.floor((inner + 24) / columns - 24);
  return [
    h("div", { class: "charts" }, keys.map((k) => chart(k, data, { start, end, marks, extra: extra[k], width }))),
    h("details", { "data-k": "values", style: "margin-top:14px" }, h("summary", {}, "Show as a table"), h("div", { class: "scroll" }, valuesTable(keys, data))),
  ];
}

function showEvidence(callId) {
  const result = events("tool_result").find((e) => e.payload.call_id === callId);
  const call = events("tool_call").find((e) => e.payload.call_id === callId);
  if (!result) return;
  dialog(`${callId}: ${result.payload.tool}`,
    [h("code", { class: "muted" }, JSON.stringify(call?.payload.arguments || {})), h("pre", {}, result.payload.output)], closeButton());
}

function drawDiagnosis() {
  const payload = events("diagnosis").at(-1)?.payload;
  const box = $("#diagnosis");
  box.hidden = !payload;
  if (!payload) return;
  const { root_causes: causes, ruled_out: ruledOut } = payload.diagnosis;
  patch(box, payload, () => [
    h("header", {}, h("h2", {}, "Diagnosis"),
      h("span", { class: "muted" }, `${plural(payload.tool_calls ?? 0, "tool call")}, ${plural(payload.llm_calls ?? 0, "model reply", "model replies")}, ${Math.round(payload.seconds ?? 0)} s`)),
    h("div", { class: "body" }, causes.map((c) => h("div", { class: "cause" },
      h("h3", {}, sentence(c.category), c.affected_resource && ` on ${c.affected_resource.name}`,
        h("span", { class: "muted", style: "font-weight:400" }, `, ${Math.round(c.confidence * 100)}% confident`)),
      h("p", { style: "margin-top:4px" }, c.summary),
      c.evidence.length > 0 && h("ul", { class: "evidence" }, c.evidence.map((e) => h("li", {},
        h("p", {}, e.observation, " ", h("button", { type: "button", class: "link", onclick: () => showEvidence(e.tool_call_id) }, `Source ${e.tool_call_id}`)),
        h("pre", {}, e.quote)))))),
      ruledOut.length > 0 && h("details", { "data-k": "ruled", style: "margin-top:16px" }, h("summary", {}, `Ruled out (${ruledOut.length})`),
        h("ul", { class: "evidence" }, ruledOut.map((r) => h("li", {}, h("p", {}, r.hypothesis), h("p", { class: "muted" }, r.reason)))))),
  ]);
}

function drawPlan() {
  const plan = events("proposal").at(-1)?.payload;
  const box = $("#plan");
  box.hidden = !plan;
  if (!plan) return;
  const same = (a, b) => a.type === b.type && a.name === b.name;
  const rows = plan.proposals.map((p) => ({
    p,
    policy: events("policy_decision").findLast((e) => same(e.payload.proposal, p))?.payload,
    outcome: events("action_executed").findLast((e) => same(e.payload.proposal, p))?.payload,
  }));
  const dropped = plan.dropped || [];
  patch(box, [rows, dropped, plan.reason], () => [
    h("header", {}, h("h2", {}, "Plan"), plan.forced && h("span", { class: "muted" }, "forced by the simulation")),
    rows.length ? h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, ["Action", "Policy", "Outcome"].map((t) => h("th", {}, t)))),
      h("tbody", {}, rows.map(({ p, policy, outcome }) => h("tr", {},
        h("td", {}, describe(p), p.summary && h("p", { class: "muted" }, p.summary)),
        h("td", {}, policy ? [state({ allow: "good", deny: "critical", require_approval: "warning" }[policy.decision], sentence(policy.decision)),
          h("p", { class: "muted" }, policy.reasons.join("; "))] : h("span", { class: "muted" }, "Not reached")),
        h("td", {}, outcome ? [sentence(outcome.status), h("p", { class: "muted" }, outcome.detail)] : h("span", { class: "muted" }, "Not reached"))))))) 
      : h("p", { class: "body muted" }, plan.reason || "No action proposed."),
    dropped.length > 0 && h("div", { class: "body" }, h("details", { "data-k": "dropped" }, h("summary", {}, `Dropped before the policy check (${dropped.length})`),
      h("ul", { class: "evidence" }, dropped.map((d) => h("li", {}, describe(d.proposal), h("p", { class: "muted" }, d.reason)))))),
  ]);
}

const AGENT_STEPS = ["tool_call", "tool_result", "llm_call"];
function line(e) {
  const p = e.payload;
  switch (e.type) {
    case "alert_received": return `${p.alertname} ${p.status}${p.labels?.service ? ` on ${p.labels.service}` : ""}`;
    case "state_transition": return `${p.from ? sentence(p.from) : "New"} to ${words(p.to)}${p.by ? ` by ${p.by}` : ""}: ${p.reason}`;
    case "taken_over": return `${p.by} took over`;
    case "freeze": return p.frozen ? "Heimdall frozen" : "Heimdall unfrozen";
    case "tool_call": return `${p.tool} ${JSON.stringify(p.arguments)}`;
    case "tool_result": return `${p.call_id} ${p.tool}: ${p.ok ? `${p.output.length} characters` : "failed"}${p.flagged_lines ? `, ${p.flagged_lines} lines look like instructions` : ""}`;
    case "llm_call": return `${p.model}: ${p.prompt_tokens} tokens in, ${p.completion_tokens} out, ${Math.round(p.latency_seconds)} s`;
    case "diagnosis": return p.diagnosis.root_causes.map((c) => `${sentence(c.category)} (${Math.round(c.confidence * 100)}%)`).join(", ");
    case "diagnosis_rejected": return p.problems.join("; ");
    case "proposal": return p.proposals.map(describe).join("; ") || p.reason || "Nothing";
    case "policy_decision": return `${describe(p.proposal)}: ${words(p.decision)}${p.reasons.length ? ` (${p.reasons.join("; ")})` : ""}`;
    case "approval": return p.expired ? "Expired without an answer" : `${p.approved ? "Approved" : "Denied"}: ${p.action}`;
    case "action_executed": return `${describe(p.proposal)}: ${words(p.status)} (${p.detail})`;
    case "verification": return `${p.action}: ${p.recovered ? "recovered" : "did not recover"} after ${Math.round(p.seconds)} s`;
    case "rollback": return `${describe(p.proposal)}: ${words(p.status)} (${p.detail})`;
    default: return JSON.stringify(p);
  }
}

let showAgentSteps = false;
function drawTimeline(D) {
  const rows = D.events.filter((e) => showAgentSteps || !AGENT_STEPS.includes(e.type));
  $("#timeline").hidden = false;
  patch($("#timeline"), [D.id, D.events.length, showAgentSteps], () => [
    h("header", {}, h("h2", {}, "Timeline"),
      h("label", { class: "row muted" }, h("input", { type: "checkbox", style: "min-height:0", "data-f": "agent", ...(showAgentSteps && { checked: true }),
        onchange: (e) => { showAgentSteps = e.target.checked; drawTimeline(D); } }), "Show every tool and model call")),
    h("div", { class: "scroll" }, h("table", { class: "timeline" }, h("tbody", {}, rows.map((e) => h("tr", {},
      h("td", { class: "when", title: `audit event ${e.seq}` }, time(e.at)),
      h("td", { class: "muted", style: "white-space:nowrap" }, sentence(e.type)),
      h("td", {}, h("details", { "data-k": String(e.seq) }, h("summary", { style: "color:var(--text)" }, line(e)),
        h("pre", {}, JSON.stringify(e.payload, null, 2)))))))))]);
}

// -------------------------------------------------------------- services

const range = { service: null, minutes: 60, data: null, error: null, at: 0 };
const health = (name) => {
  const firing = (S.alerts || []).filter((a) => a.service === name && a.state === "firing");
  const m = S.services?.[name];
  if (firing.length) return [firing.some((a) => a.severity === "critical") ? "critical" : "warning", firing.map((a) => a.alertname).join(", ")];
  if (m && m.ready != null && m.ready < m.replicas) return ["warning", "Not all replicas ready"];
  // Over the threshold, but not yet for as long as the rule asks.
  const pending = (S.alerts || []).filter((a) => a.service === name && a.state === "pending");
  if (pending.length) return ["warning", `${pending.map((a) => a.alertname).join(", ")} pending`];
  return m ? ["good", "Healthy"] : ["", "No data"];
};

VIEWS.services = {
  build: () => [h("div", { class: "stack" }, h("div", { id: "service-error" }),
    h("section", { class: "panel", id: "map", "aria-label": "Service map" }), h("section", { class: "panel", id: "service", hidden: true }),
    h("section", { class: "panel", id: "services", "aria-label": "Services" }))],

  async update(arg) {
    patch($("#service-error"), S.errors.services || "", () => (S.services ? [] : missing("services", "Metrics")));
    $("#map").hidden = $("#services").hidden = !S.services;
    if (!S.services) return;
    const names = Object.keys(S.dependencies).filter((n) => n !== "loadgenerator");
    const looks = names.map((n) => [n, ...health(n)]);
    patch($("#map"), [looks, arg], () => [h("header", {}, h("h2", {}, "Service map"), h("span", { class: "muted" }, "An arrow points to what a service depends on")),
      h("div", { class: "body scroll" }, serviceMap(names, arg))]);
    const f = (v, unit) => (v == null ? "-" : FORMAT[unit](v));
    const of = (v, limit, unit) => (v == null ? "-" : `${f(v, unit)}${limit != null ? ` of ${f(limit, unit)}` : ""}`);
    patch($("#services"), [S.services, looks, arg], () => h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Service"), h("th", {}, "State"),
        ["Errors", "p95", "Requests", "Memory", "CPU", "Restarts", "Ready"].map((t) => h("th", { class: "r" }, t)))),
      h("tbody", {}, looks.map(([n, kind, text]) => {
        const m = S.services[n] || {};
        return h("tr", { class: n === arg && "on" }, h("td", {}, h("a", { href: `#/services/${n}`, "data-f": n }, n)), h("td", {}, state(kind, text)),
          [f(m.errors, "percent"), f(m.p95, "ms"), f(m.requests, "rate"), m.memory_limit && otherPod(m.memory, m.memory_limit) ? `${f(m.memory, "bytes")}, limit ${f(m.memory_limit, "bytes")} on another pod` : of(m.memory, m.memory_limit, "bytes"), of(m.cpu, m.cpu_limit, "cpu"),
           f(m.restarts, "count"), of(m.ready, m.replicas, "count")].map((v) => h("td", { class: "r" }, v)));
      })))));
    if (names.includes(arg)) await serviceDetail(arg);
    else $("#service").hidden = true;
  },
};

async function serviceDetail(name) {
  const box = $("#service");
  box.hidden = false;
  if (range.service !== name) Object.assign(range, { service: name, data: null, error: null, at: 0 });
  const keys = Object.keys(PANELS);
  const draw = () => {
    if (box.dataset.ready && box.matches(":hover") && range.data && !box.classList.contains("stale") && box.dataset.name === name) return;
    box.dataset.name = name;
    box.classList.remove("stale");
    patch(box, [name, range.minutes, range.at, range.error, innerWidth], () => [
      h("header", {}, h("h2", {}, name), h("div", { class: "row" },
        h("label", { class: "row" }, h("span", { class: "muted" }, "Period"), h("select", { "data-f": "period", onchange: (e) => {
          Object.assign(range, { minutes: Number(e.target.value), at: 0 });
          box.classList.add("stale");
          serviceDetail(name);
        } }, [[15, "15 minutes"], [60, "1 hour"], [360, "6 hours"], [1440, "24 hours"]].map(([m, t]) => h("option", { value: m, selected: m === range.minutes }, t)))),
        h("a", { href: `#/logs/${name}` }, "Logs"), grafana(`{__name__=~"heimdall:service_.*",service="${name}"}`, "Open in Grafana"))),
      h("div", { class: "body" }, h("div", { id: "service-charts" }, range.error ? notice("critical", `Metrics could not be read: ${range.error}`)
        : range.data ? null : h("p", { class: "empty" }, "Reading metrics…")))]);
    // Drawn once the panel is on the page, because the size comes from it.
    const charts = $("#service-charts");
    if (range.data && !range.error && !charts.children.length) charts.append(...chartGrid(charts, keys, range.data));
  };
  draw();
  if (Date.now() - range.at < 15000) return;
  const end = Date.now() / 1000, start = end - range.minutes * 60;
  try {
    const data = await api(`/api/metrics?service=${name}&start=${start}&end=${end}`);
    if (range.service !== name) return;
    Object.assign(range, { data: { data, start, end }, error: null, at: Date.now() });
  } catch (e) {
    Object.assign(range, { error: e.message, at: Date.now() });
  }
  if (route().page === "services") draw();
}

/** Services in columns by how far they are from the shop's front door. */
function serviceMap(names, chosen) {
  const depth = {};
  const visit = (n, d) => {
    if (depth[n] >= d) return;
    depth[n] = d;
    (S.dependencies[n] || []).forEach((m) => visit(m, d + 1));
  };
  visit("frontend", 0);
  const columns = [];
  for (const n of names) (columns[depth[n] ?? 0] ??= []).push(n);
  const W = 1080, BW = 190, BH = 40, row = 52;
  const height = Math.max(...columns.map((c) => c.length)) * row;
  const at = {};
  columns.forEach((c, i) => c.forEach((n, j) => {
    at[n] = [i * ((W - BW) / (columns.length - 1)), (height - c.length * row) / 2 + j * row + (row - BH) / 2];
  }));
  const root = s("svg", { class: "map", viewBox: `-2 0 ${W + 4} ${height}`, role: "group", "aria-label": "Service map" },
    s("defs", {}, s("marker", { id: "arrow", viewBox: "0 0 8 8", refX: 7, refY: 4, markerWidth: 7, markerHeight: 7, orient: "auto" }, s("path", { d: "M0 0L8 4L0 8z", fill: "#5b626d" }))));
  for (const n of names) for (const m of S.dependencies[n] || []) {
    const [x1, y1] = [at[n][0] + BW, at[n][1] + BH / 2], [x2, y2] = [at[m][0], at[m][1] + BH / 2];
    const bend = Math.min(70, (x2 - x1) / 2);
    root.append(s("path", { class: "edge", "marker-end": "url(#arrow)", d: `M${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2 - 1} ${y2}`,
      ...(chosen && ![n, m].includes(chosen) && { opacity: 0.25 }) }));
  }
  for (const n of names) {
    const [x, y] = at[n], [kind, text] = health(n);
    const mark = icon(kind);
    mark.setAttribute("x", x + 12);
    mark.setAttribute("y", y + 13);
    const m = S.services[n];
    root.append(s("a", { href: `#/services/${n}`, "aria-label": `${n}: ${text}` },
      s("rect", { x, y, width: BW, height: BH, rx: 6, class: n === chosen ? "chosen" : null }), mark,
      s("text", { x: x + 34, y: y + 17 }, n),
      s("text", { x: x + 34, y: y + 31, class: "sub" }, kind === "good" ? (m?.errors != null ? `${FORMAT.percent(m.errors)} errors` : "No traffic data") : text.replace(/, .*/, (more) => ` +${more.split(", ").length - 1}`))));
  }
  return root;
}

// ------------------------------------------------------------------ logs

const logs = { service: "", text: "", minutes: 15, lines: null, error: null, at: 0, loading: false };

VIEWS.logs = {
  build: () => [h("div", { class: "stack" },
    h("form", { class: "row end", id: "log-form", onsubmit: (e) => { e.preventDefault(); loadLogs(); } },
      h("label", { class: "field" }, "Source", h("select", { id: "log-service", onchange: () => loadLogs() },
        h("option", { value: "" }, "All services"), h("option", { value: "heimdall" }, "Heimdall itself"),
        Object.keys(S.dependencies).map((n) => h("option", { value: n }, n)))),
      h("label", { class: "field" }, "Period", h("select", { id: "log-minutes", onchange: () => loadLogs() },
        [[15, "Last 15 minutes"], [60, "Last hour"], [360, "Last 6 hours"], [1440, "Last 24 hours"]].map(([m, t]) => h("option", { value: m }, t)))),
      h("label", { class: "field", style: "flex:1 1 240px" }, "Contains", h("input", { id: "log-text", type: "search", maxlength: 200, autocomplete: "off" })),
      h("button", { type: "submit" }, "Search"),
      h("span", { id: "log-grafana" })),
    h("section", { class: "panel", id: "log-lines", "aria-label": "Log lines" }))],

  enter(arg) {
    if (arg) logs.service = arg;
    $("#log-service").value = logs.service;
    $("#log-minutes").value = logs.minutes;
    $("#log-text").value = logs.text;
    loadLogs();
  },
  update() {
    // Follow the log, but not while the reader has scrolled into it.
    if (Date.now() - logs.at > 10000 && scrollY < 200) loadLogs(true);
  },
};

async function loadLogs(quiet = false) {
  if (logs.loading) return;
  logs.loading = true;
  // A refresh repeats the last search; it does not use half-typed text.
  if (!quiet) Object.assign(logs, { service: $("#log-service").value, minutes: Number($("#log-minutes").value), text: $("#log-text").value });
  if (!quiet) $("#log-lines").classList.add("stale");
  try {
    const query = new URLSearchParams({ service: logs.service, text: logs.text, minutes: logs.minutes });
    Object.assign(logs, { lines: await api(`/api/logs?${query}`), error: null });
  } catch (e) {
    logs.error = e.message;
  }
  Object.assign(logs, { at: Date.now(), loading: false });
  const box = $("#log-lines");
  if (!box) return;
  box.classList.remove("stale");
  patch($("#log-grafana"), logs.service, () => (logs.service === "heimdall" ? [] :
    grafana(`{namespace="boutique"${logs.service ? `,service="${logs.service}"` : ""}}`, "Open in Grafana", "Loki")));
  patch(box, [logs.lines, logs.error], () => {
    if (logs.error) return h("div", { class: "body" }, notice("critical", `Logs could not be read: ${logs.error}`));
    if (!logs.lines.length) return h("p", { class: "body muted" }, "No lines match in this period.");
    return h("div", { class: "scroll" }, h("table", { class: "logs" },
      h("thead", {}, h("tr", {}, h("th", {}, "Time (UTC)"), h("th", {}, "Source"), h("th", {}, `Line (newest ${logs.lines.length})`))),
      h("tbody", {}, logs.lines.map((l) => h("tr", {}, h("td", { class: "when" }, time(l.at)), h("td", { class: "muted", style: "white-space:nowrap" }, l.service), h("td", {}, l.line))))));
  });
}

// -------------------------------------------------------------- webhooks

let webhookFilter = "";
VIEWS.webhooks = {
  build: () => [h("div", { class: "stack" }, h("div", { id: "webhook-error" }),
    h("section", { class: "panel", id: "connections" }), h("section", { class: "panel", id: "deliveries" }))],
  update() {
    const H = S.heimdall;
    patch($("#webhook-error"), S.errors.heimdall || "", () => (H ? [] : missing("heimdall", "Webhooks")));
    $("#connections").hidden = $("#deliveries").hidden = !H;
    if (!H) return;
    if (H.webhooks[0]) seen.set(H.webhooks[0].id);
    const latest = (source) => H.webhooks.find((w) => w.source === source);
    const age = (w) => (w ? `${sentence(w.event)}, ${when(w.at)}` : "None yet");
    const deployed = Object.fromEntries((S.argo?.history || []).map((x) => [x.revision, x.at]));
    const lastSync = S.argo?.history.at(-1);
    const chat = latest("heimdall");
    patch($("#connections"), [H.receives, H.sends, latest("alertmanager"), latest("gitea"), chat, S.rejected_webhooks, lastSync], () => [
      h("header", {}, h("h2", {}, "Connections")),
      h("div", { class: "scroll" }, h("table", {},
        h("thead", {}, h("tr", {}, ["From", "To", "Sends", "State", "Last delivery"].map((t) => h("th", {}, t)))),
        h("tbody", {}, [
          ["Alertmanager", "Heimdall", "Alerts firing and resolved",
            S.rejected_webhooks ? state("warning", `${S.rejected_webhooks} refused for a bad token since the last restart`) : state("good", "Connected"), age(latest("alertmanager"))],
          ["Gitea", "Heimdall", "Pushes and pull requests",
            H.receives.gitea ? state("good", "Connected") : state("warning", "Not set up: run make up"), age(latest("gitea"))],
          ["Gitea", "Argo CD", "Pushes to main, to deploy them",
            S.argo ? state("good", "Argo CD answers") : state("warning", "Argo CD not reachable"),
            lastSync ? [`Deployed `, commitLink(lastSync.revision), `, ${when(lastSync.at)}`] : "None yet"],
          ["Heimdall", "Chat (Discord or Slack)", "Approval requests and outcomes",
            !H.sends.chat ? state("", "Not set up") : chat?.outcome.startsWith("failed") ? state("critical", "Last message failed") : state("good", "Connected"), age(chat)],
        ].map((r) => h("tr", {}, r.map((c) => h("td", {}, c)))))))]);

    const rows = H.webhooks.filter((w) => !webhookFilter || w.source === webhookFilter);
    patch($("#deliveries"), [rows, webhookFilter, deployed], () => [
      h("header", {}, h("h2", {}, "Deliveries"), h("label", { class: "row" }, h("span", { class: "muted" }, "From"),
        h("select", { "data-f": "from", onchange: (e) => { webhookFilter = e.target.value; VIEWS.webhooks.update(); } },
          [["", "Everything"], ["alertmanager", "Alertmanager"], ["gitea", "Gitea"], ["heimdall", "Heimdall"]].map(([v, t]) => h("option", { value: v, selected: v === webhookFilter }, t))))),
      rows.length ? h("div", { class: "scroll" }, h("table", {},
        h("thead", {}, h("tr", {}, ["Time (UTC)", "From", "To", "What", "Result"].map((t) => h("th", {}, t)))),
        h("tbody", {}, rows.map((w) => h("tr", {}, h("td", { class: "when" }, when(w.at)), h("td", {}, sentence(w.source)), h("td", {}, sentence(w.target)),
          h("td", {}, delivery(w, deployed)), h("td", {}, outcome(w)))))))
        : h("p", { class: "body muted" }, "Nothing delivered yet.")]);
  },
};

const outcome = (w) => state(w.outcome === "accepted" || w.outcome === "delivered" ? "good" : w.outcome.startsWith("failed") ? "critical" : w.outcome.startsWith("not sent") ? "" : "warning", sentence(w.outcome));

const pushTitle = (d) => `${d.by || "Someone"} pushed ${plural(d.commits.length, "commit")} to ${d.branch}`;
const pullTitle = (d) => `${d.by || "Someone"} ${words(d.action)} pull request ${d.number}: ${d.title}`;

function delivery(w, deployed) {
  const d = w.detail;
  if (w.event === "push") return [h("p", {}, pushTitle(d)),
    d.commits.map((c) => h("p", { class: "muted" }, commitLink(c.sha), ` ${c.message} (${c.author})`)),
    deployed[d.after] && h("p", { class: "muted" }, `Deployed by Argo CD at ${time(deployed[d.after])}`)];
  if (w.event === "pull_request") return [pullTitle(d), " ", external("gitea", `/heimdall/gitops/pulls/${d.number}`, "Open")];
  if (w.source === "alertmanager") return d.alerts.map((a) => h("p", {}, `${a.alertname} ${a.status}${a.service ? ` on ${a.service}` : ""} `,
    a.incident && h("a", { href: `#/incidents/${a.incident}` }, a.incident)));
  return h("details", { "data-k": `w${w.id}` }, h("summary", { style: "color:var(--text)" }, d.title), h("pre", { class: "muted" }, d.text));
}

// ----------------------------------------------------------- simulations

let sims = null;
VIEWS.simulations = {
  build: () => [h("div", { class: "stack" }, h("section", { class: "panel", id: "sim-now", hidden: true }), h("section", { class: "panel", id: "sim-list" }))],
  async update() {
    try {
      sims = await api("/api/simulations");
    } catch (e) {
      return patch($("#sim-list"), e.message, () => h("div", { class: "body" }, notice("critical", e.message)));
    }
    if (route().page !== "simulations") return;
    const { running, last: run, log, catalog } = sims;
    $("#sim-now").hidden = !run;
    if (run) patch($("#sim-now"), [running, run, log], () => [
      h("header", {}, h("h2", {}, running ? `Running ${run.scenario}` : `Last started here: ${run.scenario}`),
        h("div", { class: "row" }, h("span", { class: "muted" }, `Started ${when(run.started_at)} UTC`),
          running && h("a", { href: "#/incidents" }, "Watch the incident"),
          running && h("button", { type: "button", disabled: run.stopping, "data-f": "stop", onclick: () => confirmThen("Stop this simulation?",
            h("p", { class: "muted" }, "The fault is removed and the cluster goes back to its baseline. That can take a few minutes."), "Stop and restore",
            async () => { await api("/api/simulations/stop", {}); await refresh(); }) }, run.stopping ? "Restoring the cluster…" : "Stop and restore"))),
      h("div", { class: "body" }, h("pre", { style: "max-height:260px;overflow:auto", tabindex: "0", "aria-label": "Runner output" }, log.join("\n") || "Starting…"))]);
    const blocked = running ? "A simulation is running" : !S.heimdall ? "The cluster is not reachable" : null;
    patch($("#sim-list"), [catalog, blocked], () => [
      h("header", {}, h("h2", {}, "Simulations"), h("span", { class: "muted" }, blocked || "Each one breaks the demo shop on purpose, lets Heimdall respond, then restores it")),
      h("div", { class: "scroll" }, h("table", {},
        h("thead", {}, h("tr", {}, ["", "Fault", "Raises", "Heimdall's best run", ""].map((t) => h("th", {}, t)))),
        h("tbody", {}, catalog.map((c) => {
          const latest = c.runs.at(-1);
          const best = c.runs.findLast((r) => !r.problem && r.seed === c.seed) || latest;
          return h("tr", {}, h("td", { class: "mono" }, c.id), h("td", {}, c.description), h("td", { class: "muted" }, c.expected_alerts.join(", ")),
            h("td", {}, best ? [
              best.problem ? state("", best.problem) : state(best.correct ? "good" : "warning", best.correct ? "Found the right cause" : "Reached a wrong cause"),
              h("p", { class: "muted" }, `${day(best.at)}${best.asked_for_approval ? ", asked for approval" : ""}`,
                best.reports.map((r) => [", ", h("a", { href: `/reports/${r}`, target: "_blank", rel: "noopener" }, "report")])),
            ] : h("span", { class: "muted" }, "Never run")),
            h("td", { class: "r" }, h("button", { type: "button", "data-f": c.id, disabled: c.seed == null || Boolean(blocked),
              title: c.seed == null ? "Locked: no test run has reached a diagnosis yet" : null, onclick: () => startSimulation(c) }, c.seed == null ? "Not tested" : "Start")));
        }))))]);
  },
};

const startSimulation = (c) => confirmThen(`Start ${c.id}?`,
  [h("p", {}, c.description),
   h("p", { class: "muted" }, "This breaks the demo shop for real until the run ends, usually 8 to 20 minutes, and uses about 20 requests of the AI provider's allowance.")],
  "Start", async () => { await api(`/api/simulations/${c.id}/start`, {}); await refresh(); });

// -------------------------------------------------------------- settings

const PROVIDERS = [
  ["Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.5-flash", 6],
  ["OpenRouter", "https://openrouter.ai/api/v1", "nvidia/nemotron-3.5-super-vl:free", 4],
  ["Another OpenAI-compatible API", "", "", 0],
];
const LINKS = [
  ["grafana", "Grafana", "Dashboards and queries", "User admin, password heimdall"],
  ["argocd", "Argo CD", "What is deployed, and from which commit", "User admin, password: kubectl --context kind-heimdall -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d"],
  ["gitea", "Gitea", "The GitOps repository and its pull requests", "Reading needs no login"],
  ["prometheus", "Prometheus", "Raw metrics and alert rules", "No login"],
  ["alertmanager", "Alertmanager", "Alerts and silences", "No login"],
  ["shop", "Demo shop", "The workload Heimdall watches", "No login"],
];

VIEWS.settings = {
  build: () => [h("div", { class: "stack" }, h("div", { id: "settings-error" }), h("section", { class: "panel", id: "actions" }),
    h("section", { class: "panel", id: "model" }), h("section", { class: "panel", id: "links" }))],
  update() {
    const H = S.heimdall;
    patch($("#settings-error"), S.errors.heimdall || "", () => (H ? [] : missing("heimdall", "Heimdall")));
    $("#actions").hidden = $("#model").hidden = !H;
    patch($("#links"), "links", () => [h("header", {}, h("h2", {}, "Tools in the cluster")),
      h("div", { class: "scroll" }, h("table", {}, h("tbody", {}, LINKS.map(([tool, name, what, login]) => h("tr", {},
        h("td", {}, external(tool, tool === "gitea" ? "/heimdall/gitops" : "/", name)), h("td", {}, what), h("td", { class: "muted" }, login))))))]);
    if (!H) return;
    const working = [...new Set(H.incidents.filter((i) => i.owner && i.state === "escalated").map((i) => i.owner.by))];
    patch($("#actions"), [H.mode, H.frozen, H.approve_every_fix, working], () => [h("header", {}, h("h2", {}, "Actions")), h("div", { class: "body stack" },
      h("dl", { class: "facts" }, h("dt", {}, "Mode"), h("dd", {}, { dry_run: "Dry run: fixes are planned, checked and rehearsed, never applied", live: "Live: allowed fixes are applied, checked and undone if they do not help", observe: "Observe: diagnosis only" }[H.mode] || H.mode),
        h("dt", {}, "Approval"), h("dd", {}, H.approve_every_fix ? "You approve every change to the cluster" : "You approve only the changes the policy finds risky"),
        h("dt", {}, "Kill switch"), h("dd", {}, H.frozen ? `Frozen: Heimdall will take no action${working.length ? `. Working on an incident now: ${working.join(", ")}` : ""}` : "Off: Heimdall may act within its policy")),
      h("div", {}, h("button", { type: "button", "data-f": "freeze", onclick: () => confirmThen(H.frozen ? "Let Heimdall act again?" : "Freeze all actions?",
        h("p", { class: "muted" }, H.frozen ? "Fixes the policy allows can run again." : "It takes effect at once. Heimdall keeps investigating, but every fix is refused, approved ones included."),
        H.frozen ? "Unfreeze" : "Freeze", async () => { await api("/api/freeze", { frozen: !H.frozen }); await refresh(true); }) }, H.frozen ? "Unfreeze actions" : "Freeze all actions")))]);
    patch($("#model"), H.llm, () => modelForm(H.llm));
  },
};

function modelForm(llm) {
  const known = PROVIDERS.findIndex((p) => p[1] && p[1] === llm.base_url?.replace(/\/$/, ""));
  const field = (label, props, hint) => h("label", { class: "field" }, label, h("input", props), hint && h("span", {}, hint));
  const url = h("input", { type: "url", required: true, value: llm.base_url || "", placeholder: "https://…/v1", pattern: "https://.*" });
  const name = h("input", { required: true, value: llm.provider === "openai" ? llm.model : "", autocomplete: "off", spellcheck: "false" });
  const key = h("input", { type: "password", autocomplete: "off", spellcheck: "false" });
  const pause = h("input", { type: "number", min: 0, max: 600, value: Math.round(llm.min_interval_seconds || 0), required: true });
  const keyHint = h("span", {});
  const sameUrl = () => llm.provider === "openai" && url.value.replace(/\/$/, "") === llm.base_url?.replace(/\/$/, "");
  const hint = () => {
    key.required = !sameUrl();
    keyHint.textContent = sameUrl() ? "Leave empty to keep the stored key. It is never shown." : "Kept only in the cluster, and never shown again.";
  };
  url.addEventListener("input", hint);
  hint();
  const message = h("div", { role: "alert" });
  const save = h("button", { type: "submit", class: "primary" }, "Test and switch");
  return [h("header", {}, h("h2", {}, "AI provider"), h("span", { class: "muted" }, `Now: ${llm.provider === "off" ? "none" : `${llm.model}${llm.base_url ? ` at ${new URL(llm.base_url).host}` : ` (${llm.provider})`}`}`)),
    h("form", { class: "body stack", style: "max-width:560px", onsubmit: async (e) => {
      e.preventDefault();
      save.disabled = true;
      save.textContent = "Testing, then restarting Heimdall…";
      message.replaceChildren();
      try {
        await api("/api/model", { base_url: sameUrl() ? llm.base_url : url.value, model: name.value.trim(), api_key: key.value.trim(), min_interval_seconds: Number(pause.value) });
        key.value = "";
        toast(`Heimdall now uses ${name.value.trim()}.`);
        await refresh(true);
      } catch (error) {
        message.replaceChildren(notice("critical", `Not switched: ${error.message}`));
      }
      save.disabled = false;
      save.textContent = "Test and switch";
    } },
    h("label", { class: "field" }, "Provider", h("select", { onchange: (e) => {
      const p = PROVIDERS[e.target.value];
      [url.value, name.value, pause.value] = [p[1], p[2], p[3]];
      hint();
    } }, PROVIDERS.map((p, i) => h("option", { value: i, selected: i === (known < 0 ? 2 : known) }, p[0])))),
    h("label", { class: "field" }, "Address", url),
    h("label", { class: "field" }, "Model", name),
    h("label", { class: "field" }, "API key", key, keyHint),
    h("label", { class: "field" }, "Seconds between requests", pause, h("span", {}, "Free plans often limit requests per minute.")),
    message, h("div", {}, save))];
}

// ------------------------------------------------------------------ loop

let known = null; // what was already there, so only news is announced
function announce() {
  const H = S.heimdall;
  if (!H) return;
  const now = { webhook: H.webhooks[0]?.id || 0, approvals: H.approvals.map((a) => a.id), incidents: H.incidents.map((i) => i.id),
    handed: H.incidents.filter((i) => i.state === "escalated").map((i) => i.id) };
  if (known) {
    for (const w of H.webhooks.filter((x) => x.id > known.webhook && x.source === "gitea").slice(0, 3).reverse()) {
      toast(w.event === "push" ? `${pushTitle(w.detail)}: ${w.detail.commits.at(-1)?.message ?? ""}` : pullTitle(w.detail), "#/webhooks", "Show");
    }
    for (const i of H.incidents.filter((x) => !known.incidents.includes(x.id)).slice(-2)) toast(`New incident on ${i.services.join(", ") || "the cluster"}.`, `#/incidents/${i.id}`, "Open");
    for (const a of H.approvals.filter((x) => !known.approvals.includes(x.id))) toast(`Heimdall needs a decision: ${describe(a.proposal)}.`, `#/incidents/${a.incident_id}`, "Decide", true);
    for (const i of H.incidents.filter((x) => now.handed.includes(x.id) && !known.handed.includes(x.id))) toast(`Heimdall stopped on ${i.services.join(", ") || "the cluster"} and hands it to you.`, `#/incidents/${i.id}`, "Take a look", true);
  }
  known = now;
}

function tick() {
  for (const el of document.querySelectorAll("[data-expires]")) {
    const left = Math.max(0, Math.floor((Date.parse(el.dataset.expires) - Date.now()) / 1000));
    el.textContent = left ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` : "0:00, expired";
  }
}

let mounted = null;
async function render() {
  shell();
  if (!S) return;
  const { page, arg } = route();
  const view = VIEWS[page];
  if (mounted !== page) {
    mounted = page;
    $("#view").replaceChildren(...view.build());
    view.enter?.(arg);
  }
  await view.update(arg);
}

let refreshing = null;
async function refresh(fresh = false) {
  // One at a time; a forced one waits for the running one, then reads again.
  if (refreshing) {
    await refreshing;
    if (!fresh) return;
  }
  refreshing = (async () => {
    try {
      S = await api(`/api/state${fresh ? "?fresh=true" : ""}`);
      announce();
      await render();
    } catch (e) {
      console.error(e);
      $("#status").replaceChildren(state("critical", e.message));
      delete $("#status").dataset.ready;
    }
  })();
  await refreshing;
  refreshing = null;
}

addEventListener("hashchange", () => {
  // A new page starts at its top; picking an incident or service does not.
  if (route().page !== mounted) scrollTo(0, 0);
  if (route().page === "logs" && mounted === "logs") mounted = null;
  render();
});
let resized;
addEventListener("resize", () => { clearTimeout(resized); resized = setTimeout(render, 200); });
setInterval(tick, 1000);
setInterval(refresh, 5000);
shell();
refresh();
