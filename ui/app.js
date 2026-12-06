import { extensionCatalog, activityPanel, mountActivity } from "./assets/extensions.js";
import { codingAvailable, mountCoding, mountSetup, mountWorkerConfig } from "./assets/coding.js";
import { mountPublishing } from "./assets/publishing.js";
import { pickFolder } from "./assets/folder-picker.js";
import { mountMetrics } from "./assets/metrics.js";
import { mountHub } from "./assets/hub.js";
import { mountDesigner } from "./assets/designer.js";
import { mountOutcomes, readOutcomeRoute, buildEvidence } from "./assets/outcomes.js";
import {
  branches,
  stack,
  exploded,
  relay,
  hub,
  loupe,
  plot,
} from "./assets/figures.js";

const $ = (s) => document.querySelector(s);
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const paths = {
  grid: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  layers: "m12 3 9 5-9 5-9-5z M3 12l9 5 9-5 M3 16l9 5 9-5",
  branch:
    "M6 6v11m0-5c6 0 10 0 10-6 M8.5 4.5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0 M18.5 4.5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0 M8.5 19.5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0",
  browser: "M3 5h18v14H3z M3 9h18 M6 7h.1 M9 7h.1",
  check: "m5 12 4 4L19 6",
  review: "M4 4h16v12H9l-5 4z M8 9h8 M8 12h5",
  eval: "M4 19h16 M7 15v-4 M12 15V5 M17 15V8",
  search: "M15 15l5 5 M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0",
  plus: "M12 5v14 M5 12h14",
  right: "M4 12h15 m-6-6 6 6-6 6",
  forward: "m9 5 7 7-7 7",
  down: "m6 9 6 6 6-6",
  up: "m6 15 6-6 6 6",
  grip: "M7 7h1m6 0h1m-8 5h1m6 0h1m-8 5h1m6 0h1",
  repo: "M5 3h14v18H7a2 2 0 0 1-2-2z M5 16h14 M9 7h6",
  play: "m7 4 13 8-13 8z",
  runs: "M3 12h4l3-7 4 14 3-7h4",
  agent: "m12 3 8 4.5v9L12 21l-8-4.5v-9z M4 7.5l8 5 8-5 M12 12.5V21",
  edit: "m4 16 11-11 4 4L8 20l-5 1z M13 7l4 4",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l3 2",
  doc: "M5 3h9l5 5v13H5z M14 3v6h5 M8 13h8 M8 16h7",
  external: "M14 4h6v6 M20 4l-10 10 M10 5H4v15h15v-6",
  repeat: "M5 8h12l3 3 M5 8l3-3 M19 16H7l-3-3 M19 16l-3 3",
  lock: "M5 10h14v10H5z M8 10V7a4 4 0 0 1 8 0v3",
  alert: "m12 3 10 17H2z M12 8v5 M12 16h.1",
};
function icon(name) {
  return `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name] || paths.layers}"/></svg>`;
}
const pages = {
  Workflows: "grid",
  Runs: "runs",
  Outcomes: "branch",
  "Agent Hub": "layers",
  Approvals: "review",
  Evaluation: "eval",
  Metrics: "eval",
};
const states = {
  queued: "Queued",
  running: "Running",
  review: "Needs review",
  completed: "Completed",
  failed: "Failed",
  rejected: "Rejected",
  cancelled: "Cancelled",
  budget_blocked: "Budget blocked",
};
const catalog = {
  delivery: ["branch", "branches"],
  research: ["layers", "stack"],
  browser: ["browser", "exploded"],
  assisted: ["review", "relay"],
};
const figures = { branches, stack, exploded, relay, hub, loupe, plot };
const figureInstances = new Map();
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const stamp = (t) =>
  new Date(t * 1000).toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
const money = (c) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(
    c / 100,
  );
const now = () => Math.floor(Date.now() / 1000);
let state = null,
  mode = "",
  page = "Workflows",
  selected = "delivery",
  query = "",
  pickerOpen = false,
  runId = null,
  lastRun = "",
  busy = false,
  formBusy = false;
const token = () => sessionStorage.getItem("fw-token") || "";
const canStart = () => ["admin", "editor"].includes(state.user.role);
const inbox = () =>
  state.approvals ?? state.runs.filter(
    (r) => r.status === "review" && r.reviewer === state.user.id,
  );
const styleFor = (id) => catalog[id] || ["layers", "hub"];
const missing = (w) => [
  ...new Set(
    w.steps
      .filter(
        (s) => s.kind === "agent" && !Object.hasOwn(state.adapters, s.adapter),
      )
      .map((s) => s.adapter),
  ),
];
const canFund = (w) =>
  w.steps.every(
    (s) => s.kind !== "agent" || state.adapters[s.adapter] <= s.ceiling_cents,
  );
const canLaunch = (w) => !missing(w).length && canFund(w);
const btn = (action, label, id = "", cls = "subtle") =>
  `<button type="button" class="${cls}" data-action="${action}" data-id="${esc(id)}">${label}</button>`;
const pill = (s) =>
  `<span class="pill ${esc(s)}"><i></i>${esc(states[s] || s)}</span>`;
const tip = (text) =>
  `<p class="inline-note">${icon("alert")}<span>${esc(text)}</span></p>`;
const formToken = new URLSearchParams(location.hash.slice(1)).get("token");
if (formToken) {
  sessionStorage.setItem("fw-token", formToken);
  history.replaceState(null, "", location.pathname + location.search);
}
function syncFigures() {
  for (const [el, instance] of figureInstances) {
    if (!el.isConnected) {
      instance.destroy();
      figureInstances.delete(el);
    }
  }
  const playAllowed = !reduced.matches && !document.hidden;
  for (const el of document.querySelectorAll("[data-figure]")) {
    if (figureInstances.has(el)) continue;
    const mount = figures[el.dataset.figure];
    if (mount) {
      const instance = mount(el, {
        theme: "dark",
        intensity: 0.6,
        play: playAllowed && el.dataset.play === "true",
      });
      figureInstances.set(el, instance);
    }
  }
}
function updateMotion() {
  for (const [el, instance] of figureInstances)
    instance.update({
      play: !reduced.matches && !document.hidden && el.dataset.play === "true",
    });
}
reduced.addEventListener("change", updateMotion);
document.addEventListener("visibilitychange", updateMotion);
function notice(msg) {
  $("#notice").textContent = msg;
  $("#notice").hidden = !msg;
}
async function readActivity(response, onActivity) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) throw new Error("Lost contact with the launcher. Reopen worker settings to check the result.");
      const lines = (pending + value).split("\n");
      pending = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line);
        if (event.error) throw Object.assign(new Error(event.error), {field:event.field});
        if (event.result) return event.result;
        onActivity(event.activity);
      }
    }
  } finally {
    reader.releaseLock();
  }
}
async function api(path, body, onActivity) {
  const current = token();
  const response = await fetch("/api/" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: {
      Authorization: "Bearer " + current,
      "Content-Type": "application/json",
      ...(onActivity ? {Accept:"application/x-ndjson"} : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (onActivity && response.ok && response.headers.get("Content-Type")?.startsWith("application/x-ndjson")) {
    return readActivity(response, onActivity);
  }
  const text = await response.text();
  let value;
  try {
    value = JSON.parse(text);
  } catch {
    value = { error: text || "Request failed" };
  }
  if (response.status === 401 && token() === current) {
    sessionStorage.removeItem("fw-token");
    state = null;
    login();
  }
  if (!response.ok) throw Object.assign(new Error(value?.error || "Request failed"), {field:value?.field});
  return value;
}
function reminder() {
  const due = state ? inbox().filter((r) => r.review_due <= now()) : [];
  const el = $("#nudge");
  el.hidden = !due.length || page === "Approvals";
  const html = el.hidden
    ? ""
    : `${icon("clock")}<span>${due.length} ${due.length === 1 ? "approval is" : "approvals are"} due.</span>${btn("inbox", "Open approvals")}`;
  if (el.innerHTML !== html) el.innerHTML = html;
}
function shell() {
  reminder();
  const nav = $("nav");
  const html = state
    ? Object.entries(pages).filter(([name])=>name!=="Metrics" || document.querySelector('meta[name="flywheel-extensions"]'))
        .map(
          ([name, glyph]) =>
            `<button type="button" data-page="${name}" ${name === page ? 'aria-current="page"' : ""}>${icon(glyph)}<span>${name}</span>${name === "Approvals" && inbox().length ? `<b>${inbox().length}</b>` : ""}</button>`,
        )
        .join("")
    : "";
  if (nav.dataset.markup !== html) {
    nav.innerHTML = html;
    nav.dataset.markup = html;
  }
  $("#account").hidden = !state;
  if (state) {
    $("#account").textContent = state.user.id.slice(0, 2).toUpperCase();
    $("#account").title = `${state.user.id} (${state.user.role})`;
  }
  document.title = `${state ? (page === "Workflows" ? "Workflow library" : page) : "Sign in"} | Flywheel`;
}
function login() {
  olderPage = null;
  historyCursors.length = 0;
  historyRequest++;
  if ($("#modal").open) $("#modal").close();
  shell();
  $("#view").replaceChildren($("#login").content.cloneNode(true));
  syncFigures();
}
function heading(title, subtitle, action = "") {
  return `<header class="page-head"><div><h1>${title}</h1>${subtitle ? `<p>${esc(subtitle)}</p>` : ""}</div>${action}</header>`;
}
function empty(title, copy, glyph) {
  return `<div class="empty">${icon(glyph)}<div><strong>${esc(title)}</strong><p>${esc(copy)}</p></div></div>`;
}
function sectionHead(title, action = "") {
  return `<div class="section-head"><h2>${title}</h2>${action}</div>`;
}
function recent(runs) {
  if (!runs.length)
    return empty(
      "No runs yet",
      "Launch a workflow to see its progress here.",
      "runs",
    );
  return `<div class="table-scroll"><table class="runs-table"><thead><tr><th>Workflow</th><th>Status</th><th>Owner</th><th>Attempt</th><th>Started</th></tr></thead><tbody>
    ${runs.map((r) => `<tr><td>${btn("detail", esc(r.workflow.name), r.id, "text-button")}<small class="mobile-meta"><span>${esc(r.owner)}</span> <span>Attempt ${r.attempt}</span> <span>${esc(stamp(r.created_at))}</span></small></td><td>${pill(r.status)}</td><td>${esc(r.owner)}</td><td class="numeric">${r.attempt}</td><td class="time">${esc(stamp(r.created_at))}</td></tr>`).join("")}
    </tbody></table></div>`;
}
function choices(items) {
  return (
    items
      .map((t) => {
        const [glyph] = styleFor(t.id);
        return `<button type="button" class="choice" data-template="${esc(t.id)}" aria-pressed="${t.id === selected}">
      <span class="tile">${icon(glyph)}</span><span class="choice-text"><strong>${esc(t.workflow.name)}</strong><small class="metadata"><span>${t.workflow.steps.length} steps</span> ${canLaunch(t.workflow) ? "" : "<span>Setup needed</span>"}</small></span>${icon("forward")}</button>`;
      })
      .join("") || '<p class="no-match">No matching templates.</p>'
  );
}
function matching() {
  const q = query.trim().toLocaleLowerCase();
  return state.templates.filter((t) =>
    t.workflow.name.toLocaleLowerCase().includes(q),
  );
}
function flow(workflow, cursor = -1) {
  const kinds = {
    agent: ["agent", "Agent"],
    evaluate: ["eval", "Evaluation"],
    approval: ["review", "Approval"],
  };
  return `<ol class="flow">${workflow.steps
    .map((s, i) => {
      const [glyph, label] = kinds[s.kind] || ["layers", s.kind];
      return `<li ${i === cursor ? 'aria-current="step"' : ""}><span class="flow-node">${icon(glyph)}</span><span><small>${esc(label)}</small><strong>${esc(s.name)}</strong></span></li>`;
    })
    .join("")}</ol>`;
}
function inspector(t) {
  if (!t)
    return empty(
      "Choose a template",
      "Select a workflow from the library.",
      "layers",
    );
  const w = t.workflow,
    [, fig] = styleFor(t.id),
    needs = missing(w);
  const workerSetup = codingAvailable() && w.steps.some(s=>["hermes-coding","hermes-pr-review"].includes(s.adapter));
  const workerNeeded = workerSetup && needs.some(id=>["hermes-coding","hermes-pr-review"].includes(id));
  const note = workerNeeded ? "Configure a Hermes worker to enable this workflow."
    : needs.length
    ? `Register ${needs.join(", ")}${needs.includes("hermes-coding") ? " with the coding profile" : " or choose an available runtime in Configure run"}.`
    : !canFund(w)
      ? "A runtime exceeds its step ceiling. Select an eligible runtime or customize the ceiling."
      : "";
  return `<div class="inspector-main">
    <div class="inspector-copy"><h2 id="selected-name">${esc(w.name)}</h2><p>${esc(w.description)}</p>
      <dl class="specs"><div><dt>Run ceiling</dt><dd>${money(w.budget_cents)}</dd></div><div><dt>Attempt limit</dt><dd>${w.max_attempts}</dd></div></dl>
      <div class="launch-actions">${canStart() ? `
        ${workerSetup ? btn("coding-worker", "Configure worker", "", workerNeeded ? "primary" : "secondary") : ""}
        <button type="button" class="${workerNeeded ? "secondary" : "primary"}" data-action="launch" data-id="${esc(t.id)}" ${note ? 'aria-describedby="setup-note"' : ""}>${icon("play")}Configure run</button>
        ${t.id === "hermes-coding" && codingAvailable() ? btn("github-publisher","GitHub publishing","","secondary") : ""}
        ${btn("edit", "Customize", t.id, "secondary")}` : ""}${w.memory && state.memory_available ? btn("memory","Workflow memory",t.id,"secondary") : ""}</div>
    </div><div class="art-stage" aria-hidden="true"><div class="figure" data-figure="${fig}"></div></div></div>
    ${note ? `<p id="setup-note" class="setup-note">${icon("lock")}${esc(note)}</p>` : ""}
    <div class="sequence"><h3>Workflow steps <span>${w.steps.length}</span></h3>${flow(w)}</div>`;
}
function selectTemplate(id) {
  const t = state.templates.find((x) => x.id === id);
  if (!t) return;
  selected = id;
  pickerOpen = false;
  const rail = $("#picker");
  rail.dataset.open = "false";
  $("#picker-toggle").setAttribute("aria-expanded", "false");
  $("#picker-title").textContent = "Choose workflow";
  for (const b of document.querySelectorAll("[data-template]"))
    b.setAttribute("aria-pressed", String(b.dataset.template === id));
  $("#inspector").innerHTML = inspector(t);
  if (!reduced.matches)
    $("#inspector .inspector-main").animate(
      [
        { opacity: 0.78, transform: "translateX(3px)" },
        { opacity: 1, transform: "none" },
      ],
      { duration: 180, easing: "cubic-bezier(.2,.75,.2,1)" },
    );
  syncFigures();
  if (matchMedia("(max-width: 760px)").matches)
    $("#picker-toggle").focus({ preventScroll: true });
}
function libraryView() {
  const t =
    state.templates.find((x) => x.id === selected) || state.templates[0];
  selected = t?.id || "";
  return (
    heading(
      "Workflow library",
      "",
      canStart()
        ? btn("import", icon("plus") + "Create workflow", "", "secondary")
        : "",
    ) +
    `<div class="library-workbench"><section id="picker" data-open="${pickerOpen}" aria-label="Choose a workflow">
      <div class="picker-heading"><h2>Templates</h2><span class="count">${state.templates.length}</span></div>
      <button id="picker-toggle" type="button" aria-expanded="${pickerOpen}" aria-controls="picker-controls">${icon("layers")}<span id="picker-title">Choose workflow</span>${icon("down")}</button>
      <div id="picker-controls"><label class="search">${icon("search")}<input id="filter" type="search" aria-label="Search templates" placeholder="Search templates" value="${esc(query)}"></label>
      <div class="choice-list">${choices(matching())}</div></div>
    </section><section id="inspector" aria-label="Selected workflow">${inspector(t)}</section></div>
    ${sectionHead("Recent runs", btn("runs", "View all runs " + icon("right")))}${recent(state.runs.slice(0, 5))}`
  );
}
function approvalsView() {
  return (
    heading("Approvals", "Review the evidence for decisions assigned to you.") +
    (inbox().length
      ? `<div class="review-list">${inbox()
          .map(
            (r) =>
              `<article><span class="review-icon">${icon("review")}</span><div><h2>${esc(r.workflow.name)}</h2><p>${esc(r.brief)}</p><small class="metadata"><span>Attempt ${r.attempt}</span> <span>${r.review_due <= now() ? "Reminder due" : "Nudge at " + esc(stamp(r.review_due))}</span></small></div>${btn("approval", "Review outcome " + icon("right"), r.id, "secondary")}</article>`,
          )
          .join("")}</div>`
      : empty(
          "You're up to date",
          "New decisions assigned to you will appear here.",
          "check",
        ))
  );
}
function evaluationsView() {
  const rows = state.runs.flatMap((run) =>
    run.grades.map((grade) => ({ run, grade })),
  );
  const passed = rows.filter(
    ({ grade }) => grade.passed === grade.total,
  ).length;
  return (
    heading(
      "Evaluation",
      "Compare rubric results and rework across visible runs.",
    ) +
    `<dl class="metrics">${[
      ["Rubrics evaluated", rows.length],
      ["Rubrics passed", passed],
      ["Reworked runs", state.runs.filter((r) => r.attempt > 1).length],
    ]
      .map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`)
      .join("")}</dl>` +
    sectionHead("Evaluation history") +
    (rows.length
      ? `<div class="table-scroll"><table><thead><tr><th>Workflow</th><th>Attempt</th><th>Rubric score</th><th>Finding</th></tr></thead><tbody>
      ${rows.map(({ run: r, grade: g }) => `<tr><td>${btn("detail", esc(r.workflow.name), r.id, "text-button")}</td><td>${g.attempt}</td><td>${g.passed} / ${g.total}</td><td>${esc(g.misses.join(", ") || "All checks met")}</td></tr>`).join("")}</tbody></table></div>`
      : empty(
          "No evaluation results yet",
          "A finished evaluator adds its checks to this history.",
          "eval",
        ))
  );
}
let designer, refreshOutcomes, historicalRun;
let olderPage = null;
const visibleRuns = () => olderPage?.runs ?? state.runs;
const historyCursors = [];
let historyRequest = 0;

async function changeHistory(older) {
  const before = older ? (olderPage ?? state).before : historyCursors.at(-2);
  const request = ++historyRequest;
  const session = token();
  try {
    const result = before == null ? null : await api("runs?before=" + encodeURIComponent(before));
    if (request !== historyRequest || token() !== session || page !== "Runs") return;
    if (older) historyCursors.push(before);
    else historyCursors.pop();
    olderPage = result;
    render();
  } catch (error) { notice(error.message); }
}
function historyControls() {
  return `<div class="actions">${olderPage ? btn("newer", "Newer runs") : ""}${(olderPage ?? state).before ? btn("older", "Older runs") : ""}</div>`;
}
function render(animate = false) {
  if (!state) return;
  const v = $("#view");
  const active = document.activeElement;
  const restoreFilter = active?.id === "filter";
  const restoreTemplate = active?.dataset.template;
  shell();
  if (page === "Metrics" && v.querySelector("#metrics-view")) return;
  if (page === "Agent Hub" && v.querySelector("#agent-hub")) return;
  refreshOutcomes = null;
  v.innerHTML =
    page === "Workflows"
      ? libraryView()
      : page === "Runs"
        ? heading(
            "Runs",
            "Inspect outcomes, costs, and the history of each run.",
          ) + recent(visibleRuns()) + historyControls()
        : page === "Approvals"
          ? approvalsView()
          : page === "Outcomes"
            ? heading("Outcomes", "Find pull requests and artifacts by repository, then inspect the run that produced them.") + '<div id="outcome-view"><p class="loading">Loading outcomes…</p></div>'
            : page === "Agent Hub"
              ? heading("Agent Hub", "Manage the prompts and skills available to workflow authors.") + '<div id="agent-hub" aria-label="Agent Hub resources">Loading resources…</div>'
              : page === "Metrics" ? heading("Metrics","Memory retrieval, repository context and agent usage.") + '<div id="metrics-view"></div>' : evaluationsView();
  if (page === "Metrics") mountMetrics($("#metrics-view"),{api,esc,mountActivity});
  if (page === "Agent Hub") mountHub($("#agent-hub"), {api, esc, icon, modal, editable:canStart(), admin:state.user.role==="admin", extensionCatalog});
  if (page === "Outcomes") {
    refreshOutcomes = mountOutcomes($("#outcome-view"), {api, esc, icon, stamp, inspect: inspectOutcome});
  }
  syncFigures();
  if (animate && !reduced.matches)
    v.animate(
      [
        { opacity: 0.77, transform: "translateY(3px)" },
        { opacity: 1, transform: "none" },
      ],
      { duration: 160, easing: "ease-out" },
    );
  if (restoreFilter) $("#filter")?.focus({ preventScroll: true });
  if (restoreTemplate)
    document
      .querySelector(`[data-template="${CSS.escape(restoreTemplate)}"]`)
      ?.focus({ preventScroll: true });
}
function routePage() {
  if (readOutcomeRoute(location.hash)) return "Outcomes";
  return Object.keys(pages).find(p => location.hash === "#/" + p.toLowerCase().replaceAll(" ", "-")) || "Workflows";
}
function navigate(dest) {
  if (!Object.hasOwn(pages, dest)) return;
  const hash = "#/" + dest.toLowerCase().replaceAll(" ", "-");
  if (location.hash !== hash) location.hash = hash;
  else {
    page = dest;
    pickerOpen = false;
    render(true);
  }
}
window.addEventListener("hashchange", () => {
  if (location.hash === "#view") return;
  page = routePage();
  pickerOpen = false;
  if ($("#modal").open) $("#modal").close();
  if (state) render(true);
});
async function inspectOutcome(id, ordinal, button) {
  const userToken = token();
  try {
    const run = await api("runs/" + encodeURIComponent(id));
    if (userToken !== token() || page !== "Outcomes" || !button.isConnected) return;
    opener = button;
    historicalRun = run;
    detail(id, true, run);
    const evidence = $("#modal-body").querySelectorAll("details.artifact")[ordinal];
    if (evidence) {
      evidence.open = true;
      evidence.querySelector("summary").focus({preventScroll:true});
      evidence.scrollIntoView({block:"nearest"});
    }
  } catch (e) {notice(e.message);}
}
document.addEventListener("keydown", (e) => {
  if (
    !e.target.matches("[data-template]") ||
    !["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)
  )
    return;
  if (matchMedia("(max-width: 760px)").matches) return;
  const items = [...document.querySelectorAll("[data-template]")];
  const i = items.indexOf(e.target);
  const next =
    e.key === "Home"
      ? 0
      : e.key === "End"
        ? items.length - 1
        : (i + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
  e.preventDefault();
  items[next].focus();
  selectTemplate(items[next].dataset.template);
});
document.addEventListener("input", (e) => {
  if (e.target.id === "filter") {
    query = e.target.value;
    $(".choice-list").innerHTML = choices(matching());
  }
});
function modal(title, html, kind = "form") {
  const d = $("#modal");
  d.dataset.kind = kind;
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = html;
  $("#modal-error").textContent = "";
  if (!d.open) d.showModal();
  syncFigures();
}
async function showMemory(template, lesson = null, before = null) {
  const current = token();
  const params = new URLSearchParams();
  if (lesson) params.set("lesson", lesson);
  if (before) params.set("before", before);
  try {
    const data = await api("memory/" + encodeURIComponent(template) + "?" + params);
    if (token() !== current) return;
    const workflow = state.templates.find(t => t.id === template)?.workflow;
    const rows = data.items.map(item => lesson
      ? `<article><p>${esc(item.text)}</p><small>Run ${esc(item.run_id)} · Attempt ${item.attempt} · ${esc(item.kind.replaceAll("_"," "))}</small>${item.build ? `<p>Draft ${esc(item.build.repository)}#${esc(item.build.draft_pr)} · <code>${esc(item.build.head_sha)}</code></p>` : ""}</article>`
      : `<article><h3>${esc(workflow?.steps[item.step]?.name ?? "Agent step")}</h3><p>${esc(item.text)}</p>
         <div class="actions">${btn("memory-sources",item.observations+" source"+(item.observations===1?"":"s"),item.id)}${btn("memory-retire","Retire lesson",item.id)}</div></article>`);
    modal(lesson ? "Lesson sources" : "Workflow memory", `<div data-memory-template="${esc(template)}" data-lesson="${lesson ?? ""}">
      ${rows.join("") || '<p>No lessons recorded yet.</p>'}<div class="actions">${lesson ? btn("memory","All lessons",template) : ""}
      ${data.before ? btn("memory-next","Older",data.before) : ""}</div></div>`, "memory");
  } catch (error) { notice(error.message); }
}
function launch(id) {
  if (id==="hermes-pr-review" && codingAvailable() && canStart()) { location.assign("/intake?workflow=hermes-pr-review&source=pr_review"); return; }
  const t = state.templates.find((x) => x.id === id);
  if (!t || !canStart()) return;
  const w = t.workflow;
  if (w.steps.some(s => s.adapter === "pilot-native")) {
    modal("Configure repository build",`<p>Choose a Jira defect and confirm its criteria and destination in work intake.</p>
      <a class="primary" href="/intake?workflow=${encodeURIComponent(id)}">Open work intake</a>`,"launch");
    return;
  }
  const reviewers = [...state.reviewers].sort(
    (a, b) => Number(b === state.user.id) - Number(a === state.user.id),
  );
  modal(
    "Configure run",
    `<div class="form-context">${icon(styleFor(id)[0])}<strong>${esc(w.name)}</strong><span>${w.steps.length} steps</span></div>
    <form id="launch" data-id="${esc(id)}">
    <div class="form-section form-fields form-fields--single"><label>Run brief<textarea name="brief" maxlength="8000" placeholder="Describe the outcome you need…" required></textarea></label></div>
    <section class="form-section" aria-labelledby="run-execution-title">
    <h3 id="run-execution-title">Execution and review</h3>
    <div class="form-fields"><label>Execution target<select name="target">${state.user.has_central !== false ? '<option value="central">Central runner</option>' : ""}${state.user.has_runner ? '<option value="local">My local runner</option>' : ""}${state.user.has_cloud ? '<option value="fargate">AWS Fargate</option>' : ""}</select></label>
    <label>Assigned reviewer<select name="reviewer">${reviewers.map((u) => `<option>${esc(u)}</option>`).join("")}</select></label></div>
    ${w.memory ? `<p class="form-description">${state.memory_available ? "This workflow can use lessons from completed runs. Reviewer notes and corrected rubric failures can become lessons." : "The memory service is offline. This run can proceed without recalled lessons."}</p>` : ""}
    </section>
    ${w.steps.some(s=>s.kind==="agent") ? `<details class="form-section form-disclosure run-runtimes" ${canLaunch(w) ? "" : "open"}>
    <summary>Agent runtimes</summary><div class="form-fields">${w.steps.map((s,i)=>{
      if(s.kind !== "agent") return "";
      const runtimes = s.when_changed?.length || w.steps[i + 1]?.when_changed?.length || ["hermes-coding","hermes-pr-review"].includes(s.adapter)
        ? [s.adapter]
        : [...new Set([s.adapter, "hermes", "pi", "opencode", ...Object.keys(state.adapters)])];
      const options=runtimes.map(key=>{
        const registered=Object.hasOwn(state.adapters,key);
        const fits=registered && state.adapters[key]<=s.ceiling_cents;
        const names={hermes:"Hermes",pi:"Pi",opencode:"OpenCode",demo:"Demo"};
        return `<option value="${esc(key)}" ${key===s.adapter ? "selected" : ""} ${fits ? "" : "disabled"}>${esc(Object.hasOwn(names,key) ? names[key] : key)}${!registered ? " (setup required)" : !fits ? " (exceeds ceiling)" : ""}</option>`;
      }).join("");
      return `<label>${esc(s.name)}<select data-step-runtime="${i}">${options}</select></label>`;
    }).join("")}</div></details>` : ""}
    <div class="form-footer launch-footer"><div class="launch-summary form-status"><span>Run ceiling <strong>${money(w.budget_cents)}</strong></span><span>Attempt limit <strong>${w.max_attempts}</strong></span></div>
    <div class="launch-actions">${btn("close", "Cancel", "", "secondary")}<button class="primary" ${canLaunch(w) ? "" : "disabled"}>${icon("play")}Start run</button></div></div></form>`,
  );
  if (id === "hermes-coding" && codingAvailable()) {
    const setup = document.createElement("div");
    setup.className = "coding-setup";
    $("#launch").querySelector(".form-footer").before(setup);
    mountSetup(setup,api);
  }
  $("#launch").onchange = () => {
    $("#launch .primary").disabled = [...$("#launch").querySelectorAll("[data-step-runtime]")].some(el=>el.selectedOptions[0]?.disabled);
  };
  if (mode === "Local" && state.user.has_runner)
    $("#launch").elements.target.value = "local";
  $("#launch textarea").focus({ preventScroll: true });
}
async function edit(id) {
  if (!canStart()) return;
  const template = state.templates.find(t => t.id === id);
  const w = template ? structuredClone(template.workflow) : {
    name: "Untitled workflow", description: "", budget_cents: 0, max_attempts: 2, rework_from: 0,
    steps: [{kind:"agent", name:"Prepare outcome", adapter:"demo", instruction:"Prepare an outcome with supporting evidence.", ceiling_cents:0}],
  };
  if (template) w.name += " copy";
  modal("Workflow designer", '<div id="workflow-designer"></div>', "designer");
  const root = $("#workflow-designer");
  root.textContent = "Loading agent settings…";
  try {
    const revisions = await api("resources");
    if (root.isConnected) designer = mountDesigner(root, w, state.adapters, {esc, icon, revisions});
  } catch (e) {
    if (root.isConnected) {
      root.textContent = "";
      $("#modal-error").textContent = e.message;
    }
  }
}
function evidence(r) {
  if (!r.artifacts.length)
    return `<p class="muted">${["running", "queued"].includes(r.status) ? "Waiting for the runner to return an artifact." : "This run has no recorded artifact."}</p>`;
  return r.artifacts
    .map(
      (a, i) =>
        `<details class="artifact" ${i === r.artifacts.length - 1 ? "open" : ""}><summary>${icon("doc")}<span>${esc(a.artifact.label)}</span><small>Attempt ${a.attempt}</small></summary><pre>${esc(a.artifact.body)}</pre>${
          a.artifact.url && /^https:\/\//i.test(a.artifact.url)
            ? `<a href="${esc(a.artifact.url)}" target="_blank" rel="noopener noreferrer">Open linked outcome ${icon("external")}</a>`
            : ""
        }</details>`,
    )
    .join("");
}
function captureControls(runId, previous, attempt, evidence) {
  const captures = items => new Map((items || []).filter(e =>
    /^browser-v1-[a-f0-9]{64}$/.test(e.artifact.verification_id || "")
  ).map(e => [e.step, e.artifact.verification_id]));
  const before = captures(previous?.evidence), after = captures(evidence);
  return [...new Set([...before.keys(), ...after.keys()])].map(step =>
    `<section class="capture-review"><button type="button" class="secondary" data-browser-captures
      data-run="${esc(runId)}" data-before="${esc(before.get(step))}" data-after="${esc(after.get(step))}"
      data-prior="${esc(previous?.attempt)}" data-current="${esc(attempt)}">View browser evidence · step ${step + 1}</button>
      <div aria-live="polite"></div></section>`).join("");
}

document.addEventListener("click", async event => {
  const button = event.target.closest("[data-browser-captures]");
  if (!button || button.disabled) return;
  const result = button.nextElementSibling;
  const {run, before, after, prior, current} = button.dataset;
  const read = key => key ? api("browser-captures/" + encodeURIComponent(run) + "/" + key) : null;
  button.disabled = true;
  result.textContent = "Loading browser evidence…";
  try {
    const [previous, latest] = await Promise.all([read(before), read(after)]);
    const figure = (capture, n) => {
      if (!capture) return `<p>Attempt ${esc(n)} has no capture for this step.</p>`;
      const size = capture.viewport;
      return `<figure><figcaption>Attempt ${esc(n)} · ${esc(capture.journey)} / ${esc(capture.step)}
        · ${esc(size.width)} × ${esc(size.height)}<br>Revision <code>${esc(capture.revision)}</code></figcaption>
        <img src="data:image/png;base64,${esc(capture.png)}" alt="Browser capture for attempt ${esc(n)}"></figure>`;
    };
    const matched = !previous || !latest || (previous.journey === latest.journey && previous.step === latest.step
      && previous.viewport.width === latest.viewport.width && previous.viewport.height === latest.viewport.height);
    if (matched) {
      result.innerHTML = (prior ? figure(previous, prior) : "") + figure(latest, current);
    } else {
      result.innerHTML = "<p>The journey, capture step or viewport changed. Showing the current capture.</p>" + figure(latest, current);
    }
    button.hidden = true;
  } catch (error) {
    result.textContent = error.message;
    button.disabled = false;
  }
});
function reviewComparison(previous, attempt, evidence, grade, runId, route) {
  const photos = captureControls(runId, previous, attempt, evidence);
  if (!previous || previous.attempt >= attempt) return photos;
  const before = new Map(previous.evidence.map(e => [e.step, e.artifact]));
  const after = new Map(evidence.map(e => [e.step, e.artifact]));
  if (route && route.source_attempt < attempt) before.delete(route.step - 1);
  const steps = [...new Set([...before.keys(), ...after.keys()])].sort((a, b) => a - b);
  const changes = steps.map(step => {
    const old = before.get(step), current = after.get(step);
    const label = esc((current || old).label);
    const removed = old ? old.body.split("\n") : [];
    const added = current ? current.body.split("\n") : [];
    let start = 0, left = removed.length, right = added.length;
    while (start < left && start < right && removed[start] === added[start]) start++;
    while (start < left && start < right && removed[left - 1] === added[right - 1]) {
      left--; right--;
    }
    const lines = [
      ...removed.slice(start, left).map(line => "− " + line),
      ...added.slice(start, right).map(line => "+ " + line),
    ];
    const check = artifact => typeof artifact?.tests_passed !== "boolean" ? "Unreported"
      : artifact.tests_passed ? "Passed" : "Failed";
    const metadata = [];
    if (check(old) !== check(current)) metadata.push("Independent check: " + check(old) + " → " + check(current));
    if ((old?.url || null) !== (current?.url || null)) metadata.push("Linked outcome changed");
    if (old?.repository !== current?.repository) metadata.push("Repository changed");
    if (old?.verification_id !== current?.verification_id) metadata.push("Verification evidence changed");
    if (old && current && old.label !== current.label) metadata.push("Previously: " + old.label);
    const status = !old ? "Added" : !current ? "Removed" : lines.length || metadata.length ? "Changed" : "Unchanged";
    return `<details class="artifact"><summary>${label}<small>${status}</small></summary>
      ${metadata.map(text => `<p>${esc(text)}</p>`).join("")}
      ${lines.length ? `<pre>${esc(lines.join("\n"))}</pre>` : "<p>Evidence text is unchanged.</p>"}</details>`;
  }).join("");
  const score = g => g ? g.passed + " / " + g.total : "Unreported";
  const grades = grade || previous.grade
    ? `<p>Evaluation at review: ${esc(score(previous.grade))} → ${esc(score(grade))} checks met.</p>` : "";
  const checkChanges = [];
  if (grade && previous.grade && grade.step === previous.grade.step) {
    const oldMisses = new Set(previous.grade.misses);
    const newMisses = new Set(grade.misses);
    for (const miss of oldMisses) if (!newMisses.has(miss)) checkChanges.push("Resolved: " + miss);
    for (const miss of newMisses) if (!oldMisses.has(miss)) checkChanges.push("New failure: " + miss);
  }
  return `<section class="review-comparison"><h3>What changed since the last review?</h3>
    <p>Attempt ${previous.attempt} → ${attempt}</p><h4>Requested changes</h4>
    <pre>${esc(previous.note)}</pre>${grades}
    ${checkChanges.map(text => `<p>${esc(text)}</p>`).join("")}${changes}${photos}</section>`;
}
function ownerReviewComparison(r) {
  const request = r.revision_request;
  if (!request || request.cursor !== r.cursor || r.status !== "review")
    return captureControls(r.id, null, r.attempt, r.artifacts.filter(e => e.attempt === r.attempt));
  const artifacts = attempt => r.artifacts.filter(e => e.attempt === attempt);
  const grade = attempt => r.grades.filter(g => g.attempt === attempt).at(-1);
  return reviewComparison({...request, evidence:artifacts(request.attempt), grade:grade(request.attempt)},
    r.attempt, artifacts(r.attempt), grade(r.attempt), r.id, currentCheck(r));
}
function currentCheck(run) {
  return run.check_routes?.findLast(route => route.attempt === run.attempt && route.step + 1 === run.cursor);
}
function checkHistory(run) {
  if (!run.check_routes?.length) return "";
  const reasons = {matched:"A watched path changed", incomplete:"The changed-file list was incomplete", skipped:"No watched path changed"};
  const rows = run.check_routes.map(route => {
    const result = route.reason === "skipped" ? "Browser check skipped" : "Browser check selected";
    const reason = route.source_attempt < route.attempt ? "Reused the Git comparison from attempt " + route.source_attempt : reasons[route.reason];
    return `<li>Attempt ${esc(route.attempt)} · ${result}<br>${esc(reason)}<br><code>${esc(route.revision)}</code></li>`;
  }).join("");
  return `<section><h3>Browser check history</h3><ul>${rows}</ul></section>`;
}
function reviewForm(r, saved) {
  const route = currentCheck(r);
  return `<form id="decision" data-id="${esc(r.id)}" data-attempt="${r.attempt}" data-cursor="${r.cursor}"><h3>Review decision</h3><label>Reviewer note<textarea name="note" maxlength="2000" placeholder="Describe any changes the next attempt needs.">${esc(saved)}</textarea></label><div class="actions"><button class="danger" value="reject">Reject</button><button class="secondary" value="revise">Request changes</button>${route && route.reason !== "skipped" ? '<button class="secondary" value="retry_check">Retry browser check on this revision</button>' : ""}<button class="primary" value="approve">${icon("check")}Approve</button></div></form>`;
}
function approval(id) {
  const a = inbox().find(entry => entry.id === id);
  if (!a) return;
  if (!state.approvals) return detail(id, true);
  if(a.build) {
    modal(a.workflow.name,buildEvidence(a.build,esc)+`<form id="decision" data-id="${esc(id)}" data-head="${esc(a.build.head_sha)}">
      ${a.build.memory_enabled ? '<label>Note for future builds<textarea name="build_note" maxlength="2000"></textarea></label>' : ''}<button value="reject">Reject revision</button><button class="primary" value="approve">Approve revision</button></form>`,"approval");
    return;
  }
  const grade = a.grade;
  modal(a.workflow.name, `<div class="detail"><p>${esc(a.brief)}</p>
    ${checkHistory(a)}${reviewComparison(a.previous_review, a.attempt, a.evidence, grade, a.id, currentCheck(a))}
    ${a.template_id === "hermes-coding" && codingAvailable() ? '<section id="coding-session"></section>' : ""}
    <section><h3>Evidence for attempt ${a.attempt}</h3>${evidence({artifacts:a.evidence})}</section>
    ${grade ? `<p>${grade.passed} / ${grade.total} checks met · ${esc(grade.misses.join(" · "))}</p>` : ""}
    ${activityPanel(a)}${reviewForm(a, "")}</div>`, "approval");
  mountActivity($("[data-run-activity]"),a,api,esc);
  if ($("#coding-session")) disposeCoding = mountCoding($("#coding-session"), a, api, refresh);
}
let disposeCoding;
function detail(id, force = false, supplied = null) {
  const r = supplied || state.runs.find((v) => v.id === id) || olderPage?.runs.find((v) => v.id === id) || (historicalRun?.id === id ? historicalRun : null);
  if (!r) return;
  const identity = JSON.stringify(r);
  if (!force && runId === id && lastRun === identity) return;
  const pendingNote = runId === id ? document.querySelector("[data-coding-note]")?.value || "" : "";
  disposeCoding?.();
  const saved = runId === id ? $("#decision textarea")?.value || "" : "";
  runId = id;
  lastRun = identity;
  const canReview = r.status === "review" && r.reviewer === state.user.id;
  const figure =
    r.status === "review"
      ? "loupe"
      : r.status === "running"
        ? "relay"
        : r.status === "completed"
          ? "stack"
          : "branches";
  const review = canReview ? reviewForm(r, saved) : "";
  modal(
    r.workflow.name,
    `<div class="detail"><div class="run-summary"><div>${pill(r.status)}<p>${esc(r.brief)}</p><small class="metadata"><span>Attempt ${r.attempt} of ${r.workflow.max_attempts}</span> <span>Target ${esc(r.target)}</span></small></div><div class="run-art" aria-hidden="true"><div data-figure="${figure}" data-play="${r.status === "running"}"></div></div></div>
    <div class="detail-flow">${flow(r.workflow, r.cursor)}</div><dl class="ledger">${[
      ["Owner", r.owner],
      ["Reviewer", r.reviewer],
      ["Accounted", money(r.spent_cents)],
      ["Reserved", money(r.lease?.reserved_cents || 0)],
      ["Ceiling", money(r.workflow.budget_cents)],
    ]
      .map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`)
      .join("")}</dl>
    ${r.template_id === "hermes-coding" && codingAvailable() ? '<section id="coding-session"></section>' : ""}
    ${checkHistory(r)}${ownerReviewComparison(r)}
    ${activityPanel(r)}<section><h3>Outcome evidence</h3>${evidence(r)}${["hermes-coding","hermes-pr-review"].includes(r.template_id) ? '<button type="button" class="secondary" id="export-claude-brief">Download review brief for Claude Code</button>' : ""}</section>
    <section><h3>Evaluation</h3>${r.grades.length ? `<ul class="grades">${r.grades.map((g) => `<li>${icon(g.passed === g.total ? "check" : "alert")}<span class="metadata"><span>Attempt ${g.attempt}</span> <span>${g.passed} / ${g.total} checks met</span> ${g.misses.length ? `<span>${esc(g.misses.join(", "))}</span>` : ""}</span></li>`).join("")}</ul>` : '<p class="muted">No evaluation recorded yet.</p>'}</section>
    ${review}<details class="history"><summary>Execution history <span>${r.events.length}</span></summary><ol>${r.events.map((e) => `<li><strong>${esc(e.message)}</strong><small class="metadata"><time>${esc(stamp(e.at))}</time> <span>${esc(e.actor)}</span></small></li>`).join("")}</ol></details></div>`,
    "run",
  );
  mountActivity($("[data-run-activity]"),r,api,esc);
  const exportBrief = $("#export-claude-brief");
  if (exportBrief) exportBrief.onclick = () => {
    const last = r.artifacts.at(-1);
    const brief = [r.workflow.name, "Run " + r.id, "Request", r.brief,
      ...(last ? ["Evidence from attempt " + last.attempt, last.artifact.body] : [])].join("\n\n");
    const url = URL.createObjectURL(new Blob([brief], {type:"text/markdown;charset=utf-8"}));
    const link = document.createElement("a");
    link.href = url;
    link.download = "flywheel-review-" + r.id + ".md";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const coding = $("#coding-session");
  if (coding) disposeCoding = mountCoding(coding,r,api,refresh,pendingNote);
}
async function refresh() {
  if (!token()) {
    state = null;
    login();
    return;
  }
  if (busy || formBusy) return;
  busy = true;
  try {
    const requested = token();
    const fresh = await api("state");
    if (token() !== requested || formBusy) return;
    const changed = JSON.stringify(state) !== JSON.stringify(fresh);
    state = fresh;
    if (changed) render();
    else {
      reminder();
      refreshOutcomes?.();
    }
    if (runId && $("#modal").open) detail(runId);
    notice("");
  } catch (e) {
    notice(e.message);
  } finally {
    busy = false;
  }
}
$("#account").onclick = () =>
  modal(
    "Workspace account",
    `<p>Signed in as <strong>${esc(state.user.id)}</strong> with the ${esc(state.user.role)} role.</p><p class="hint">User budget ceiling ${money(state.user.budget_cents)}</p><div class="actions">${btn("signout", "Sign out", "", "secondary")}</div>`,
  );
let opener = null;
document.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.page) {
    navigate(b.dataset.page);
    document
      .querySelector(`[data-page="${b.dataset.page}"]`)
      ?.focus({ preventScroll: true });
    return;
  }
  if (b.id === "picker-toggle") {
    pickerOpen = !pickerOpen;
    $("#picker").dataset.open = String(pickerOpen);
    b.setAttribute("aria-expanded", String(pickerOpen));
    if (pickerOpen) $("#filter").focus();
    return;
  }
  if (b.dataset.template) {
    selectTemplate(b.dataset.template);
    return;
  }
  if (b.classList.contains("close")) {
    $("#modal").close();
    return;
  }
  const { action, id } = b.dataset;
  if (!action) return;
  e.preventDefault();
  if (!$("#modal").open) opener = b;
  if (action === "close") $("#modal").close();
  if (action === "launch") launch(id);
  if (action === "coding-worker" && codingAvailable() && canStart()) {
    modal("Configure Hermes worker", '<div id="worker-settings" role="region" aria-label="Worker settings">Loading worker settings…</div>', "worker");
    mountWorkerConfig($("#worker-settings"), api, options=>pickFolder(api, options));
  }
  if (action === "github-publisher" && codingAvailable() && canStart()) {
    modal("GitHub publishing", '<div id="publisher-settings">Loading publishing settings…</div>', "worker");
    mountPublishing($("#publisher-settings"), api);
  }
  if (action === "detail") detail(id, true);
  if (action === "approval") approval(id);
  if (action === "memory") showMemory(id);
  const panel = b.closest("[data-memory-template]");
  if (panel) {
    const template = panel.dataset.memoryTemplate;
    if (action === "memory-sources") showMemory(template, id);
    if (action === "memory-next") showMemory(template, panel.dataset.lesson || null, id);
    if (action === "memory-retire") {
      api("memory/" + encodeURIComponent(template) + "/" + id + "/retire", {})
        .then(() => showMemory(template)).catch(error => notice(error.message));
    }
  }
  if (action === "newer" || action === "older") changeHistory(action === "older");
  if (action === "import" || action === "edit") edit(id);
  if (action === "inbox") navigate("Approvals");
  if (action === "runs") navigate("Runs");
  if (action === "signout") {
    sessionStorage.removeItem("fw-token");
    state = null;
    page = "Workflows";
    selected = "delivery";
    query = "";
    login();
    notice("");
  }
});
$("#modal").addEventListener("close", () => {
  runId = null;
  historicalRun = null;
  designer = null;
  lastRun = "";
  $("#modal-body").replaceChildren();
  syncFigures();
  if (opener?.isConnected) opener.focus({ preventScroll: true });
  else if (state)
    document
      .querySelector('[aria-current="page"]')
      ?.focus({ preventScroll: true });
  opener = null;
});
document.addEventListener("submit", async (e) => {
  const form = e.target;
  e.preventDefault();
  if (form.id === "signin") {
    sessionStorage.setItem("fw-token", new FormData(form).get("token").trim());
    await refresh();
    return;
  }
  if (formBusy || !["launch", "import", "decision"].includes(form.id)) return;
  const fields = Object.fromEntries(new FormData(form)),
    action = e.submitter?.value;
  if (form.id === "decision" && ["revise","retry_check"].includes(action) && !fields.note.trim()) {
    $("#modal-error").textContent =
      "Add a reviewer note so the agent knows what to change.";
    form.elements.note.focus();
    return;
  }
  const controls = [...form.querySelectorAll("button")].filter(
    (b) => !b.disabled,
  );
  controls.forEach((b) => (b.disabled = true));
  formBusy = true;
  form.setAttribute("aria-busy", "true");
  if (e.submitter) e.submitter.dataset.busy = "true";
  try {
    let next, created, changedRun;
    if (form.id === "launch")
      next = (await api("runs", { template_id: form.dataset.id, ...fields,
        runtimes: Object.fromEntries([...form.querySelectorAll("[data-step-runtime]")].map(el=>[el.dataset.stepRuntime,el.value])) }))
        .id;
    if (form.id === "import")
      created = (await api("templates", designer())).id;
    if (form.id === "decision") {
      next = form.dataset.id;
      if(form.dataset.head) await api(`builds/${next}/decision`,{head_sha:form.dataset.head,note:form.elements.build_note?.value || "",decision:action==="approve"?"approved":"rejected"});
      else changedRun = await api(`runs/${next}/decision`, {
        attempt: Number(form.dataset.attempt),
        cursor: Number(form.dataset.cursor),
        decision: action,
        note: fields.note,
      });
    }
    state = await api("state");
    if (created) {
      selected = created;
      query = "";
      page = "Workflows";
    }
    render();
    if (changedRun && historicalRun?.id === next) historicalRun = changedRun;
    if (changedRun?.accepted && changedRun.status === "completed" && $("#coding-session")) {
      disposeCoding?.();
      modal("Approved coding run", '<section id="coding-session"></section>', "approval");
      disposeCoding = mountCoding($("#coding-session"), {id:next,attempt:Number(form.dataset.attempt)}, api, refresh);
    } else if (changedRun?.accepted) $("#modal").close();
    else if (next) detail(next, true, changedRun);
    else $("#modal").close();
  } catch (e) {
    $("#modal-error").textContent = e.message;
  } finally {
    formBusy = false;
    form.removeAttribute("aria-busy");
    controls.forEach((b) => {
      b.disabled = false;
      delete b.dataset.busy;
    });
  }
});
async function start() {
  try {
    mode = (await (await fetch("/mode")).json()).mode;
    $("#mode").textContent = `${mode} workspace`;
  } catch {
    $("#mode").textContent = "Workspace";
  }
  page = routePage();
  await refresh();
  setInterval(() => {
    if (token() && !document.hidden) refresh();
  }, 2200);
}
start();
