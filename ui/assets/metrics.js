const num = n => Number.isFinite(n) ? n.toLocaleString() : "Unreported";
const bytes = n => {
  if (!Number.isFinite(n)) return "Unreported";
  if (n < 1024) return num(n) + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KiB";
  return (n / 1048576).toFixed(1) + " MiB";
};
const ms = us => Number.isFinite(us) ? (us / 1000).toLocaleString(undefined, {maximumFractionDigits: 2}) + " ms" : "Unreported";
const pct = (n, total) => total ? (n / total).toLocaleString(undefined, {style: "percent", maximumFractionDigits: 1}) : "—";
const sum = (rows, key) => rows.reduce((total, row) => total + row[key], 0);
const at = s => new Date(s * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
const backend = b => ({sqlite: "SQLite", helix: "HelixDB", text: "Text", pgvector: "PostgreSQL / pgvector"})[b] || b;
const operation = o => ({lookup: "Context lookup", context_map: "Source map", lesson_recall: "Lesson recall",
  read_lines: "Read lines", list_files: "List files", search: "Search", index_open: "Index sample",
  index_build: "Index build", index_reuse: "Index reuse"})[o] || o;

const states = new Map([
  ["completed", ["Completed", "var(--green)"]], ["review", ["Needs review", "var(--amber)"]],
  ["running", ["Running", "var(--blue)"]], ["queued", ["Queued", "var(--violet)"]],
  ["failed", ["Failed", "var(--red)"]], ["rejected", ["Rejected", "var(--pink)"]],
  ["budget_blocked", ["Budget blocked", "var(--orange)"]], ["cancelled", ["Cancelled", "var(--soft)"]]
]);

export function mountMetrics(root, {api, esc, icon = () => "", mountActivity}) {
  const ledger = pairs => `<dl class="ledger">${pairs.map(([k,v]) =>
    `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>`;
  const table = (headers, rows) => `<div class="metrics-scroll"><table><thead><tr>${headers.map(h =>
    `<th scope="col">${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.map(row =>
    `<tr>${row.map(v => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  const card = (label, value, note, glyph) => `<div class="metric-stat"><dt>${icon(glyph)}${label}</dt>
    <dd>${esc(value)}</dd><dd class="metric-note">${esc(note)}</dd></div>`;
  const segments = parts => `<div class="metric-track" aria-hidden="true">${parts.filter(p => p[1] > 0).map(
    ([, count, color]) => `<span style="flex:${count};background:${color}"></span>`).join("")}</div>`;
  const legend = (parts, total) => `<ul class="metric-legend">${parts.map(([label, count, color]) =>
    `<li><i style="background:${color}"></i><span>${esc(label)}</span><b>${num(count)}</b>${total ? `<small>${pct(count, total)}</small>` : ""}</li>`).join("")}</ul>`;

  root.classList.add("metrics-dashboard");
  root.innerHTML = `<header class="page-head"><div><h1>Metrics</h1><p>Workflow runs, context retrieval and agent usage.</p></div>
    <div class="metrics-controls"><label>Reporting window<select data-window><option value="24">24 hours</option>
    <option value="168">7 days</option><option value="720">30 days</option></select></label>
    <button class="secondary" data-refresh>${icon("repeat")}Refresh metrics</button></div></header>
    <p class="metrics-status" data-status role="status">Loading metrics…</p>
    <div class="metrics-layout" hidden>
      <dl class="metric-stats" data-stats></dl>
      <div class="metrics-charts"><section class="metric-panel" data-trend></section><section class="metric-panel" data-outcomes></section></div>
      <div class="metrics-pair"><section class="metric-panel" data-summary></section><section class="metric-panel" data-agent></section></div>
      <details class="metric-panel metric-details" data-operations><summary>Context operations</summary><div></div></details>
      <div class="metrics-pair"><section class="metric-panel" data-memory></section><section class="metric-panel" data-graph></section></div>
      <section class="metric-panel metric-inspector"><h2>Inspect a Hermes run</h2><label>Run<select data-run></select></label><div data-detail></div></section>
    </div>`;
  const el = q => root.querySelector(q);
  const select = el("[data-run]");
  let runs = [], selected = null, seq = 0, timer = null;

  function inspect() {
    const run = runs.find(r => r.id === select.value);
    const key = run ? run.id + "/" + run.status : "";
    if (key === selected) return;
    selected = key;
    const detail = el("[data-detail]");
    detail.replaceChildren();
    if (run) {
      const panel = document.createElement("section");
      detail.append(panel);
      mountActivity(panel, run, api, esc);
    }
  }

  function drawTrend(d, bins) {
    const peak = Math.max(...bins);
    const step = d.run_interval;
    const unit = {3600: "Hourly", 21600: "6-hour", 86400: "24-hour"}[step];
    const start = i => d.since + step * i;
    const end = i => Math.min(start(i + 1), d.until);
    const label = i => `${at(start(i))} – ${at(end(i))} · ${num(bins[i])} ${bins[i] === 1 ? "run" : "runs"}${peak && bins[i] === peak ? " · Peak interval" : ""}`;
    const axis = i => new Date(start(i) * 1000).toLocaleString([], step === 3600 ?
      {hour: "numeric"} : {month: "short", day: "numeric"});
    const panel = el("[data-trend]");
    const focused = panel.contains(document.activeElement);
    const previous = panel.querySelector('[tabindex="0"]');
    const active = previous && panel.dataset.start === String(d.since) ? Number(previous.dataset.bin) : bins.indexOf(peak);
    panel.dataset.start = d.since;
    panel.innerHTML = `<h2>Run activity</h2><p class="metric-note">${unit} counts by start time</p>
      <div class="metric-plot"><div class="metric-scale" aria-hidden="true"><span>${num(peak || 1)}</span><span>0</span></div>
      <div class="metric-bars" role="group" aria-label="Run starts by interval">${bins.map((n, i) =>
        `<button type="button" data-bin="${i}" tabindex="${i === active ? 0 : -1}" aria-label="${esc(label(i))}" title="${esc(label(i))}">
          <span style="height:${peak ? 100 * n / peak : 0}%"></span></button>`).join("")}</div></div>
      <div class="metric-axis" aria-hidden="true">${[0, Math.floor(bins.length / 2), bins.length - 1].map(i => `<span>${axis(i)}</span>`).join("")}</div>
      <p class="metric-readout">${peak ? esc(label(active)) : "No runs started in this window."}</p>`;
    const buttons = Array.from(panel.querySelectorAll("[data-bin]"));
    const show = button => {
      for (const b of buttons) b.tabIndex = b === button ? 0 : -1;
      panel.querySelector(".metric-readout").textContent = label(Number(button.dataset.bin));
    };
    for (const button of buttons) {
      button.onpointerenter = () => show(button);
      button.onfocus = button.onclick = () => show(button);
      button.onkeydown = event => {
        const i = Number(button.dataset.bin);
        const next = {ArrowLeft: Math.max(0, i - 1), ArrowRight: Math.min(bins.length - 1, i + 1), Home: 0, End: bins.length - 1}[event.key];
        if (next !== undefined) { event.preventDefault(); buttons[next].focus(); }
      };
    }
    if (focused) buttons[active].focus({preventScroll: true});
  }

  function paint(d) {
    const rows = d.operations;
    const available = d.collector === "available";
    const lookups = rows.filter(r => !r.operation.startsWith("index_") && r.operation !== "context_map");
    const calls = sum(lookups, "calls"), errors = sum(lookups, "errors"), hits = sum(lookups, "hits");
    const a = d.agent;
    const bins = Array(Math.floor((d.until - d.since) / d.run_interval) + 1).fill(0);
    const counts = new Map();
    for (const row of d.run_activity) {
      bins[row.bucket] += row.runs;
      counts.set(row.status, (counts.get(row.status) || 0) + row.runs);
    }
    const total = sum(d.run_activity, "runs");
    const review = counts.get("review") || 0;
    el("[data-stats]").innerHTML = [
      card("Runs started", num(total), "In the selected window", "runs"),
      card("Awaiting review", num(review), "Of runs started in this window", "review"),
      card("Retrieval hit rate", available ? pct(hits, calls - errors) : "—", !available ? "Collector unavailable" :
        calls > errors ? `${num(hits)} of ${num(calls - errors)} successful calls` : "No successful retrievals", "search"),
      card("Reported tokens", a.tokens == null ? "—" : num(a.tokens),
        a.requests ? `${num(a.reported)} of ${num(a.requests)} requests reported` : "No model requests observed", "agent")
    ].join("");
    drawTrend(d, bins);

    const statuses = [...counts].sort((a, b) => b[1] - a[1]).map(([s, count]) => {
      const [name, color] = states.get(s) || [s, "var(--soft)"];
      return [name, count, color];
    });
    let offset = 0;
    const stops = statuses.map(([, count, color]) => {
      const from = offset;
      offset += 100 * count / total;
      return `${color} ${from}% ${offset}%`;
    });
    el("[data-outcomes]").innerHTML = `<h2>Run status</h2><p class="metric-note">Current state of runs started in this window</p>
      <div class="metric-distribution"><div class="metric-ring" ${total ? `style="background:conic-gradient(${stops.join(",")})"` : ""}>
      <div><strong>${num(total)}</strong><small>${total === 1 ? "run" : "runs"}</small></div></div>
      ${total ? legend(statuses, total) : '<p class="metric-note">No runs in this window.</p>'}</div>`;

    const outcomes = [["With results", hits, "var(--green)"], ["Empty results", calls - errors - hits, "var(--blue)"], ["Errors", errors, "var(--red)"]];
    el("[data-summary]").innerHTML = `<h2>Context retrieval</h2>${available ?
      `<p class="metric-note">${num(calls)} retrieval calls in this window</p>${segments(outcomes)}${legend(outcomes)}
      ${ledger([["Mean latency", ms(calls ? sum(lookups, "elapsed_us") / calls : null)], ["Returned context", bytes(sum(rows, "context_bytes"))]])}` :
      '<p role="alert" class="metric-note">Context collector unavailable.</p>'}`;
    el("[data-agent]").innerHTML = `<h2>Agent usage</h2>
      <p class="metric-note">${num(a.reported)} of ${num(a.requests)} model requests supplied a token total.</p>
      ${segments([["Reported", a.reported, "var(--blue)"], ["Unreported", a.requests - a.reported, "var(--rule)"]])}
      ${ledger([["Reported tokens", num(a.tokens)], ["Input", num(a.input_tokens)], ["Output", num(a.output_tokens)],
        ["Estimated input", num(a.estimated)], ["Tool calls", num(a.tools)], ["Skill invocations", num(a.skills)]])}
      ${a.limited ? '<p class="metric-note">At least one worker reached its activity limit. Usage totals are partial.</p>' : ""}`;
    el("[data-operations] > div").innerHTML = rows.length ? table(
      ["Backend", "Operation", "Calls", "With results", "Errors", "Items", "Mean", "Slowest", "Context", "Truncated", "Fallbacks"],
      rows.map(r => [r.backend === r.requested ? backend(r.backend) : backend(r.requested) + " → " + backend(r.backend),
        operation(r.operation), num(r.calls), lookups.includes(r) ? num(r.hits) : "—", num(r.errors),
        lookups.includes(r) ? num(r.items) : "—", ms(r.elapsed_us / r.calls), ms(r.max_us), bytes(r.context_bytes), num(r.truncated), num(r.fallbacks)]))
      : `<p class="metric-note">${available ? "No context operations recorded in this window." : "Context collector unavailable."}</p>`;
    const budgets = [];
    if (sum(rows, "budget_bytes")) budgets.push(["Context byte budget used", bytes(sum(rows, "budgeted_bytes")) + " of " + bytes(sum(rows, "budget_bytes"))]);
    if (sum(rows, "token_packets")) budgets.push(["Context token budget used", `${num(sum(rows, "model_tokens"))} of ${num(sum(rows, "budget_tokens"))} tokens across ${num(sum(rows, "token_packets"))} packets`]);
    if (budgets.length) el("[data-operations] > div").insertAdjacentHTML("beforeend", ledger(budgets));

    const lessons = d.lessons;
    const recalls = lookups.filter(r => r.operation === "lesson_recall");
    el("[data-memory]").innerHTML = `<h2>Workflow memory</h2>${lessons.status === "available" ?
      ledger([["Active lessons", num(lessons.active)], ["Embedded in current model", num(lessons.embedded)], ["Retired", num(lessons.retired)],
        ["Active lesson text", bytes(lessons.note_bytes)], ["Stored vectors", bytes(lessons.vector_bytes)]]) :
      `<p class="metric-note">${lessons.status === "disabled" ? "Workflow memory is disabled." : "Workflow memory inventory is unavailable."}</p>`}
      <p class="metric-note">${num(d.staged)} feedback records currently staged for delivery.</p>
      ${recalls.length ? ledger([["Lexical candidates", num(sum(recalls, "lexical"))], ["Vector candidates", num(sum(recalls, "semantic"))],
        ["Reinforced candidates", num(sum(recalls, "reinforced"))], ["Embedding failures", num(sum(recalls, "embedding_errors"))]]) : ""}`;
    const peak = rows.map(r => r.peak_rss).filter(Number.isFinite);
    el("[data-graph]").innerHTML = `<h2>Graph indexes</h2>${d.indexes.length ? d.indexes.map(r =>
      `<div class="metric-index"><h3>${esc(backend(r.backend))} · ${esc(r.generation.slice(0, 10))}</h3>
      <p class="metric-note">Last observed ${esc(at(r.observed))}</p>
      ${ledger([["Index size", bytes(r.index_bytes)], ["Nodes", num(r.nodes)], ["Edges", num(r.edges)],
        ["Files", num(r.files)], ["Indexed lines", num(r.lines)]])}</div>`).join("") :
      `<p class="metric-note">${available ? "No graph index observed in this window." : "Context collector unavailable."}</p>`}
      <p class="metric-note">Peak reporting process RAM · ${bytes(peak.length ? Math.max(...peak) : null)}</p>`;

    const prev = select.value;
    runs = d.runs;
    select.innerHTML = runs.map(r => `<option value="${esc(r.id)}">${esc(r.template_id)} · ${esc(at(r.created))} · ${esc(r.status)} · ${esc(r.id.slice(0, 8))}</option>`).join("") || "<option>No visible Hermes runs</option>";
    select.disabled = !runs.length;
    if (runs.some(r => r.id === prev)) select.value = prev;
    inspect();
    el(".metrics-layout").hidden = false;
  }

  async function refresh() {
    clearTimeout(timer);
    const request = ++seq;
    const status = el("[data-status]");
    status.textContent = "Loading metrics…";
    try {
      const d = await api("metrics?hours=" + el("[data-window]").value);
      if (!root.isConnected || request !== seq) return;
      paint(d);
      status.textContent = at(d.since) + " – " + at(d.until) + " · Inventory reflects the latest observation.";
    } catch (e) {
      if (root.isConnected && request === seq) {
        status.textContent = "Could not load metrics. " + e.message;
        el(".metrics-layout").hidden = true;
      }
    }
    if (root.isConnected && request === seq) timer = setTimeout(() => { if (root.isConnected) refresh(); }, 30000);
  }
  select.onchange = inspect;
  el("[data-window]").onchange = el("[data-refresh]").onclick = refresh;
  refresh();
}
