import { extensionCatalog, activityPanel, mountActivity } from "./assets/extensions.js";
import { codingAvailable, mountCoding, mountWorkerConfig } from "./assets/coding.js";
import { mountPublishing } from "./assets/publishing.js";
import { pickFolder } from "./assets/folder-picker.js";
import { mountMetrics } from "./assets/metrics.js";
import { mountHub } from "./assets/hub.js";
import { mountDesigner } from "./assets/designer.js";
import { mountOutcomes, readOutcomeRoute } from "./assets/outcomes.js";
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
const plainText = (value) =>
  String(value ?? "")
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/(^|\s)#{1,6}\s+/g, "$1")
    .replace(/(^|\s)>\s+/g, "$1")
    .replace(/(^|\s)([-*+]|\d+\.)\s+/g, "$1")
    .replace(/\*\*|__/g, "")
    .replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,;:!?]|$)/g, "$1$2")
    .replace(/\s+/g, " ")
    .trim();

/* A run's brief is the whole request, often thousands of characters of
   markdown. Its first real line is the subject someone wrote, so that is the
   headline. Headings, fences, rules and bare labels are skipped, but a short
   subject is still the subject, so no line is skipped for being short.
   Anything still too long is cut at a word boundary. */
const headline = (value, limit = 96) => {
  const subject = String(value ?? "")
    .split("\n")
    .map((line) => line.trim())
    .find(
      (line) =>
        line &&
        !/^#{1,6}\s/.test(line) &&
        !/^```/.test(line) &&
        !/^([-*_])\1{2,}$/.test(line) &&
        !(line.length <= 40 && /:$/.test(line)),
    );
  const base = plainText(subject ?? value);
  if (!base) return "";
  const stop = base.search(/[.!?](\s|$)/);
  const kept = stop > 30 && stop + 1 <= limit ? base.slice(0, stop + 1) : base;
  if (kept.length <= limit) return kept;
  /* A trailing bracket group is often the only thing telling two attempts of
     the same brief apart, so it survives the cut and the body gives way. The
     budget is the ellipsis, the space before the group, then the group. */
  const tail = (kept.match(/\s(\([^()]{1,40}\)|\[[^\[\]]{1,40}\])$/) || ["", ""])[1];
  const room = limit - 1 - (tail ? tail.length + 1 : 0);
  const cut = kept.slice(0, room);
  const space = cut.lastIndexOf(" ");
  const trimmed = space > room * 0.6 ? cut.slice(0, space) : cut;
  return `${trimmed.replace(/[\s,;:.\u2013\u2014-]+$/, "")}\u2026${tail ? ` ${tail}` : ""}`;
};

/* The full brief is the original request, so the panel renders a small subset
   of markdown: headings, bold, inline code, dash and bullet lists, fenced code.
   Everything is escaped first and the tags below are the only ones emitted, so
   a brief can never inject markup. */
const briefInline = (text) =>
  esc(text)
    .replace(/`([^`]+)`/g, '<code class="ibrief-inline">$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");

const briefHtml = (value) => {
  const text = String(value ?? "")
    .replace(/\r\n?/g, "\n")
    .replace(/([^\n])\s+(#{1,6})\s+/g, "$1\n$2 ")
    .replace(/([.!?:])\s+([-*+])\s+/g, "$1\n$2 ");
  const lines = text.split("\n");
  const out = [];
  let listOpen = false;
  const closeList = () => {
    if (listOpen) {
      out.push("</ul>");
      listOpen = false;
    }
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      closeList();
      const body = [];
      i += 1;
      while (i < lines.length && !/^\s*```/.test(lines[i])) {
        body.push(lines[i]);
        i += 1;
      }
      i += 1;
      out.push(`<pre class="ibrief-code"><code>${esc(body.join("\n"))}</code></pre>`);
      continue;
    }
    if (!line.trim()) {
      closeList();
      i += 1;
      continue;
    }
    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.*)$/);
    if (heading) {
      closeList();
      const level = heading[1].length <= 2 ? 4 : 5;
      out.push(`<h${level} class="ibrief-h">${briefInline(heading[2])}</h${level}>`);
      i += 1;
      continue;
    }
    const bullet = line.match(/^\s{0,3}[-*+]\s+(.*)$/);
    if (bullet) {
      if (!listOpen) {
        out.push('<ul class="ibrief-list">');
        listOpen = true;
      }
      out.push(`<li>${briefInline(bullet[1])}</li>`);
      i += 1;
      continue;
    }
    const body = [line];
    i += 1;
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^\s{0,3}#{1,6}\s+/.test(lines[i]) &&
      !/^\s{0,3}[-*+]\s+/.test(lines[i]) &&
      !/^\s*```/.test(lines[i])
    ) {
      body.push(lines[i]);
      i += 1;
    }
    closeList();
    out.push(`<p>${briefInline(body.join(" "))}</p>`);
  }
  closeList();
  return out.join("");
};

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
  left: "M20 12H5 m6-6-6 6 6 6",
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
  bell: "M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z M10 20.5a2 2 0 0 0 4 0",
  copy: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1 M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
  list: "M4 5h16v14H4z M9 5v14 M15 10l-2 2 2 2",
  panel: "M3 5h18v14H3z M3 9h18",
  gear: "M14.5 5.5a4 4 0 0 0-5 5L4 16l4 4 5.5-5.5a4 4 0 0 0 5-5l-2.5 2.5-2.5-.5-.5-2.5z",
  gauge: "M4 16a8 8 0 0 1 16 0 M12 16l4-5",
  x: "M6 6l12 12M18 6 6 18",
};
function icon(name) {
  return `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name] || paths.layers}"/></svg>`;
}
const glyph = (name, size = 16) =>
  `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="${paths[name] || paths.layers}"/></svg>`;

/* Sections: the shell's primary navigation. Pages fold into these. */
const navItems = [
  ["Runs", "Runs"],
  ["Workflows", "Workflows"],
  ["Workspace", "Workspace"],
  ["Outcomes", "Outcomes"],
  ["Insights", "Insights"],
];
const routeNames = {
  runs: "Runs",
  workflows: "Workflows",
  workspace: "Workspace",
  outcomes: "Outcomes",
  insights: "Insights",
  editor: "Editor",
  setup: "Setup",
  approvals: "Runs",
  "agent-hub": "Workflows",
  evaluation: "Insights",
  metrics: "Insights",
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
const stateTag = {
  queued: "Waiting for a runner",
  running: "Running",
  review: "Waiting for your sign-off",
  completed: "Completed",
  failed: "Failed",
  rejected: "Rejected",
  cancelled: "Stopped",
  budget_blocked: "Budget limit reached",
};
const catalog = {
  delivery: ["branch", "branches"],
  research: ["layers", "stack"],
  browser: ["browser", "loupe"],
  assisted: ["review", "relay"],
  "hermes-coding": ["agent", "exploded"],
  "hermes-pr-review": ["check", "hub"],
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
const clockOf = (t) =>
  new Date(t * 1000).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
const money = (c) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(
    c / 100,
  );
const now = () => Math.floor(Date.now() / 1000);
let state = null,
  mode = "",
  page = "Runs",
  tab = "",
  selected = "delivery",
  query = "",
  pickerOpen = false,
  runId = null,
  lastRun = "",
  runFilter = "all",
  listCollapsed = false,
  changesOpen = false,
  notesOpen = false,
  noteTab = "all",
  edRun = null,
  edPane = { explorer: true, terminal: true, agent: true },
  edFile = 0,
  insRange = 30,
  insChart = "chart",
  insWorkflow = "",
  busy = false,
  formBusy = false,
  repositories = null;
const token = () => sessionStorage.getItem("fw-token") || "";
/* Set when the console is told who we are without a token, by the gate in front of it. */
let gateUser = null;
const canStart = () => ["admin", "editor"].includes(state.user.role);
const hasIntake = () => Boolean(document.querySelector('meta[name="flywheel-extensions"]'));
async function loadRepositoryChoices() {
  const list = $("#workspace-repositories");
  if (!list || !hasIntake() || !canStart()) return;
  const session = token();
  try {
    const repos = await api("intake/repositories");
    repositories = repos;
    if (session === token()) list.replaceChildren(...repos.map(name => new Option(name, name)));
  } catch {
    if (session === token()) list.replaceChildren();
  }
}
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
const tip = (text) =>
  `<p class="note">${icon("alert")}<span>${esc(text)}</span></p>`;
const formToken = new URLSearchParams(location.hash.slice(1)).get("token");
if (formToken) {
  sessionStorage.setItem("fw-token", formToken);
  history.replaceState(null, "", location.pathname + location.search);
}
const activeTheme = () =>
  document.documentElement.dataset.theme === "light" ? "light" : "dark";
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
        theme: activeTheme(),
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
new MutationObserver(() => {
  for (const instance of figureInstances.values())
    instance.update({ theme: activeTheme() });
}).observe(document.documentElement, { attributeFilter: ["data-theme"] });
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
    /* The gate stopped naming us, so stop assuming it does: without this the poll keeps
       calling a rejected request and re-renders the login every couple of seconds. */
    gateUser = null;
    state = null;
    login();
  }
  if (!response.ok) throw Object.assign(new Error(value?.error || "Request failed"), {field:value?.field});
  return value;
}

/* ---------------------------------------------------------------- routing */
function parseRoute() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [name = "runs", id = ""] = raw.split("?")[0].split("/");
  if (readOutcomeRoute(location.hash)) return { page: "Outcomes", id: "" };
  const resolved = routeNames[name] || "Runs";
  return { page: resolved, id: decodeURIComponent(id || "") };
}
const hashFor = (name, id = "") =>
  "#/" + name.toLowerCase().replaceAll(" ", "-") + (id ? "/" + encodeURIComponent(id) : "");
function applyRoute() {
  const route = parseRoute();
  const name = location.hash.replace(/^#\/?/, "").split("?")[0].split("/")[0];
  page = route.page;
  if (name === "approvals") runFilter = "review";
  tab = name === "agent-hub" ? "hub" : name === "evaluation" ? "evaluation" : name === "metrics" ? "intake" : "";
  if (page === "Runs" && route.id) runId = route.id;
  if (page === "Editor" && route.id) edRun = route.id;
}

/* ------------------------------------------------------------------ shell */
function activeSection() {
  if (page === "Runs") return "Runs";
  if (page === "Workflows" || page === "Agent Hub") return "Workflows";
  if (page === "Insights" || page === "Evaluation" || page === "Metrics") return "Insights";
  return page;
}
function notifications() {
  if (!state) return [];
  const items = [];
  for (const r of inbox())
    items.push({
      group: "Approvals",
      tone: "warn",
      glyph: "review",
      title: `Owner sign-off: ${headline(r.brief, 80) || r.workflow.name}`,
      sub: `${r.workflow.name}, ${r.review_due && r.review_due <= now() ? "reminder due" : "waiting for you"}`,
      actions: [
        { label: "Review", action: "open-run", id: r.id, primary: true },
      ],
    });
  for (const r of state.runs.filter((v) => ["failed", "rejected", "budget_blocked"].includes(v.status)))
    items.push({
      group: "Errors",
      tone: "bad",
      glyph: "x",
      title: `${r.workflow.name} ${states[r.status].toLowerCase()}`,
      sub: `${headline(r.brief, 80) || "No brief"} · attempt ${r.attempt} · ${stamp(r.created_at)}`,
      actions: [
        { label: "Open run", action: "open-run", id: r.id },
      ],
    });
  const blocked = state.templates.filter((t) => !canLaunch(t.workflow));
  if (blocked.length)
    items.push({
      group: "Setup",
      tone: "",
      glyph: "gear",
      title: blocked.length === 1 ? "A workflow needs a runtime before it can run" : `${blocked.length} workflows need a runtime before they can run`,
      sub: blocked.map((t) => t.workflow.name).join(", "),
      actions: canStart() ? [{ label: "Open workflows", action: "open-workflows" }] : [],
    });
  for (const r of state.runs.filter((v) => v.status === "running" && v.workflow.budget_cents > 0 && v.spent_cents / v.workflow.budget_cents >= 0.8))
    items.push({
      group: "Budget",
      tone: "warn",
      glyph: "gauge",
      title: `${r.workflow.name} has used ${Math.round((r.spent_cents / r.workflow.budget_cents) * 100)}% of its ceiling`,
      sub: `${money(r.spent_cents)} of ${money(r.workflow.budget_cents)}, still running`,
      actions: [{ label: "Open run", action: "open-run", id: r.id }],
    });
  return items;
}
const noteGroups = { Approvals: "Waiting for your approval", Errors: "Errors", Setup: "Setup", Budget: "Budget" };
function renderNotes() {
  const panel = $("#notes");
  if (!panel) return;
  const all = notifications();
  panel.hidden = !notesOpen || !state;
  if (panel.hidden) return;
  const filters = [
    ["all", "All", all.length],
    ["Approvals", "Approvals", all.filter((n) => n.group === "Approvals").length],
    ["Errors", "Errors", all.filter((n) => n.group === "Errors").length],
    ["Setup", "Setup", all.filter((n) => n.group === "Setup").length],
    ["Budget", "Budget", all.filter((n) => n.group === "Budget").length],
  ];
  const shown = noteTab === "all" ? all : all.filter((n) => n.group === noteTab);
  const order = ["Approvals", "Errors", "Setup", "Budget"];
  const groups = order
    .map((g) => {
      const items = shown.filter((n) => n.group === g);
      if (!items.length) return "";
      return `<div class="ngh">${esc(noteGroups[g])}<span class="count">${items.length}</span></div>
      <ul class="nlist">${items
        .map(
          (n) => `<li class="ni"><span class="nicon ${n.tone}">${glyph(n.glyph, 13)}</span>
        <div class="nbody"><span class="ntitle">${esc(n.title)}</span><span class="nsub">${esc(n.sub)}</span>
        ${n.actions.length ? `<div class="nacts">${n.actions.map((a) => `<button type="button" class="btn btn-sm ${a.primary ? "btn-primary" : ""}" data-action="${a.action}" data-id="${esc(a.id || "")}">${esc(a.label)}</button>`).join("")}</div>` : ""}</div></li>`,
        )
        .join("")}</ul>`;
    })
    .join("");
  panel.innerHTML = `<div class="nhead"><h2>Needs attention</h2><span class="count">${all.length}</span>
      <button type="button" class="btn btn-ghost btn-icon" data-action="close-notes" aria-label="Close notifications" style="margin-left:auto;min-height:32px;min-width:32px;padding:6px">${glyph("x", 14)}</button></div>
    <div class="nfilters" role="tablist" aria-label="Filter notifications">${filters
      .map(([key, label, count]) => `<button type="button" class="seg ${noteTab === key ? "seg-on" : ""}" role="tab" aria-selected="${noteTab === key}" data-note-tab="${key}">${label}${count ? `<span class="count ${key === "Approvals" ? "count-warn" : key === "Errors" ? "count-bad" : ""}">${count}</span>` : ""}</button>`)
      .join("")}</div>
    ${groups || `<p class="nempty">Nothing needs attention.</p>`}
    <div class="nfoot"><button type="button" class="linkbtn" data-action="open-runs">All runs</button><span>Approvals stay here until you decide them</span></div>`;
}
function shell() {
  reminder();
  const nav = $("#nav");
  const html = state
    ? navItems
        .map(
          ([name, section]) =>
            `<button type="button" class="navlink" data-page="${name}" ${section === activeSection() ? 'aria-current="page"' : ""}>${name}${name === "Runs" && inbox().length ? ` <span class="count count-warn">${inbox().length}</span>` : ""}</button>`,
        )
        .join("")
    : "";
  if (nav && nav.dataset.markup !== html) {
    nav.innerHTML = html;
    nav.dataset.markup = html;
  }
  const settings = $("#settings");
  if (settings) {
    const current = page === "Setup";
    if (current) settings.setAttribute("aria-current", "page");
    else settings.removeAttribute("aria-current");
    settings.hidden = !state || !(hasIntake() && canStart());
  }
  $("#account").hidden = !state;
  $("#ws-user").textContent = state ? state.user.id : "";
  if (state) {
    $("#account").textContent = state.user.id.slice(0, 2).toUpperCase();
    $("#account").title = `${state.user.id} (${state.user.role})`;
    $("#workspace-switch").title = `${mode || "Workspace"} workspace · ${state.user.id} (${state.user.role})`;
  }
  const bell = $("#bell");
  if (bell) {
    const count = notifications().length;
    bell.hidden = !state;
    const badge = $("#bell-count");
    badge.hidden = !count;
    badge.textContent = count;
    bell.setAttribute("aria-label", count ? `Notifications, ${count} need attention` : "Notifications");
    bell.setAttribute("aria-expanded", String(notesOpen && Boolean(state)));
  }
  document.title = `${state ? (page === "Workflows" ? "Workflows" : page) : "Sign in"} | Flywheel`;
}
function reminder() {
  const due = state ? inbox().filter((r) => r.review_due <= now()) : [];
  const el = $("#nudge");
  if (!el) return;
  el.hidden = !due.length || page === "Runs";
  const html = el.hidden
    ? ""
    : `${icon("clock")}<span>${due.length} ${due.length === 1 ? "approval is" : "approvals are"} due.</span>${btn("inbox", "Open approvals")}`;
  if (el.innerHTML !== html) el.innerHTML = html;
}
function login() {
  $("#workspace-repositories")?.replaceChildren();
  olderPage = null;
  historyCursors.length = 0;
  historyRequest++;
  if ($("#modal").open) $("#modal").close();
  notesOpen = false;
  shell();
  renderNotes();
  $("#view").replaceChildren($("#login").content.cloneNode(true));
  syncFigures();
}

/* ------------------------------------------------------------------- runs */
function parsePatch(text) {
  const files = [];
  let cur = null;
  for (const line of String(text || "").split("\n")) {
    if (line.startsWith("diff --git ")) {
      const match = line.match(/diff --git a\/(.+?) b\/(.+)$/);
      cur = { path: match ? match[2] : line.slice(11).trim(), add: 0, del: 0, lines: [] };
      files.push(cur);
      continue;
    }
    if (!cur) continue;
    if (line.startsWith("index ") || line.startsWith("--- ") || line.startsWith("+++ ") || line.startsWith("@@")) {
      cur.lines.push({ t: line.startsWith("@@") ? "hunk" : "meta", s: line });
      continue;
    }
    if (line.startsWith("+")) { cur.add++; cur.lines.push({ t: "add", s: line }); continue; }
    if (line.startsWith("-")) { cur.del++; cur.lines.push({ t: "del", s: line }); continue; }
    if (line.startsWith(" ") || line === "") { cur.lines.push({ t: "ctx", s: line }); continue; }
    cur = null;
  }
  return {
    files,
    add: files.reduce((n, f) => n + f.add, 0),
    del: files.reduce((n, f) => n + f.del, 0),
  };
}
function patchOf(run) {
  for (const entry of [...(run.artifacts || [])].reverse()) {
    const body = entry.artifact?.body || "";
    const at = body.indexOf("diff --git");
    if (at >= 0) return { ...parsePatch(body.slice(at)), attempt: entry.attempt, step: entry.step };
  }
  return null;
}
function diffCode(file) {
  let oldNo = null, newNo = null, html = "";
  for (const line of file.lines) {
    if (line.t === "hunk") {
      const match = line.s.match(/@@ -(\d+)(?:,\d+)? \+(\d+)/);
      if (match) { oldNo = Number(match[1]); newNo = Number(match[2]); }
      html += `<div class="ln ln-h"><span></span><span></span><span></span><span>${esc(line.s)}</span></div>`;
      continue;
    }
    if (line.t === "meta") continue;
    if (line.t === "add") {
      html += `<div class="ln ln-a"><span></span><span>${newNo ?? ""}</span><span>+</span><span>${esc(line.s.slice(1))}</span></div>`;
      if (newNo != null) newNo++;
    } else if (line.t === "del") {
      html += `<div class="ln ln-r"><span>${oldNo ?? ""}</span><span></span><span>-</span><span>${esc(line.s.slice(1))}</span></div>`;
      if (oldNo != null) oldNo++;
    } else {
      html += `<div class="ln"><span>${oldNo ?? ""}</span><span>${newNo ?? ""}</span><span></span><span>${esc(line.s.slice(1))}</span></div>`;
      if (oldNo != null) oldNo++;
      if (newNo != null) newNo++;
    }
  }
  return html;
}
const filterLabels = { all: "All runs", review: "Needs review", running: "Running", failed: "Failed" };
const visibleRuns = () => {
  const list = olderPage?.runs ?? state.runs;
  return historicalRun && !list.some((r) => r.id === historicalRun.id) ? [historicalRun, ...list] : list;
};
function filterRuns(runs) {
  const q = query.trim().toLocaleLowerCase();
  return runs.filter((r) => {
    const status = runFilter === "failed"
      ? ["failed", "rejected", "budget_blocked"].includes(r.status)
      : runFilter === "all" || r.status === runFilter;
    if (!status) return false;
    if (!q) return true;
    return [r.workflow.name, r.brief, r.owner, r.reviewer, r.id]
      .join(" ")
      .toLocaleLowerCase()
      .includes(q);
  });
}
function currentRun(list) {
  const runs = list || filterRuns(visibleRuns());
  /* The run you are looking at stays in the inspector even when the current
     filter no longer matches it - approving a run from Approvals must not swap
     the pane to the next one before you have seen the result. */
  return runs.find((r) => r.id === runId) || (runId && visibleRuns().find((r) => r.id === runId)) || runs[0] || null;
}
function stepState(run, index) {
  const cursor = run.cursor ?? 0;
  const step = run.workflow.steps[index];
  if (index < cursor) return "done";
  if (index > cursor) return "";
  if (run.status === "review" && step?.kind === "approval") return "now";
  if (["failed", "rejected", "budget_blocked", "cancelled"].includes(run.status)) return "failed";
  return "now";
}
function stepNote(run, index) {
  const step = run.workflow.steps[index];
  const status = stepState(run, index);
  if (status === "done") {
    if (step.kind === "evaluate") {
      const grade = [...(run.grades || [])].reverse().find((g) => g.attempt === run.attempt);
      return grade ? `${grade.passed} of ${grade.total} checks passed` : "Checks recorded";
    }
    if (step.kind === "approval") return "Signed off";
    return "Completed";
  }
  if (status === "failed") return run.status === "rejected" ? "Rejected" : states[run.status] || "Stopped";
  if (step?.kind === "approval") return run.status === "review" ? "Waiting for you" : "Waiting for review";
  if (run.status === "queued") return "Waiting for a runner";
  return "Running";
}
function listPane(runs, current) {
  const counts = {
    all: visibleRuns().length,
    review: visibleRuns().filter((r) => r.status === "review").length,
    running: visibleRuns().filter((r) => r.status === "running").length,
    failed: visibleRuns().filter((r) => ["failed", "rejected", "budget_blocked"].includes(r.status)).length,
  };
  const collapsed = listCollapsed;
  return `<aside class="listpane" data-collapsed="${collapsed}" aria-label="Run list">
    ${collapsed
      ? `<div class="rail">
          <button type="button" class="btn btn-ghost btn-icon" data-action="expand-list" aria-label="Show run list" aria-expanded="false">${glyph("list", 18)}</button>
          <span class="rail-sep" aria-hidden="true"></span>
          ${runs.slice(0, 14).map((r) => `<button type="button" class="dotbtn ${r.id === current?.id ? "dotbtn-on" : ""}" data-run="${esc(r.id)}" aria-label="${esc(r.workflow.name)}, ${esc(states[r.status])}${r.id === current?.id ? ", open" : ""}" ${r.id === current?.id ? 'aria-current="page"' : ""}><span class="sdot ${esc(r.status)}"></span></button>`).join("")}
        </div>`
      : `<div class="listhead">
          <div class="listhead-top">
            <h1>Runs</h1>
            ${canStart() ? `<a class="btn btn-primary" href="${hashFor("Workflows")}">${glyph("plus", 14)}Start run</a>` : ""}
            <button type="button" class="btn btn-ghost btn-icon" data-action="collapse-list" aria-label="Collapse run list" aria-expanded="true">${glyph("list", 18)}</button>
          </div>
          <div class="tabs" role="tablist" aria-label="Run views">
            ${["all", "review", "running", "failed"].map((key) => `<button type="button" class="seg ${runFilter === key ? "seg-on" : ""}" role="tab" aria-selected="${runFilter === key}" data-run-filter="${key}">${key === "all" ? "All" : key === "review" ? "Needs review" : key === "running" ? "Running" : "Failed"}${counts[key] ? `<span class="count ${key === "review" ? "count-warn" : key === "failed" ? "count-bad" : ""}">${counts[key]}</span>` : ""}</button>`).join("")}
          </div>
          <label class="searchbox">${glyph("search", 15)}<span class="sr-only">Search runs</span>
            <input id="run-search" type="search" placeholder="Search runs" value="${esc(query)}" aria-label="Search runs">
          </label>
        </div>
        <div class="runlist" role="list">
          ${runs.length
            ? runs.map((r) => `<button type="button" role="listitem" class="runrow ${r.id === current?.id ? "runrow-on" : ""}" data-run="${esc(r.id)}" ${r.id === current?.id ? 'aria-current="page"' : ""}>
                <span class="runrow-meta"><span class="sdot ${esc(r.status)}"></span>${esc(r.workflow.name)}<time datetime="${new Date(r.created_at * 1000).toISOString()}">${esc(clockOf(r.created_at))}</time></span>
                <span class="runrow-title">${esc(headline(r.brief) || r.workflow.name)}</span>
              </button>`).join("")
            : `<p class="listnote">No runs match this view.</p>`}
        </div>
        ${olderPage || (olderPage ?? state).before
          ? `<div class="listfoot">${olderPage ? btn("newer", "Newer") : ""}${(olderPage ?? state).before ? btn("older", "Older") : ""}</div>`
          : ""}
        <p class="listnote">Collapse the list to give the run the full width. Your filter and place in the list stay put.</p>`}
  </aside>`;
}

function budgetCard(run) {
  const ceiling = run.workflow.budget_cents || 0;
  const spent = run.spent_cents || 0;
  const reserved = run.lease?.reserved_cents || 0;
  const pct = (n) => (ceiling ? Math.min(100, Math.round((n / ceiling) * 100)) : 0);
  return `<section class="card rail-card" aria-labelledby="h-budget">
    <h3 id="h-budget">Budget</h3>
    <div style="display:flex;align-items:baseline;gap:8px"><span class="mono" style="font-size:20px;font-weight:500">${money(spent)}</span><span style="font-size:13px;color:var(--muted)">of ${money(ceiling)} ceiling</span></div>
    <div class="budget-bar" aria-hidden="true"><span style="width:${pct(spent)}%"></span>${reserved ? `<span class="reserved" style="width:${pct(reserved)}%"></span>` : ""}</div>
    <dl class="ledger-grid">
      <dt>Accounted</dt><dd>${money(spent)}</dd>
      <dt>Reserved</dt><dd>${money(reserved)}</dd>
      <dt>Attempt</dt><dd class="plain">${run.attempt} of ${run.workflow.max_attempts}</dd>
      <dt>Reviewer</dt><dd class="plain">${esc(run.reviewer)}</dd>
      <dt>Owner</dt><dd class="plain">${esc(run.owner)}</dd>
    </dl>
  </section>`;
}
function signOffCard(run) {
  const canReview = run.status === "review" && run.reviewer === state.user.id;
  const rework = run.workflow.rework_from ?? 0;
  return `<form class="card rail-card signoff" id="decision" data-id="${esc(run.id)}" data-attempt="${run.attempt}" data-cursor="${run.cursor}" aria-label="Owner sign-off">
    <h3>Owner sign-off</h3>
    <p>${canReview
      ? `Approving finishes the run and keeps the result. Requesting changes starts attempt ${run.attempt + 1} from step ${rework + 1}.`
      : `Only the assigned reviewer, ${esc(run.reviewer)}, can decide this attempt.`}</p>
    <label class="field"><span>Note for the agent</span>
      <textarea name="note" rows="2" maxlength="2000" placeholder="Optional. Say what to change." ${canReview ? "" : "disabled"}>${esc(savedNote(run))}</textarea>
    </label>
    <div class="decide">
      <button type="submit" class="btn btn-primary" value="approve" ${canReview ? "" : "disabled"}>${glyph("check", 15)}Approve and finish</button>
      <button type="submit" class="btn" value="revise" ${canReview ? "" : "disabled"}>Request changes</button>
    </div>
    <div class="decide decide-end">
      <button type="submit" class="btn btn-ghost btn-sm" value="reject" ${canReview ? "" : "disabled"} style="color:var(--red);flex:0 0 auto">Reject</button>
    </div>
  </form>`;
}
let noteDraft = { id: "", value: "" };
function savedNote(run) {
  return noteDraft.id === run.id ? noteDraft.value : "";
}
function evidenceCard(run) {
  return `<section class="card card-pad" id="evidence" aria-labelledby="h-evidence">
    <h3 id="h-evidence">Outcome evidence</h3>
    <div class="evidence-list">${evidence(run)}</div>
    ${["hermes-coding", "hermes-pr-review"].includes(run.template_id) ? `<div><button type="button" class="btn" id="export-claude-brief">${glyph("doc", 15)}Download review brief for Claude Code</button></div>` : ""}
  </section>`;
}
function patchCard(run) {
  const patch = patchOf(run);
  if (!patch || !patch.files.length) return "";
  return `<section class="card" id="patch" aria-labelledby="h-patch" style="overflow:hidden">
    <div style="display:flex;align-items:baseline;gap:12px;padding:18px 16px 12px">
      <h3 id="h-patch" class="card-h">Patch</h3>
      <span class="mono" style="font-size:12.5px"><span class="add">+${patch.add}</span> <span class="del">−${patch.del}</span></span>
      <button type="button" class="linkbtn" data-action="toggle-changes" style="margin-left:auto;font-size:13.5px">Open in changes panel</button>
    </div>
    <div class="table-scroll" style="overflow-x:auto">
      <table class="patch-table">
        <thead><tr><th scope="col">File</th><th scope="col" style="width:15%">Added</th><th scope="col" style="width:15%">Removed</th></tr></thead>
        <tbody>${patch.files.map((f) => `<tr><td><span class="mono" style="font-size:12.5px">${esc(f.path)}</span></td><td><span class="mono" style="font-size:12.5px;color:var(--green)">+${f.add}</span></td><td><span class="mono" style="font-size:12.5px;color:var(--red)">−${f.del}</span></td></tr>`).join("")}</tbody>
      </table>
    </div>
  </section>`;
}
function evaluationCard(run) {
  if (!run.grades?.length) return "";
  return `<section class="card card-pad" aria-labelledby="h-eval">
    <h3 id="h-eval">Evaluation</h3>
    <ul style="list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px">
      ${run.grades.map((g) => `<li style="display:flex;gap:10px;align-items:flex-start;font-size:14px">
        <span style="color:${g.passed === g.total ? "var(--green)" : "var(--amber)"};flex:none">${glyph(g.passed === g.total ? "check" : "alert", 15)}</span>
        <span>Attempt ${g.attempt} · ${g.passed} / ${g.total} checks met${g.misses.length ? ` · <span style="color:var(--amber)">${esc(g.misses.join(", "))}</span>` : ""}</span>
      </li>`).join("")}
    </ul>
  </section>`;
}
function elapsedOf(run) {
  const last = (run.events || []).at(-1)?.at ?? (["running", "queued"].includes(run.status) ? now() : run.created_at);
  const seconds = Math.max(0, last - run.created_at);
  const minutes = Math.floor(seconds / 60);
  return minutes >= 60 ? `${Math.floor(minutes / 60)}h ${minutes % 60}m` : `${minutes}m ${seconds % 60}s`;
}
function inspector(run) {
  if (!run)
    return `<div class="insp"><div class="page" style="padding:40px 32px"><div class="card card-pad" style="max-width:560px">
      <h3>No run selected</h3><p style="color:var(--muted);margin:0;font-size:14px;line-height:1.6">Runs appear here as soon as a workflow starts. Open a workflow to configure and start one.</p>
      <div><a class="btn btn-primary" href="${hashFor("Workflows")}">Open workflows</a></div></div></div></div>`;
  const list = filterRuns(visibleRuns());
  const index = list.findIndex((r) => r.id === run.id);
  const patch = patchOf(run);
  const canReview = run.status === "review" && run.reviewer === state.user.id;
  return `<section class="insp" aria-label="Run">
    <div class="insp-head">
      <div class="crumbs">
        <a href="#/runs">Runs</a><span class="sep" aria-hidden="true">/</span>
        <span>${esc(filterLabels[runFilter] || "Runs")}</span><span class="sep" aria-hidden="true">/</span>
        <span aria-current="page">${esc(run.workflow.name)}, attempt ${run.attempt} of ${run.workflow.max_attempts}</span>
        <div class="insp-tools">
          <button type="button" class="btn" data-action="toggle-changes" aria-pressed="${changesOpen}">
            ${glyph("doc", 15)}Changes${patch ? `<span class="mono" style="font-size:12px"><span class="add">+${patch.add}</span> <span class="del">−${patch.del}</span></span>` : ""}
          </button>
          <span class="tool-sep" aria-hidden="true"></span>
          <span style="font-size:12.5px;color:var(--muted)">${index + 1} of ${list.length}</span>
          <button type="button" class="btn btn-icon" data-action="prev-run" aria-label="Previous run" ${index <= 0 ? "disabled" : ""}>${glyph("left", 16)}</button>
          <button type="button" class="btn btn-icon" data-action="next-run" aria-label="Next run" ${index >= list.length - 1 ? "disabled" : ""}>${glyph("right", 16)}</button>
          <button type="button" class="btn btn-icon" data-action="copy-link" aria-label="Copy link to this run">${glyph("copy", 16)}</button>
        </div>
      </div>
      <h2 class="ititle">${esc(headline(run.brief, 140) || run.workflow.name)}</h2>
      <div class="insp-meta">
        <span class="state-tag ${esc(run.status)}"><span class="sdot ${esc(run.status)}"></span>${esc(stateTag[run.status] || states[run.status] || run.status)}</span>
        <span>Started by ${esc(run.owner)} at <span class="mono" style="font-size:12px">${esc(clockOf(run.created_at))}</span></span>
        <span>${esc(run.target)}</span>
        <span class="mono" style="font-size:12px">${esc(run.id)}</span>
      </div>
      ${run.brief ? `<details class="ibrief">
        <summary>Full brief</summary>
        <div class="ibrief-text">${briefHtml(run.brief)}</div>
      </details>` : ""}
    </div>
    <div class="ib">
      <div class="ib-steps">
        <ol class="steps" aria-label="Workflow steps">
          ${run.workflow.steps.map((step, i) => {
            const status = stepState(run, i);
            return `<li class="step ${status}" ${i === (run.cursor ?? 0) ? 'aria-current="step"' : ""}>
              <span class="step-kicker"><span class="step-mark">${status === "done" ? glyph("check", 10) : i + 1}</span>Step ${i + 1}, ${esc(step.kind)}</span>
              <span class="step-name">${esc(step.name)}</span>
              <span class="step-note ${status}">${esc(stepNote(run, i))}</span>
            </li>`;
          }).join("")}
        </ol>
        <nav class="toc" aria-label="On this run">
          <a href="#trace" class="tocl tocl-on">Agent trace</a>
          <a href="#evidence" class="tocl">Evidence</a>
          ${patch ? '<a href="#patch" class="tocl">Patch</a>' : ""}
        </nav>
      </div>
      <div class="ib-main">
        <section id="trace" style="display:flex;flex-direction:column;gap:14px">
          <div class="trace-head">
            <h3>Agent trace</h3>
            <div class="tabs" role="tablist" aria-label="Filter trace" hidden></div>
          </div>
          <div class="trace-sum">
            <span><b>${esc(elapsedOf(run))}</b> elapsed</span>
            <span><b>${run.workflow.steps.length}</b> steps</span>
            <span><b>${run.attempt}</b> attempt</span>
            <span><b>${money(run.spent_cents)}</b> accounted</span>
          </div>
          ${activityPanel()}
        </section>
        ${evidenceCard(run)}
        ${patchCard(run)}
        ${evaluationCard(run)}
        ${run.template_id === "hermes-coding" && codingAvailable() ? '<section class="card card-pad" id="coding-session" aria-label="Coding session"></section>' : ""}
      </div>
      <div class="ib-rail">
        ${canReview || run.status === "review" ? signOffCard(run) : ""}
        ${budgetCard(run)}
      </div>
    </div>
  </section>`;
}
function changesPanel(run) {
  const patch = patchOf(run);
  const dirs = new Map();
  for (const file of patch?.files || []) {
    const at = file.path.lastIndexOf("/");
    const dir = at > 0 ? file.path.slice(0, at) : "";
    if (!dirs.has(dir)) dirs.set(dir, []);
    dirs.get(dir).push(file);
  }
  const active = patch?.files?.[edFile] || null;
  return `<aside class="ide" aria-label="Changes">
    <div class="ide-head">
      <h2>Changes</h2>
      ${patch ? `<span class="ide-ref">${glyph("branch", 13)}<span class="mono" style="font-size:12px;color:var(--text)">attempt ${patch.attempt}</span> into <span class="mono" style="font-size:12px;color:var(--text)">${esc(run.workflow.name)}</span></span>` : ""}
      <div class="ide-tools">
        <button type="button" class="btn btn-ghost btn-icon" data-action="toggle-changes" aria-label="Hide changes panel">${glyph("x", 14)}</button>
      </div>
    </div>
    ${patch && patch.files.length
      ? `<div class="ide-body">
          <nav class="wtree" aria-label="Changed files">
            <div style="display:flex;align-items:center;gap:2px;padding:8px 8px 4px">
              <span class="seg seg-on" style="padding:6px 8px;font-size:12px">Changed <span class="count">${patch.files.length}</span></span>
            </div>
            <ul class="tree">
              ${[...dirs.entries()].map(([dir, files]) => dir
                ? `<li><span class="tr" style="color:var(--text)">${glyph("doc", 14)}${esc(dir)}</span>
                    <ul class="tree">${files.map((f) => {
                      const index = patch.files.indexOf(f);
                      return `<li><button type="button" class="tr ${index === edFile ? "tr-on" : ""} tr-ch" data-file="${index}" ${index === edFile ? 'aria-current="true"' : ""} style="padding-left:26px">${glyph("doc", 14)}${esc(f.path.slice(dir.length + 1))}<span class="mono" style="margin-left:auto;font-size:11px"><span class="add">+${f.add}</span> <span class="del">−${f.del}</span></span><span class="st" aria-label="Modified">M</span></button></li>`;
                    }).join("")}</ul></li>`
                : files.map((f) => {
                    const index = patch.files.indexOf(f);
                    return `<li><button type="button" class="tr ${index === edFile ? "tr-on" : ""} tr-ch" data-file="${index}" ${index === edFile ? 'aria-current="true"' : ""}>${glyph("doc", 14)}${esc(f.path)}<span class="mono" style="margin-left:auto;font-size:11px"><span class="add">+${f.add}</span> <span class="del">−${f.del}</span></span><span class="st" aria-label="Modified">M</span></button></li>`;
                  }).join("")).join("")}
            </ul>
            <div class="wtree-foot">
              <span>Recorded for attempt ${patch.attempt}</span>
              <span class="mono">${esc(run.id)}</span>
              <span>Files come from the run's returned patch.</span>
            </div>
          </nav>
          <div class="diff-pane">
            <div class="ftabs" role="tablist" aria-label="Open files">
              ${patch.files.map((f, i) => `<button type="button" role="tab" aria-selected="${i === edFile}" class="tab ${i === edFile ? "tab-on" : ""}" data-file="${i}">${esc(f.path.split("/").pop())}<span class="st">M</span></button>`).join("")}
            </div>
            ${active
              ? `<div class="diff-meta"><span class="mono" style="font-size:12px">${esc(active.path)}</span><span class="mono" style="font-size:12px"><span class="add">+${active.add}</span> <span class="del">−${active.del}</span></span>
                  <label><input type="checkbox" data-viewed="${edFile}"> Viewed</label></div>
                <div class="code" role="region" aria-label="Diff of ${esc(active.path)}">${diffCode(active)}</div>`
              : ""}
            <div class="diff-foot">
              <span>${patch.files.length} files changed</span>
              <span class="mono" style="font-size:12px"><span class="add">+${patch.add}</span> <span class="del">−${patch.del}</span></span>
              <span>From attempt ${patch.attempt}</span>
            </div>
          </div>
        </div>`
      : `<p class="empty-panel">This run has no recorded patch. A patch appears here when the agent returns one as evidence.</p>`}
  </aside>`;
}
function runsView() {
  const runs = filterRuns(visibleRuns());
  const current = currentRun(runs);
  if (current && current.id !== runId) runId = current.id;
  return `<div class="runs">
    ${listPane(runs, current)}
    ${inspector(current)}
    ${changesOpen && current ? changesPanel(current) : ""}
  </div>`;
}

/* -------------------------------------------------------------- workflows */
function heading(title, subtitle, action = "") {
  return `<header class="page-head"><div><h1>${title}</h1>${subtitle ? `<p>${esc(subtitle)}</p>` : ""}</div>${action}</header>`;
}
function templateList() {
  return `<section class="wf-list" aria-label="Templates">
    <div class="wf-list-head"><h2>Templates</h2><span class="count">${state.templates.length}</span></div>
    <label class="searchbox">${glyph("search", 15)}<span class="sr-only">Search templates</span>
      <input id="filter" type="search" placeholder="Search templates" value="${esc(query)}" aria-label="Search templates">
    </label>
    <div class="tpls" role="list">
      ${(matching().length
        ? matching()
        : [{ none: true }]
      ).map((t) => {
        if (t.none) return '<p class="listnote">No matching templates.</p>';
        const [glyphName] = styleFor(t.id);
        const ready = canLaunch(t.workflow);
        return `<button type="button" role="listitem" class="tpl ${t.id === selected ? "tpl-on" : ""}" data-template="${esc(t.id)}" aria-pressed="${t.id === selected}">
          <span class="ico">${glyph(glyphName, 16)}</span>
          <span class="tpl-text"><strong>${esc(t.workflow.name)}</strong><small class="${ready ? "" : "warn"}">${t.workflow.steps.length} steps${ready ? "" : ", setup needed"}</small></span>
        </button>`;
      }).join("")}
    </div>
  </section>`;
}
function runtimesFor(step) {
  return ["hermes-coding", "hermes-pr-review"].includes(step.adapter)
    ? [step.adapter]
    : [...new Set([step.adapter, "hermes", "pi", "opencode", ...Object.keys(state.adapters)])];
}
function configureForm(t) {
  const w = t.workflow;
  const needs = missing(w);
  const workerSetup = codingAvailable() && w.steps.some((s) => ["hermes-coding", "hermes-pr-review"].includes(s.adapter));
  const workerNeeded = workerSetup && needs.some((id) => ["hermes-coding", "hermes-pr-review"].includes(id));
  const reviewers = [...state.reviewers].sort((a, b) => Number(b === state.user.id) - Number(a === state.user.id));
  const note = workerNeeded
    ? "Configure a Hermes worker to enable this workflow."
    : needs.length
      ? `Register ${needs.join(", ")}${needs.includes("hermes-coding") ? " with the coding profile" : " or choose an available runtime"} before starting.`
      : !canFund(w)
        ? "A runtime exceeds its step ceiling. Select an eligible runtime or customize the ceiling."
        : "";
  if (t.id === "hermes-pr-review" && codingAvailable()) {
    return `<div class="wf-form"><div class="wf-form-head"><h3>Configure run</h3></div>
      <div class="wf-grid"><div class="wf-col"><p style="margin:0;font-size:14px;line-height:1.6;color:var(--muted)">Pull request review starts from a pull request in work intake, so the run is tied to the PR it reviews.</p>
      <div><a class="btn btn-primary" href="/intake?workflow=hermes-pr-review&source=pr_review">${glyph("play", 14)}Open work intake</a></div></div></div></div>`;
  }
  if (w.steps.some((s) => s.adapter === "pilot-native")) {
    return `<div class="wf-form"><div class="wf-form-head"><h3>Configure run</h3></div>
      <div class="wf-grid"><div class="wf-col"><p style="margin:0;font-size:14px;line-height:1.6;color:var(--muted)">This workflow builds from a Jira defect. Choose the defect and confirm its criteria in work intake.</p>
      <div><a class="btn btn-primary" href="/intake?workflow=${encodeURIComponent(t.id)}">${glyph("play", 14)}Open work intake</a></div></div></div></div>`;
  }
  const startable = canStart();
  return `<form class="wf-form" id="launch" data-id="${esc(t.id)}" aria-label="Configure run">
    <div class="wf-form-head"><h3>Configure run</h3><span>Changes here stay with this workflow until you start or clear them.</span></div>
    <div class="wf-grid">
      <div class="wf-col">
        <label class="field"><span>Run brief</span>
          <textarea name="brief" rows="6" maxlength="8000" placeholder="Describe the outcome you need…" required></textarea>
          <small style="color:var(--muted);font-size:12.5px">Describe the outcome you need. The agent turns this into a change proposal.</small>
        </label>
        <div class="wf-two">
          <label class="field"><span>Execution target</span>
            <select name="target" class="ctl">${state.user.has_central !== false ? '<option value="central">Central runner</option>' : ""}${state.user.has_runner ? '<option value="local">My local runner</option>' : ""}${state.user.has_cloud ? '<option value="fargate">AWS Fargate</option>' : ""}</select>
          </label>
          <label class="field"><span>Assigned reviewer</span>
            <select name="reviewer" class="ctl">${reviewers.map((u) => `<option>${esc(u)}</option>`).join("")}</select>
          </label>
        </div>
        ${w.memory ? `<p style="margin:0;font-size:13px;line-height:1.5;color:var(--muted)">${state.memory_available ? "This workflow can use lessons from completed runs. Reviewer notes and corrected rubric failures can become lessons." : "The memory service is offline. This run can proceed without recalled lessons."}</p>` : ""}
      </div>
      <div class="wf-col">
        <div style="display:flex;align-items:baseline;justify-content:space-between"><span style="font-size:13px;font-weight:500">Steps and runtimes</span><span style="font-size:12.5px;color:var(--muted)">Set per step</span></div>
        <table class="steps-t">
          <thead><tr><th scope="col" style="width:50%">Step</th><th scope="col" style="width:30%">Runtime</th><th scope="col" style="width:20%">Ceiling</th></tr></thead>
          <tbody>${w.steps.map((s, i) => {
            if (s.kind !== "agent")
              return `<tr><th scope="row" style="text-align:left;font-weight:400"><div class="step-cell"><span>${i + 1} ${esc(s.kind)}</span><strong>${esc(s.name)}</strong></div></th><td><span style="font-size:13px;color:var(--muted)">${s.kind === "approval" ? "Person" : "Rubric"}</span></td><td><span class="mono" style="font-size:12.5px;color:var(--muted)">$0.00</span></td></tr>`;
            const names = { hermes: "Hermes", pi: "Pi", opencode: "OpenCode", demo: "Demo" };
            const options = runtimesFor(s).map((key) => {
              const registered = Object.hasOwn(state.adapters, key);
              const fits = registered && state.adapters[key] <= s.ceiling_cents;
              return `<option value="${esc(key)}" ${key === s.adapter ? "selected" : ""} ${fits ? "" : "disabled"}>${esc(names[key] || key)}${!registered ? " (setup required)" : !fits ? " (exceeds ceiling)" : ""}</option>`;
            }).join("");
            return `<tr><th scope="row" style="text-align:left;font-weight:400"><div class="step-cell"><span>${i + 1} agent</span><strong>${esc(s.name)}</strong></div></th><td><select class="ctl" data-step-runtime="${i}" aria-label="Runtime for step ${i + 1}">${options}</select></td><td><span class="mono" style="font-size:12.5px">${money(s.ceiling_cents)}</span></td></tr>`;
          }).join("")}</tbody>
        </table>
        ${note ? tip(note) : ""}
        ${workerSetup && startable ? `<div><button type="button" class="btn" data-action="coding-worker">${glyph("gear", 15)}${workerNeeded ? "Configure worker" : "Worker settings"}</button></div>` : ""}
        <div id="coding-setup-slot"></div>
      </div>
    </div>
    <div class="wf-foot">
      <dl class="wf-totals">
        <div><dt>Run ceiling</dt><dd>${money(w.budget_cents)}</dd></div>
        <div><dt>Attempt limit</dt><dd>${w.max_attempts}</dd></div>
      </dl>
      <div class="wf-actions">
        <button type="reset" class="btn btn-ghost">Clear</button>
        <button type="submit" class="btn btn-primary" ${startable && !note ? "" : "disabled"} ${note ? 'aria-describedby="wf-note"' : ""}>${glyph("play", 14)}Start run</button>
      </div>
    </div>
  </form>`;
}
function lastRunOf(t) {
  return (state.runs || []).find((r) => r.template_id === t.id) || null;
}
function workflowsView() {
  if (tab === "hub") {
    return `<div class="page">${heading("Prompts and skills", "Manage the prompts and skills available to workflow authors.",
      canStart() ? btn("import", glyph("plus", 15) + "Create workflow", "", "secondary") : "")}<div id="agent-hub" aria-label="Agent Hub resources">Loading resources…</div></div>`;
  }
  const t = state.templates.find((x) => x.id === selected) || state.templates[0];
  if (!t) return `<div class="page">${heading("Workflows", "")}<div class="card card-pad"><h3>No workflows yet</h3><p style="margin:0;color:var(--muted);font-size:14px">Create one to start running work.</p></div></div>`;
  selected = t.id;
  const last = lastRunOf(t);
  return `<div class="page" style="padding-bottom:0">
      <header class="page-head" style="align-items:center">
        <h1>Workflows</h1>
        <div class="tabs" role="tablist" aria-label="Workflow views">
          <button type="button" class="seg seg-on" role="tab" aria-selected="true" data-wf-tab="library">Library</button>
          <button type="button" class="seg" role="tab" aria-selected="false" data-wf-tab="hub">Prompts and skills</button>
        </div>
        <div class="actions">${canStart() ? btn("import", glyph("plus", 15) + "Create workflow", "", "secondary") : ""}</div>
      </header>
    </div>
    <main class="wf">
      ${templateList()}
      <section class="wf-detail" aria-label="${esc(t.workflow.name)}">
        <div class="wf-detail-head">
          <div><h2 id="selected-name">${esc(t.workflow.name)}</h2><p>${esc(t.workflow.description)}</p></div>
          <div style="display:flex;gap:8px">${canStart() ? btn("edit", "Customize", t.id, "secondary") : ""}</div>
        </div>
        ${configureForm(t)}
        ${last ? `<div class="wf-last"><span>Last run of this workflow</span><a href="${hashFor("Runs", last.id)}">${esc(headline(last.brief, 72) || last.workflow.name)}</a>
          <span class="state-tag ${esc(last.status)}" style="font-size:13px"><span class="sdot ${esc(last.status)}"></span>${esc(states[last.status])}</span>
          <span class="mono" style="font-size:12px;color:var(--muted)">${esc(clockOf(last.created_at))}</span></div>` : ""}
      </section>
    </main>`;
}
function matching() {
  const q = query.trim().toLocaleLowerCase();
  return state.templates.filter((t) => t.workflow.name.toLocaleLowerCase().includes(q));
}
function selectTemplate(id) {
  const t = state.templates.find((x) => x.id === id);
  if (!t) return;
  selected = id;
  query = "";
  render();
  document.querySelector(`[data-template="${CSS.escape(id)}"]`)?.focus({ preventScroll: true });
}

/* -------------------------------------------------------------- workspace */
function workspaceView() {
  const repos = repositories || [];
  const active = (state.runs || []).filter((r) => ["running", "review", "queued"].includes(r.status));
  return `<div class="page">
    <section class="ws-hero">
      <div>
        <h1>Workspace</h1>
        <p>The repositories your runs can read and change, and the worktrees each run works in. The home repository stays clean while an agent edits.</p>
      </div>
      <div class="ws-actions">
        <a class="btn" href="${hashFor("Editor")}">${glyph("edit", 15)}Open editor view</a>
        ${hasIntake() && canStart() ? '<a class="btn" href="/intake?setup=1">' + glyph("plus", 15) + "Add repository</a>" : ""}
      </div>
    </section>
    <section class="ws-sec" aria-labelledby="h-repos">
      <div class="ws-sec-head"><h2 id="h-repos">Repositories</h2><span class="count">${repos.length}</span>
        <p>${repos.length ? "Runs can use any of these. New runs start in the home repo unless the workflow says otherwise." : "Repository connections come from work intake. Connect GitHub or Jira there and the repositories appear here."}</p>
      </div>
      <div class="tablecard"><div class="table-scroll">
        ${repos.length
          ? `<table class="ws-table"><thead><tr><th scope="col">Repository</th><th scope="col">Source</th><th scope="col">Runs started</th></tr></thead>
             <tbody>${repos.map((name) => `<tr><td><div class="name"><strong>${esc(name)}</strong></div></td><td><span class="tag">${glyph("branch", 12)}Work intake</span></td><td class="mono">${(state.runs || []).length ? "—" : "0"}</td></tr>`).join("")}</tbody></table>`
          : `<p class="empty-panel" style="max-width:none">No repository is connected yet. ${hasIntake() ? '<a href="/intake?setup=1">Set up work intake</a> to connect GitHub or Jira.' : "This build has no work intake extension, so runs work from the launcher's own checkout."}</p>`}
      </div></div>
    </section>
    <section class="ws-sec" aria-labelledby="h-wt">
      <div class="ws-sec-head"><h2 id="h-wt">Open worktrees</h2><span class="count">${active.length}</span>
        <p>One worktree per run that is queued, running or waiting for sign-off.</p>
      </div>
      <div class="tablecard"><div class="table-scroll">
        ${active.length
          ? `<table class="ws-table"><thead><tr><th scope="col">Run</th><th scope="col">Workflow</th><th scope="col">Status</th><th scope="col">Target</th><th scope="col">Started</th></tr></thead>
            <tbody>${active.map((r) => `<tr><td><a href="${hashFor("Runs", r.id)}" class="mono" style="font-size:12.5px">${esc(r.id)}</a></td><td>${esc(r.workflow.name)}</td><td><span class="tag ${r.status === "review" ? "warn" : ""}">${esc(states[r.status])}</span></td><td>${esc(r.target)}</td><td class="mono" style="font-size:12.5px">${esc(stamp(r.created_at))}</td></tr>`).join("")}</tbody></table>`
          : '<p class="empty-panel" style="max-width:none">No run is holding a worktree right now.</p>'}
      </div></div>
    </section>
    <section class="ws-sec" aria-labelledby="h-acct">
      <div class="ws-sec-head"><h2 id="h-acct">This workspace</h2></div>
      <div class="tablecard"><div class="table-scroll">
        <table class="ws-table"><tbody>
          <tr><td style="width:220px;color:var(--muted)">Mode</td><td>${esc(mode || "Workspace")}</td></tr>
          <tr><td style="color:var(--muted)">Signed in as</td><td>${esc(state.user.id)} <span class="tag">${esc(state.user.role)}</span></td></tr>
          <tr><td style="color:var(--muted)">User budget ceiling</td><td class="mono">${money(state.user.budget_cents)}</td></tr>
          <tr><td style="color:var(--muted)">Runners</td><td>${[state.user.has_central !== false && "Central runner", state.user.has_runner && "Local runner", state.user.has_cloud && "AWS Fargate"].filter(Boolean).map((r) => `<span class="tag ok">${esc(r)}</span>`).join(" ") || "None"}</td></tr>
        </tbody></table>
      </div></div>
    </section>
  </div>`;
}

/* ----------------------------------------------------------------- editor */
function editorView() {
  const runs = (state.runs || []).filter((r) => patchOf(r));
  const run = runs.find((r) => r.id === edRun) || runs[0] || null;
  if (run && run.id !== edRun) edRun = run.id;
  const patch = run ? patchOf(run) : null;
  const file = patch?.files?.[edFile] || patch?.files?.[0] || null;
  const artifact = run?.artifacts?.at(-1)?.artifact || null;
  return `<div class="ed-shell">
    <div class="ed-bar">
      <h1>Editor</h1>
      <label class="field" style="flex-direction:row;align-items:center;gap:8px"><span style="font-size:13px;color:var(--muted);font-weight:400">Run</span>
        <select class="ctl" id="ed-run" aria-label="Run to inspect">${runs.length ? runs.map((r) => `<option value="${esc(r.id)}" ${r.id === run?.id ? "selected" : ""}>${esc(r.workflow.name)} · ${esc(r.id)}</option>`).join("") : '<option value="">No run has a patch</option>'}</select>
      </label>
      <div class="ed-toggles">
        <button type="button" class="btn btn-sm" data-ed-pane="explorer" aria-pressed="${edPane.explorer}">Explorer</button>
        <button type="button" class="btn btn-sm" data-ed-pane="terminal" aria-pressed="${edPane.terminal}">Run output</button>
        <button type="button" class="btn btn-sm" data-ed-pane="agent" aria-pressed="${edPane.agent}">Agent</button>
      </div>
    </div>
    ${run
      ? `<div class="ed-body">
        <aside class="ed-explorer" aria-label="Files in this run" ${edPane.explorer ? "" : "hidden"}>
          <div class="ed-pane-head">Files · attempt ${patch.attempt}</div>
          <ul class="tree">${patch.files.map((f, i) => `<li><button type="button" class="tr ${f === file ? "tr-on" : ""} tr-ch" data-file="${i}" ${f === file ? 'aria-current="true"' : ""}>${glyph("doc", 14)}${esc(f.path)}<span class="mono" style="margin-left:auto;font-size:11px"><span class="add">+${f.add}</span> <span class="del">−${f.del}</span></span><span class="st">M</span></button></li>`).join("")}</ul>
          <div class="wtree-foot"><span>From the run's returned patch</span><span class="mono">${esc(run.id)}</span></div>
        </aside>
        <div class="ed-main">
          <div class="ftabs" role="tablist" aria-label="Open files">${patch.files.map((f, i) => `<button type="button" role="tab" aria-selected="${f === file}" class="tab ${f === file ? "tab-on" : ""}" data-file="${i}">${esc(f.path.split("/").pop())}<span class="st">M</span></button>`).join("")}</div>
          <div class="ed-code code" role="region" aria-label="${file ? esc(file.path) : "Patch"}">${file ? diffCode(file) : ""}</div>
          <div class="ed-terminal" ${edPane.terminal ? "" : "hidden"}>
            <div class="ed-pane-head">Run output${artifact ? " · " + esc(artifact.label) : ""}</div>
            <pre>${esc(artifact?.body || "This run returned no output.")}</pre>
          </div>
        </div>
        <aside class="ed-agent" aria-label="Agent" ${edPane.agent ? "" : "hidden"}>
          <div class="ed-pane-head">Agent trace</div>
          ${activityPanel()}
        </aside>
      </div>`
      : `<p class="empty-panel">No run has returned a patch yet. Start a workflow that changes files and its worktree appears here.</p>`}
  </div>`;
}

/* --------------------------------------------------------------- insights */
function insightsView() {
  if (tab === "evaluation") return `<div class="page">${evaluationsView()}</div>`;
  if (tab === "intake") return `<div class="page"><div id="metrics-view"></div></div>`;
  const since = now() - insRange * 86400;
  const runs = (state.runs || []).filter((r) => r.created_at >= since && (!insWorkflow || r.workflow.name === insWorkflow));
  const finished = runs.filter((r) => ["completed", "failed", "rejected"].includes(r.status));
  const first = finished.filter((r) => r.status === "completed" && r.attempt === 1);
  const reworked = finished.filter((r) => r.attempt > 1);
  const failed = finished.filter((r) => ["failed", "rejected"].includes(r.status));
  const spend = runs.reduce((n, r) => n + (r.spent_cents || 0), 0);
  const waiting = (state.runs || []).filter((r) => r.status === "review").length;
  const pct = finished.length ? Math.round((first.length / finished.length) * 100) : 0;
  const days = [];
  for (let i = insRange - 1; i >= 0; i--) {
    const start = new Date((now() - i * 86400) * 1000);
    start.setHours(0, 0, 0, 0);
    const from = Math.floor(start.getTime() / 1000);
    const day = runs.filter((r) => r.created_at >= from && r.created_at < from + 86400);
    days.push({
      date: start.toLocaleDateString([], { month: "short", day: "numeric" }),
      f: day.filter((r) => r.status === "completed" && r.attempt === 1).length,
      r: day.filter((r) => ["completed", "failed", "rejected"].includes(r.status) && r.attempt > 1).length,
      x: day.filter((r) => ["failed", "rejected"].includes(r.status)).length,
    });
  }
  /* Previous period of the same length, so each KPI can say what changed. */
  const prevFrom = since - insRange * 86400;
  const prev = (state.runs || []).filter((r) => r.created_at >= prevFrom && r.created_at < since && (!insWorkflow || r.workflow.name === insWorkflow));
  const prevFinished = prev.filter((r) => ["completed", "failed", "rejected"].includes(r.status));
  const prevFirst = prevFinished.filter((r) => r.status === "completed" && r.attempt === 1);
  const prevSpend = prev.reduce((n, r) => n + (r.spent_cents || 0), 0);
  const pctOf = (list) => (list.length ? Math.round((list.filter((r) => r.status === "completed" && r.attempt === 1).length / list.length) * 100) : 0);
  /* A sparkline is the shape of the range in twelve buckets; the card still
     reads as one number first, so it stays quiet: one hairline, no fill. */
  const spark = (values) => {
    const max = Math.max(1, ...values);
    const step = 100 / Math.max(1, values.length - 1);
    const points = values.map((v, i) => `${(i * step).toFixed(1)},${(30 - (v / max) * 26).toFixed(1)}`).join(" ");
    return `<svg class="kpi-spark" viewBox="0 0 100 32" preserveAspectRatio="none" aria-hidden="true"><polyline points="${points}" fill="none" stroke="var(--chart-first)" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>`;
  };
  const buckets = (pick) => {
    const size = Math.max(1, Math.ceil(days.length / 12));
    const out = [];
    for (let i = 0; i < days.length; i += size) out.push(days.slice(i, i + size).reduce((n, d) => n + pick(d), 0));
    return out.length > 1 ? out : [0, ...out];
  };
  const delta = (current, previous, suffix) => {
    if (!previous) return `<span class="kpi-trend flat">${current ? "First in this range" : "Nothing yet"}</span>`;
    const change = Math.round(((current - previous) / previous) * 100);
    const dir = change > 0 ? "up" : change < 0 ? "down" : "flat";
    const arrow = change > 0 ? "↑" : change < 0 ? "↓" : "→";
    return `<span class="kpi-trend ${dir}">${arrow} ${Math.abs(change)}%${suffix}</span>`;
  };
  const peak = Math.max(1, ...days.map((d) => d.f + d.r + d.x));
  const barW = 720 / days.length;
  const axisTop = 20;
  const axisH = 150;
  /* Whole-number gridlines: a small peak would otherwise print 2, 2, 1, 1, 0. */
  const tickStep = Math.max(1, Math.ceil(peak / 4));
  const axisMax = tickStep * Math.ceil(peak / tickStep);
  const tickValues = [];
  for (let v = axisMax; v >= 0; v -= tickStep) tickValues.push(v);
  const svg = `<svg class="chart" viewBox="0 0 760 220" role="img" aria-label="Run outcomes per day">
    <g class="chart-grid" stroke="var(--border)" stroke-width="1">
      ${tickValues.map((v, n) => `<line x1="34" x2="760" y1="${(axisTop + (n * axisH) / (tickValues.length - 1)).toFixed(1)}" y2="${(axisTop + (n * axisH) / (tickValues.length - 1)).toFixed(1)}"/>`).join("")}
    </g>
    <g class="chart-axis" fill="var(--muted)" font-size="10" text-anchor="end">
      ${tickValues.map((v, n) => `<text x="26" y="${(axisTop + (n * axisH) / (tickValues.length - 1) + 3).toFixed(1)}">${v}</text>`).join("")}
    </g>
    ${days.map((d, i) => {
      const h = (n) => (n / axisMax) * axisH;
      const w = Math.min(18, Math.max(2, barW * 0.64));
      const x = 34 + i * barW + (barW - w) / 2;
      let y = axisTop + axisH;
      const seg = (n, fill) => {
        if (!n) return "";
        y -= h(n);
        return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${w.toFixed(1)}" height="${h(n).toFixed(1)}" fill="${fill}" rx="1"/>`;
      };
      return `<g class="chart-col"><title>${esc(d.date)}: ${d.f} first attempt, ${d.r} after rework, ${d.x} failed</title>
        <rect x="${(34 + i * barW).toFixed(1)}" y="${axisTop}" width="${barW.toFixed(1)}" height="${axisH}" fill="transparent"/>
        ${seg(d.f, "var(--chart-first)")}${seg(d.r, "var(--chart-rework)")}${seg(d.x, "var(--chart-failed)")}
        ${d.f + d.r + d.x === 0 ? `<rect x="${x.toFixed(1)}" y="${axisTop + axisH - 2}" width="${w.toFixed(1)}" height="2" fill="var(--border)"/>` : ""}</g>`;
    }).join("")}
    <line x1="34" x2="760" y1="${axisTop + axisH}" y2="${axisTop + axisH}" stroke="var(--border)" stroke-width="1"/>
    ${days.map((d, i) => (i % Math.ceil(days.length / 7) === 0 ? `<text x="${(34 + i * barW + barW / 2).toFixed(1)}" y="188" fill="var(--muted)" font-size="10" text-anchor="middle">${esc(d.date)}</text>` : "")).join("")}
  </svg>`;
  const misses = new Map();
  for (const r of runs) for (const g of r.grades || []) for (const m of g.misses || []) misses.set(m, (misses.get(m) || 0) + 1);
  const checks = new Map();
  for (const r of runs) for (const g of r.grades || []) for (const c of g.checks || []) {
    const row = checks.get(c.name) || { passed: 0, total: 0 };
    row.total += 1;
    if (c.passed) row.passed += 1;
    checks.set(c.name, row);
  }
  const reworkRows = [...misses.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8);
  const reworkTotal = [...misses.values()].reduce((n, v) => n + v, 0);
  const checkRows = [...checks.entries()]
    .map(([name, row]) => ({ name, rate: row.total ? Math.round((row.passed / row.total) * 100) : 0, total: row.total }))
    .sort((a, b) => a.rate - b.rate)
    .slice(0, 6);
  const byWorkflow = [...new Set((state.runs || []).map((r) => r.workflow.name))].map((name) => {
    const list = runs.filter((r) => r.workflow.name === name);
    const done = list.filter((r) => ["completed", "failed", "rejected"].includes(r.status));
    const durations = done.map((r) => Math.max(0, ((r.events || []).at(-1)?.at || r.created_at) - r.created_at)).sort((a, b) => a - b);
    const median = durations.length ? durations[Math.floor(durations.length / 2)] : 0;
    return {
      name,
      runs: list.length,
      first: done.filter((r) => r.status === "completed" && r.attempt === 1).length,
      rework: done.filter((r) => r.attempt > 1).length,
      median,
      cost: list.length ? Math.round(list.reduce((n, r) => n + (r.spent_cents || 0), 0) / list.length) : 0,
    };
  }).filter((row) => row.runs).sort((a, b) => b.runs - a.runs);
  const mins = (s) => (s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m` : s >= 60 ? `${Math.round(s / 60)}m` : `${s}s`);
  const money$ = (cents) => money(cents);
  const budget = state.user.budget_cents || 0;
  const pace = days.length ? Math.round((spend / Math.max(1, days.filter((d) => d.f + d.r + d.x || true).length)) * insRange) : 0;
  const models = Object.entries(state.adapters || {}).map(([key, cents]) => ({
    key,
    cents,
    steps: state.templates.reduce((n, t) => n + t.workflow.steps.filter((s) => s.adapter === key).length, 0),
  }));
  const modelPeak = Math.max(1, ...models.map((m) => m.steps));
  return `<div class="page">
    <header class="page-head" style="align-items:center">
      <h1>Insights</h1>
      <div class="tabs" role="tablist" aria-label="Insight views">
        <button type="button" class="seg seg-on" role="tab" aria-selected="true">Overview</button>
        <button type="button" class="seg" role="tab" aria-selected="false" data-page="Evaluation">Evaluation</button>
        ${hasIntake() ? '<button type="button" class="seg" role="tab" aria-selected="false" data-page="Metrics">Intake</button>' : ""}
      </div>
      <div class="actions">
        <label class="ins-filter">Workflow
          <select class="ctl" data-ins-workflow aria-label="Filter insights by workflow">
            <option value="">All workflows</option>
            ${[...new Set((state.runs || []).map((r) => r.workflow.name))].map((name) => `<option value="${esc(name)}" ${insWorkflow === name ? "selected" : ""}>${esc(name)}</option>`).join("")}
          </select>
        </label>
        <div class="tabs" role="tablist" aria-label="Range">${[7, 30, 90].map((d) => `<button type="button" class="seg ${insRange === d ? "seg-on" : ""}" role="tab" aria-selected="${insRange === d}" data-ins-range="${d}">${d} days</button>`).join("")}</div>
        <button type="button" class="btn" data-action="export-csv">${glyph("doc", 15)}Export CSV</button>
      </div>
    </header>
    <dl class="kpis">
      <div class="kpi"><dt>Runs finished</dt><dd>${finished.length}</dd>${spark(buckets((d) => d.f + d.r + d.x))}<small>${delta(finished.length, prevFinished.length, " than the previous " + insRange + " days")}</small></div>
      <div class="kpi"><dt>Approved on the first attempt</dt><dd>${pct}%</dd>${spark(buckets((d) => d.f))}<small>${delta(pct, pctOf(prevFinished), " points")}${reworked.length ? ` · ${reworked.length} needed rework` : ""}</small></div>
      <div class="kpi"><dt>Waiting for sign-off</dt><dd>${waiting}</dd><small>${waiting ? "Decide these from Runs" : "Nothing is waiting"}</small></div>
      <div class="kpi"><dt>Spend in range</dt><dd>${money(spend)}</dd><small>of ${money(budget)} ceiling${budget ? `<span class="kpi-bar"><i style="width:${Math.min(100, Math.round((spend / budget) * 100))}%"></i></span>` : ""}</small></div>
    </dl>
    <div class="ins-grid">
      <section class="card" aria-labelledby="h-out">
        <div class="ins-head">
          <div><h2 id="h-out" class="card-h">Run outcomes per day</h2></div>
          <div class="tabs" role="tablist" aria-label="View as" style="margin-left:auto">
            <button type="button" class="seg ${insChart === "chart" ? "seg-on" : ""}" role="tab" aria-selected="${insChart === "chart"}" data-ins-chart="chart">Chart</button>
            <button type="button" class="seg ${insChart === "table" ? "seg-on" : ""}" role="tab" aria-selected="${insChart === "table"}" data-ins-chart="table">Table</button>
          </div>
        </div>
        <ul class="legend"><li><i style="background:var(--chart-first)"></i>Approved first attempt ${first.length}</li><li><i style="background:var(--chart-rework)"></i>Approved after rework ${reworked.length}</li><li><i style="background:var(--chart-failed)"></i>Failed ${failed.length}</li></ul>
        ${insChart === "chart"
          ? `<div class="chart-wrap">${svg}</div>`
          : `<div class="table-scroll" style="overflow-x:auto"><table class="chart-table"><thead><tr><th scope="col">Day</th><th scope="col">First attempt</th><th scope="col">After rework</th><th scope="col">Failed</th></tr></thead><tbody>${days.filter((d) => d.f + d.r + d.x).map((d) => `<tr><td>${esc(d.date)}</td><td class="num">${d.f}</td><td class="num">${d.r}</td><td class="num">${d.x}</td></tr>`).join("") || '<tr><td colspan="4" style="color:var(--muted)">No finished runs in this range.</td></tr>'}</tbody></table></div>`}
      </section>
      <section class="card" aria-labelledby="h-rub">
        <div class="ins-head"><div><h2 id="h-rub" class="card-h">Where rework comes from</h2><p class="ins-sub">Pass rate for each evaluation check, weakest first</p></div></div>
        ${checkRows.length
          ? `<ul class="bars">${checkRows.map((c) => `<li><div class="bar-row"><span class="bar-label">${esc(c.name)}</span><span class="bar-value">${c.rate}%</span></div><span class="hb"><i style="width:${c.rate}%;background:${c.rate < 80 ? "var(--chart-failed)" : "var(--chart-first)"}"></i></span></li>`).join("")}</ul>
             ${reworkRows.length ? `<p class="ins-note">${esc(reworkRows[0][0])} caused ${reworkRows[0][1]} of ${reworkTotal} recorded misses.</p>` : ""}`
          : `<div class="table-scroll" style="overflow-x:auto"><table class="chart-table"><thead><tr><th scope="col">Failed check</th><th scope="col">Runs</th></tr></thead>
             <tbody>${reworkRows.length ? reworkRows.map(([m, n]) => `<tr><td>${esc(m)}</td><td class="num">${n}</td></tr>`).join("") : '<tr><td colspan="2" style="color:var(--muted)">No rubric failures recorded in this range.</td></tr>'}</tbody></table></div>`}
      </section>
      <section class="card" aria-labelledby="h-wf">
        <div class="ins-head"><div><h2 id="h-wf" class="card-h">By workflow</h2><p class="ins-sub">Sorted by runs</p></div></div>
        <div class="table-scroll" style="overflow-x:auto">
          <table class="chart-table"><thead><tr><th scope="col">Workflow</th><th scope="col">Runs</th><th scope="col">Approved first attempt</th><th scope="col">Reworked</th><th scope="col">Median run time</th><th scope="col">Average cost</th></tr></thead>
          <tbody>${byWorkflow.length ? byWorkflow.map((w) => {
            const rate = w.runs ? Math.round((w.first / w.runs) * 100) : 0;
            return `<tr><td>${esc(w.name)}</td><td class="num">${w.runs}</td><td><span class="cell-bar"><span class="hb"><i style="width:${rate}%"></i></span><span class="num">${rate}%</span></span></td><td class="num">${w.rework}</td><td class="num">${mins(w.median)}</td><td class="num">${money(w.cost)}</td></tr>`;
          }).join("") : '<tr><td colspan="6" style="color:var(--muted)">No runs in this range.</td></tr>'}</tbody></table>
        </div>
      </section>
      <section class="card" aria-labelledby="h-models">
        <div class="ins-head"><div><h2 id="h-models" class="card-h">Models and tools</h2><p class="ins-sub">Charge per step and where each runtime is used</p></div></div>
        ${models.length
          ? `<ul class="bars">${models.map((m) => `<li><div class="bar-row"><span class="bar-label mono">${esc(m.key)}</span><span class="bar-value">${money$(m.cents)}</span></div><span class="hb"><i style="width:${Math.round((m.steps / modelPeak) * 100)}%"></i></span><small class="ins-note">${m.steps} step${m.steps === 1 ? "" : "s"} in the library</small></li>`).join("")}</ul>`
          : `<p class="ins-note">No runtime is registered.</p>`}
      </section>
    </div>
  </div>`;
}

/* ------------------------------------------------------- remaining views */
function empty(title, copy, glyphName) {
  return `<div class="card card-pad" style="align-items:flex-start"><h3>${esc(title)}</h3><p style="margin:0;color:var(--muted);font-size:14px;line-height:1.6">${esc(copy)}</p></div>`;
}
function evaluationsView() {
  const rows = state.runs.flatMap((run) => run.grades.map((grade) => ({ run, grade })));
  const passed = rows.filter(({ grade }) => grade.passed === grade.total).length;
  return heading("Evaluation", "Compare rubric results and rework across visible runs.") +
    `<dl class="kpis">${[
      ["Rubrics evaluated", rows.length],
      ["Rubrics passed", passed],
      ["Reworked runs", state.runs.filter((r) => r.attempt > 1).length],
    ].map(([k, v]) => `<div class="kpi"><dt>${k}</dt><dd>${v}</dd></div>`).join("")}</dl>` +
    `<div class="ws-sec-head"><h2>Evaluation history</h2></div>` +
    (rows.length
      ? `<div class="tablecard"><div class="table-scroll"><table class="ws-table"><thead><tr><th scope="col">Workflow</th><th scope="col">Attempt</th><th scope="col">Rubric score</th><th scope="col">Finding</th></tr></thead><tbody>
      ${rows.map(({ run: r, grade: g }) => `<tr><td><a href="${hashFor("Runs", r.id)}" style="color:var(--blue)">${esc(r.workflow.name)}</a></td><td class="mono">${g.attempt}</td><td class="mono">${g.passed} / ${g.total}</td><td>${esc(g.misses.join(", ") || "All checks met")}</td></tr>`).join("")}</tbody></table></div></div>`
      : empty("No evaluation results yet", "A finished evaluator adds its checks to this history.", "eval"));
}
function setupView() {
  return `<div class="page">${heading("Workspace setup", "")}
    <div class="ins-grid">
      <section class="card card-pad"><h3>Hermes</h3>
        <p style="margin:0;color:var(--muted);font-size:14px;line-height:1.6">Choose the project folder and AI model Hermes will use to work on your code.</p>
        ${codingAvailable() ? btn("coding-worker", "Set up Hermes", "", "primary") : '<small style="color:var(--muted)">Open the local developer console to set up Hermes.</small>'}
      </section>
      <section class="card card-pad"><h3>Work intake</h3>
        <p style="margin:0;color:var(--muted);font-size:14px;line-height:1.6">Connect GitHub or Jira and choose which issues or stories become work.</p>
        <div><a class="btn btn-primary" href="/intake?setup=1">Set up intake</a></div>
      </section>
    </div></div>`;
}
function render(animate = false) {
  if (!state) return;
  if (page === "Setup" && (!canStart() || !hasIntake())) page = "Workflows";
  const v = $("#view");
  const active = document.activeElement;
  const restore = active && ["filter", "run-search"].includes(active.id) ? { id: active.id, value: active.value } : null;
  shell();
  // On a narrow screen the nav scrolls sideways, so bring the current page into view.
  const navNow = document.querySelector(".topnav [aria-current=\"page\"]");
  const navBar = navNow && navNow.closest(".topnav");
  if (navBar && navBar.scrollWidth > navBar.clientWidth) navBar.scrollLeft = Math.max(0, navNow.offsetLeft - 12);
  renderNotes();
  if (page === "Insights" && tab === "intake" && v.querySelector("#metrics-view")) return;
  refreshOutcomes = null;
  const body =
    page === "Runs"
      ? runsView()
      : page === "Workflows" || page === "Agent Hub"
        ? workflowsView()
        : page === "Workspace"
          ? workspaceView()
          : page === "Insights" || page === "Evaluation" || page === "Metrics"
            ? insightsView()
            : page === "Editor"
              ? editorView()
              : page === "Outcomes"
                ? `<div class="page">${heading("Outcomes", "Find pull requests and artifacts by repository, then inspect the run that produced them.")}<div id="outcome-view"><p class="loading">Loading outcomes…</p></div></div>`
                : page === "Setup"
                  ? setupView()
                  : runsView();
  const previous = activityNode;
  v.innerHTML = body;
  const scope = page === "Runs" ? runId : page === "Editor" ? edRun : null;
  const slot = v.querySelector("[data-run-activity]");
  if (slot && previous && activityOwner === scope) slot.replaceWith(previous);
  const activityRun = scope ? [...state.runs, historicalRun].filter(Boolean).find((r) => r.id === scope) : null;
  const activity = v.querySelector("[data-run-activity]");
  if (activity && activityRun) {
    mountActivity(activity, activityRun, api, esc);
    activityNode = activity;
    activityOwner = scope;
  }
  if (page === "Workflows" && tab === "hub") {
    loadRepositoryChoices();
    mountHub($("#agent-hub"), { api, esc, icon, modal, editable: canStart(), admin: state.user.role === "admin", extensionCatalog });
  }
  if (page === "Insights" && tab === "intake") mountMetrics($("#metrics-view"), { api, esc, icon, mountActivity });
  if (page === "Outcomes") {
    refreshOutcomes = mountOutcomes($("#outcome-view"), { api, esc, icon, stamp, inspect: inspectOutcome });
  }
  if (page === "Editor") {
    const run = activityRun;
    const coding = v.querySelector("#coding-session");
    if (coding && run) disposeCoding = mountCoding(coding, run, api, refresh);
  }
  if (page === "Runs") {
    const run = currentRun();
    const coding = v.querySelector("#coding-session");
    if (coding && run) disposeCoding = mountCoding(coding, run, api, refresh);
    const exportBrief = v.querySelector("#export-claude-brief");
    if (exportBrief && run) exportBrief.onclick = () => downloadBrief(run);
  }
  syncFigures();
  if (animate && !reduced.matches)
    v.animate([{ opacity: 0.77, transform: "translateY(3px)" }, { opacity: 1, transform: "none" }], { duration: 160, easing: "ease-out" });
  if (restore) {
    const field = $("#" + restore.id);
    if (field) {
      field.value = restore.value;
      field.focus({ preventScroll: true });
      field.setSelectionRange?.(field.value.length, field.value.length);
    }
  }
}
function downloadBrief(run) {
  const last = run.artifacts.at(-1);
  const brief = [run.workflow.name, "Run " + run.id, "Request", run.brief,
    ...(last ? ["Evidence from attempt " + last.attempt, last.artifact.body] : [])].join("\n\n");
  const url = URL.createObjectURL(new Blob([brief], { type: "text/markdown;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "flywheel-review-" + run.id + ".md";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function evidence(r) {
  if (!r.artifacts.length)
    return `<p style="margin:0;color:var(--muted);font-size:14px">${["running", "queued"].includes(r.status) ? "Waiting for the runner to return an artifact." : "This run has no recorded artifact."}</p>`;
  return r.artifacts
    .map(
      (a, i) =>
        `<details class="artifact" ${i === r.artifacts.length - 1 ? "open" : ""}><summary>${glyph("doc", 15)}<span>${esc(a.artifact.label)}</span><small>Attempt ${a.attempt}</small></summary><pre>${esc(a.artifact.body)}</pre>${
          a.artifact.url && /^https:\/\//i.test(a.artifact.url)
            ? `<p style="margin:0;padding:0 14px 12px"><a href="${esc(a.artifact.url)}" target="_blank" rel="noopener noreferrer">Open linked outcome</a></p>`
            : ""
        }</details>`,
    )
    .join("");
}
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

/* ------------------------------------------------------------ navigation */
let designer, refreshOutcomes, historicalRun = null, disposeCoding;
let activityNode = null, activityOwner = null;
let olderPage = null;
const historyCursors = [];
let historyRequest = 0;
const viewedFiles = new Set();
function navigate(name, id = "") {
  const hash = hashFor(name, id);
  if (location.hash !== hash) location.hash = hash;
  else {
    applyRoute();
    if (state) render(true);
  }
}
function detail(id, force = false, supplied = null) {
  const run = supplied || state.runs.find((v) => v.id === id) || olderPage?.runs.find((v) => v.id === id);
  if (!run) {
    notice("That run is not in this workspace's history.");
    return;
  }
  if (!state.runs.some((r) => r.id === id)) historicalRun = run;
  runId = id;
  changesOpen = false;
  navigate("Runs", id);
}
async function inspectOutcome(id, ordinal, button) {
  const userToken = token();
  try {
    const run = await api("runs/" + encodeURIComponent(id));
    if (userToken !== token() || page !== "Outcomes") return;
    historicalRun = run;
    runId = id;
    navigate("Runs", id);
  } catch (e) {
    notice(e.message);
  }
}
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
  } catch (error) {
    notice(error.message);
  }
}
window.addEventListener("hashchange", () => {
  if (location.hash === "#view") return;
  applyRoute();
  changesOpen = false;
  if ($("#modal").open) $("#modal").close();
  if (state) render(true);
});
function closeNotes(returnFocus = false) {
  if (!notesOpen) return;
  notesOpen = false;
  renderNotes();
  shell();
  if (returnFocus) $("#bell")?.focus({ preventScroll: true });
}
function openNotes() {
  notesOpen = true;
  shell();
  renderNotes();
  $("#notes")?.querySelector("button")?.focus({ preventScroll: true });
}
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && notesOpen) {
    e.preventDefault();
    closeNotes(true);
  }
});
document.addEventListener("click", (e) => {
  if (notesOpen && !e.target.closest("#notes") && !e.target.closest("#bell")) closeNotes();
});
$("#account").onclick = () =>
  modal("Workspace account",
    `<p>Signed in as <strong>${esc(state.user.id)}</strong> with the ${esc(state.user.role)} role.</p><p class="hint">User budget ceiling ${money(state.user.budget_cents)}</p><div class="actions">${btn("signout", "Sign out", "", "secondary")}</div>`);
$("#workspace-switch").onclick = () => {
  if (!state) return;
  modal("Workspace", `<p>${esc(mode || "Workspace")} workspace, signed in as <strong>${esc(state.user.id)}</strong> with the ${esc(state.user.role)} role.</p>
    <p class="hint">User budget ceiling ${money(state.user.budget_cents)}</p>
    <div class="actions"><a class="secondary" href="${hashFor("Workspace")}">Workspace settings</a>${btn("signout", "Sign out", "", "secondary")}</div>`);
};
$("#bell").onclick = () => (notesOpen ? closeNotes(true) : openNotes());
document.addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.page) {
    navigate(b.dataset.page);
    document.querySelector(`[data-page="${b.dataset.page}"]`)?.focus({ preventScroll: true });
    return;
  }
  if (b.dataset.run) {
    runId = b.dataset.run;
    changesOpen = false;
    navigate("Runs", b.dataset.run);
    return;
  }
  if (b.dataset.runFilter) {
    runFilter = b.dataset.runFilter;
    render();
    document.querySelector(`[data-run-filter="${b.dataset.runFilter}"]`)?.focus({ preventScroll: true });
    return;
  }
  if (b.dataset.template) {
    selectTemplate(b.dataset.template);
    return;
  }
  if (b.dataset.wfTab) {
    tab = b.dataset.wfTab;
    render();
    return;
  }
  if (b.dataset.insRange) {
    insRange = Number(b.dataset.insRange);
    render();
    return;
  }
  if (b.dataset.insChart) {
    insChart = b.dataset.insChart;
    render();
    return;
  }
  if (b.dataset.edPane) {
    edPane[b.dataset.edPane] = !edPane[b.dataset.edPane];
    render();
    return;
  }
  if (b.dataset.file) {
    edFile = Number(b.dataset.file);
    render();
    return;
  }
  if (b.dataset.noteTab) {
    noteTab = b.dataset.noteTab;
    renderNotes();
    return;
  }
  if (b.classList.contains("close")) {
    $("#modal").close();
    return;
  }
  const { action, id } = b.dataset;
  if (!action) return;
  e.preventDefault();
  if (action === "close") $("#modal").close();
  if (action === "expand-list") {
    listCollapsed = false;
    render();
    $("#view").querySelector('[data-action="collapse-list"]')?.focus({ preventScroll: true });
  }
  if (action === "collapse-list") {
    listCollapsed = true;
    render();
    $("#view").querySelector('[data-action="expand-list"]')?.focus({ preventScroll: true });
  }
  if (action === "toggle-changes") {
    changesOpen = !changesOpen;
    render();
    $("#view").querySelector('[data-action="toggle-changes"]')?.focus({ preventScroll: true });
  }
  if (action === "prev-run" || action === "next-run") {
    const list = filterRuns(visibleRuns());
    const index = list.findIndex((r) => r.id === runId);
    const next = list[index + (action === "next-run" ? 1 : -1)];
    if (next) {
      runId = next.id;
      navigate("Runs", next.id);
    }
  }
  if (action === "copy-link") {
    try {
      await navigator.clipboard.writeText(location.href);
      notice("Link copied.");
      setTimeout(() => notice(""), 2200);
    } catch {
      notice(location.href);
    }
  }
  if (action === "close-notes") closeNotes(true);
  if (action === "open-run" && id) {
    closeNotes();
    runId = id;
    navigate("Runs", id);
  }
  if (action === "open-runs") {
    closeNotes();
    navigate("Runs");
  }
  if (action === "open-workflows") {
    closeNotes();
    navigate("Workflows");
  }
  if (action === "inbox") navigate("Runs");
  if (action === "export-csv") {
    const rows = [["id", "workflow", "status", "attempt", "owner", "reviewer", "spent_cents", "created_at"]];
    for (const r of visibleRuns())
      rows.push([r.id, r.workflow.name, r.status, r.attempt, r.owner, r.reviewer, r.spent_cents, new Date(r.created_at * 1000).toISOString()]);
    const csv = rows.map((row) => row.map((cell) => `"${String(cell).replaceAll('"', '""')}"`).join(",")).join("\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "flywheel-runs.csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  if (action === "coding-worker" && codingAvailable() && canStart()) {
    loadRepositoryChoices();
    modal("Set up Hermes", '<div id="worker-settings" role="region" aria-label="Worker settings">Loading worker settings…</div>', "worker");
    mountWorkerConfig($("#worker-settings"), api, (options) => pickFolder(api, options));
  }
  if (action === "github-publisher" && codingAvailable() && canStart()) {
    modal("GitHub publishing", '<div id="publisher-settings">Loading publishing settings…</div>', "worker");
    mountPublishing($("#publisher-settings"), api);
  }
  if (action === "detail") detail(id, true);
  if (action === "memory") showMemory(id);
  const panel = b.closest("[data-memory-template]");
  if (panel) {
    const template = panel.dataset.memoryTemplate;
    if (action === "memory-sources") showMemory(template, id);
    if (action === "memory-next") showMemory(template, panel.dataset.lesson || null, id);
    if (action === "memory-retire") {
      api("memory/" + encodeURIComponent(template) + "/" + id + "/retire", {})
        .then(() => showMemory(template)).catch((error) => notice(error.message));
    }
  }
  if (action === "newer" || action === "older") changeHistory(action === "older");
  if (action === "import" || action === "edit") edit(id);
  if (action === "signout") {
    /* With no token there is nothing here to sign out of: the gate owns the session. */
    if (!token() && gateUser) {
      location.reload();
      return;
    }
    sessionStorage.removeItem("fw-token");
    state = null;
    page = "Runs";
    selected = "delivery";
    query = "";
    notesOpen = false;
    history.replaceState(null, "", location.pathname);
    login();
    notice("");
  }
});
document.addEventListener("change", (e) => {
  if (e.target.dataset.insWorkflow != null) {
    insWorkflow = e.target.value;
    render();
  }
  if (e.target.id === "ed-run") {
    edRun = e.target.value;
    edFile = 0;
    navigate("Editor", edRun);
  }
  if (e.target.dataset.viewed != null) {
    const key = runId + ":" + e.target.dataset.viewed;
    if (e.target.checked) viewedFiles.add(key);
    else viewedFiles.delete(key);
  }
  if (e.target.closest("#launch")) {
    const form = $("#launch");
    const blocked = [...form.querySelectorAll("[data-step-runtime]")].some((el) => el.selectedOptions[0]?.disabled);
    const submit = form.querySelector('button[type="submit"]');
    if (submit) submit.disabled = blocked;
  }
});
document.addEventListener("input", (e) => {
  if (e.target.id === "filter" || e.target.id === "run-search") {
    query = e.target.value;
    render();
  }
  if (e.target.closest("#decision") && e.target.name === "note") {
    noteDraft = { id: e.target.closest("#decision").dataset.id, value: e.target.value };
  }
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
  if (form.id === "decision" && action === "revise" && !fields.note.trim()) {
    notice("Add a reviewer note so the agent knows what to change.");
    form.elements.note.focus();
    return;
  }
  const controls = [...form.querySelectorAll("button")].filter((b) => !b.disabled);
  controls.forEach((b) => (b.disabled = true));
  formBusy = true;
  form.setAttribute("aria-busy", "true");
  if (e.submitter) e.submitter.dataset.busy = "true";
  try {
    let next, created, changedRun;
    if (form.id === "launch")
      next = (await api("runs", {
        template_id: form.dataset.id,
        ...fields,
        runtimes: Object.fromEntries([...form.querySelectorAll("[data-step-runtime]")].map((el) => [el.dataset.stepRuntime, el.value])),
      })).id;
    if (form.id === "import") created = (await api("templates", designer())).id;
    if (form.id === "decision") {
      next = form.dataset.id;
      if (form.dataset.head) await api(`builds/${next}/decision`, { head_sha: form.dataset.head, note: form.elements.build_note?.value || "", decision: action === "approve" ? "approved" : "rejected" });
      else changedRun = await api(`runs/${next}/decision`, {
        attempt: Number(form.dataset.attempt),
        cursor: Number(form.dataset.cursor),
        decision: action,
        note: fields.note,
      });
    }
    state = await api("state");
    noteDraft = { id: "", value: "" };
    if (created) {
      selected = created;
      query = "";
      tab = "";
      /* The designer is a modal dialog, so it has to close before the new
         workflow's page is usable - the early return below skips the close at
         the end of the chain. */
      $("#modal").close();
      render();
      navigate("Workflows");
      return;
    }
    if (changedRun && historicalRun?.id === next) historicalRun = changedRun;
    if (changedRun?.accepted && changedRun.status === "completed" && $("#coding-session")) {
      disposeCoding?.();
      modal("Approved coding run", '<section id="coding-session"></section>', "approval");
      disposeCoding = mountCoding($("#coding-session"), { id: next, attempt: Number(form.dataset.attempt) }, api, refresh);
    } else {
      runId = next;
      changesOpen = false;
      navigate("Runs", next);
    }
  } catch (e) {
    const box = $("#modal").open ? $("#modal-error") : $("#notice");
    if (box) box.textContent = e.message;
    notice(e.message);
  } finally {
    formBusy = false;
    form.removeAttribute("aria-busy");
    controls.forEach((b) => {
      b.disabled = false;
      delete b.dataset.busy;
    });
  }
});
/* The person the gate in front of the console says is signed in, or null when it does not say. */
async function gateIdentity() {
  try {
    const response = await fetch("/api/state", {headers: {Accept: "application/json"}});
    if (!response.ok) return null;
    const fresh = await response.json();
    return fresh?.user?.id || null;
  } catch {
    return null;
  }
}
async function refresh() {
  if (!token()) {
    if (!gateUser) gateUser = await gateIdentity();
    if (!gateUser) {
      state = null;
      login();
      return;
    }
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
      shell();
      refreshOutcomes?.();
      if (activityNode && activityOwner) {
        const run = [...state.runs, historicalRun].filter(Boolean).find((r) => r.id === activityOwner);
        if (run && activityNode.isConnected) mountActivity(activityNode, run, api, esc);
      }
    }
    notice("");
  } catch (e) {
    notice(e.message);
  } finally {
    busy = false;
  }
}
async function start() {
  try {
    mode = (await (await fetch("/mode")).json()).mode;
    $("#mode").textContent = `${mode} workspace`;
  } catch {
    $("#mode").textContent = "Workspace";
  }
  applyRoute();
  if (!location.hash) history.replaceState(null, "", hashFor("Runs"));
  await refresh();
  if (page === "Setup" && state && codingAvailable() && canStart() && new URLSearchParams(location.search).get("setup") === "publishing") {
    modal("GitHub publishing", '<div id="publisher-settings">Loading publishing settings…</div>', "worker");
    await mountPublishing($("#publisher-settings"), api);
    history.replaceState(null, "", location.pathname + location.hash);
  }
  setInterval(() => {
    if ((token() || gateUser) && !document.hidden) refresh();
  }, 2200);
}
start();
