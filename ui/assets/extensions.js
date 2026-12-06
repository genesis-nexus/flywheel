export function extensionCatalog(root, {api,esc,editable,admin}) {
  const form = editable ? `<form data-import>
    <div class="hub-card-head"><h3>Import a GitHub package</h3></div>
    <label>GitHub repository or package link<input name="repo" list="workspace-repositories" required placeholder="Choose a repository or paste a link"></label>
    <label>Extension type<select name="kind"><option value="skill">Skill</option>${admin ? '<option value="plugin">Hermes plugin</option><option value="mcp">MCP server</option>' : ''}</select></label>
    <label>Install name<input name="name" required pattern="[a-z][a-z0-9_\\-]{0,47}" placeholder="code-review"></label>
    <label>Branch, tag or commit<input name="ref" placeholder="Default branch"></label>
    <label>Package directory<input name="directory" placeholder="skills/code-review"></label>
    <label data-extra="mcp" hidden>Server entry file<input name="entry" placeholder="server.py"></label>
    <label data-extra="plugin" hidden>Plugin toolset (optional)<input name="toolset" placeholder="calculator"></label>
    <button class="primary">Import revision</button></form>` : "";
  root.innerHTML = `${form}<p role="status" data-message></p><h3>Available revisions</h3>
    <p class="hint">Enable a revision for your next Hermes coding or PR review run. Executable plugins and MCP servers are imported by administrators.</p>
    <div class="hub-grid" data-list></div>`;
  const message=root.querySelector("[data-message]"), list=root.querySelector("[data-list]");
  async function refresh() {
    const rows=await api("extensions");
    list.innerHTML = rows.map(r=>`<article class="hub-card"><h3>${esc(r.name)}</h3>
      <p>${esc(({mcp:"MCP server",plugin:"Hermes plugin",skill:"Skill"})[r.kind])} · ${r.enabled ? "Enabled for my runs" : "Available"}</p>
      <a target="_blank" rel="noopener noreferrer" href="https://github.com/${esc(r.repo)}/tree/${esc(r.revision)}${r.directory ? "/"+r.directory.split("/").map(encodeURIComponent).join("/") : ""}">${esc(r.repo)} @ ${esc(r.revision.slice(0,12))}</a>
      ${editable ? `<button type="button" class="subtle" data-select="${esc(r.id)}" data-enabled="${r.enabled ? "1":"0"}">${r.enabled ? "Disable" : "Enable for my runs"}</button>` : ""}</article>`).join("") || '<p class="muted">No GitHub revisions imported yet.</p>';
  }
  const importer = root.querySelector("form");
  if (importer) {
    importer.elements.kind.onchange=()=>{
      for (const el of importer.querySelectorAll("[data-extra]")) el.hidden = el.dataset.extra!==importer.elements.kind.value;
      importer.elements.entry.required=importer.elements.kind.value==="mcp";
    };
    importer.onsubmit=async e=>{
      e.preventDefault();
      const button=importer.querySelector("button");
      if(button.disabled)return;
      button.disabled=true; message.textContent="Fetching and verifying the GitHub revision…";
      try {
        await api("extensions/import",Object.fromEntries(new FormData(importer)));
        await refresh(); message.textContent="Revision imported. Enable it to use it in your runs.";
      } catch(err){message.textContent=err.message;} finally {button.disabled=false;}
    };
  }
  list.onclick=async e=>{
    const button=e.target.closest("[data-select]");
    if (!button || button.disabled)return;
    button.disabled=true;
    try {
      await api("extensions/select",{id:button.dataset.select,enabled:button.dataset.enabled!=="1"});
      await refresh(); message.textContent="Selection saved for future runs.";
    } catch(err){message.textContent=err.message;button.disabled=false;}
  };
  refresh().catch(err=>{message.textContent=err.message;});
}

export function activityPanel() {
  return '<section class="agent-activity" data-run-activity aria-label="Agent activity"></section>';
}

const number = n => Number.isFinite(n) ? n.toLocaleString() : "Unreported";
const live = status => ["running", "queued"].includes(status);
const statusText = {queued:"Waiting for a runner", running:"Running", review:"Waiting for review",
  completed:"Completed", failed:"Failed", rejected:"Rejected", cancelled:"Stopped", budget_blocked:"Budget limit reached"};
const hermesAdapters = ["hermes-coding","hermes-pr-review"];
const labels = {observer:"Hermes connected",request:"Requested a model response",response:"Received a model response",
  subscription:"Subscription request",tool_start:"Started tool",tool_end:"Finished tool",skill:"Loaded skill",limit:"Activity recording limit reached"};
const outcomes = {ok:"Succeeded",success:"Succeeded",error:"Failed",failed:"Failed",blocked:"Blocked",
  timeout:"Timed out",cancelled:"Cancelled",unknown:"Outcome unreported"};
const failures = new Set(["error","failed","blocked","timeout","cancelled"]);
const mounted = new WeakMap();

function usageDetails(a,esc) {
  const u=a.usage;
  const series=(pairs)=>pairs.map(([k,v])=>`<div><dt>${esc(k)}</dt><dd>${esc(number(v))}</dd></div>`).join("");
  return `
      <p>${a.observed ? "Hermes observer connected." : (live(a.status) ? "Waiting for the Hermes observer." : "No Hermes observer receipt was recorded for this run.")}
      ${u.reported} of ${u.calls} model requests supplied a token total.${a.limited ? " Activity limit reached. Totals are partial." : ""}</p>
      ${u.calls ? `<meter class="usage-coverage" min="0" max="${u.calls}" value="${u.reported}" aria-label="Model requests with reported token totals">${u.reported} / ${u.calls}</meter>` : ""}
      <dl class="ledger">${series([["Reported tokens",u.total],["Input",u.input],["Output",u.output],
        ["Cache read",u.cached],["Cache write",u.cache_write],["Reasoning",u.reasoning],["Estimated input",u.estimate]])}</dl>
      <p class="hint">Usage is measured per model request. Estimates and token details are shown separately.</p>
      ${a.models.length ? `<h4>By attempt and model</h4><ul>${a.models.map(m=>`<li>Attempt ${m.attempt} · ${esc(m.model)} · ${number(m.total)} tokens · ${m.reported}/${m.calls} reported · ${m.failed} failed</li>`).join("")}</ul>` : ""}
      ${a.context && Object.values(a.context).some(n=>n!=null) ? `<h4>Largest observed request values</h4><dl class="ledger">${series([["Input tokens",a.context.input],["Estimated input tokens",a.context.estimate],["Messages",a.context.messages],["Tools offered",a.context.tools_offered],["Request characters",a.context.request_chars]])}</dl>` : ""}
      ${a.context && ["session_db_bytes","session_wal_bytes","memory_note_bytes","user_note_bytes"].some(k=>a.context[k]!=null) ? `<h4>Peak observed Hermes file sizes (bytes)</h4><dl class="ledger">${series([["Session SQLite",a.context.session_db_bytes],["SQLite write-ahead log",a.context.session_wal_bytes],["Agent memory file",a.context.memory_note_bytes],["User memory file",a.context.user_note_bytes]])}</dl>` : ""}
      <h4>Skills invoked</h4><p>${Object.entries(a.skills).map(([name,n])=>esc(name)+" × "+n).join(" · ") || "No skill invocations recorded."}</p>
      <h4>Tools used</h4>${Object.keys(a.tools).length ? `<ul>${Object.entries(a.tools).map(([name,t])=>`<li>${esc(name)} · ${t.calls} calls · ${t.failed} failed · ${t.running} awaiting completion${t.duration_ms==null ? "" : " · "+number(t.duration_ms)+" ms"}</li>`).join("")}</ul>` : "<p>No tool calls recorded.</p>"}
      ${a.extensions.length ? `<p class="hint">Extensions pinned for this run · ${a.extensions.map(p=>esc(p.name)+" @ "+esc(p.revision.slice(0,8))).join(" · ")}</p>` : ""}`;
}

function hermesEntry(event, fallbackStep) {
  const info = [];
  if (event.call) info.push("Call " + event.call);
  if (event.status) info.push(outcomes[event.status] || event.status);
  if (event.duration != null) info.push(number(event.duration) + " ms");
  if (event.http_status != null) info.push("HTTP " + event.http_status);
  if (event.total != null) info.push(number(event.total) + " tokens");
  return {...event, step:event.step ?? fallbackStep, priority:1, info:info.join(" · "),
    title:event.message || [labels[event.kind], event.name].filter(Boolean).join(" · "),
    failed:failures.has(event.status) || event.message === "Independent check failed"};
}

function buildEntry(event, step) {
  const stages = {started:"Started the build",building:"Preparing the candidate change",validating:"Checking the candidate change"};
  const label = value => String(value || "").replaceAll("_"," ");
  const titles = {progress:stages[event.phase],validation:"Validation · " + label(event.proof?.verdict),
    publish_intent:"Preparing to publish the change", effect_receipt:label(event.effect) + " · " + label(event.status),
    usage:"Recorded build usage",cancel_ack:"Acknowledged cancellation",outcome:"Build outcome · " + label(event.status)};
  return {seq:event.seq, attempt:event.attempt, step, title:titles[event.kind] || label(event.kind),
    info:event.head_sha ? "Revision " + event.head_sha.slice(0,8) : ""};
}

function activityEntries(events, observed, phases, steps) {
  const hermesSteps = steps.map((s,i)=>hermesAdapters.includes(s.adapter) ? i : null).filter(i=>i!=null);
  const fallbackStep = hermesSteps.length===1 ? hermesSteps[0] : null;
  const entries = events.map(e=>({...e, info:e.actor && !["runner","engine","evaluator","verifier","memory"].includes(e.actor) ? "By " + e.actor : "",
    title:({"Claimed agent step":"Started the agent step",
    "Recorded step outcome":"Saved the agent’s output","Requested owner review":"Requested review"})[e.message] || e.message,
    // Engine timestamps have second precision. Closing events follow observer receipts in the same second.
    priority:e.phase==="checking_output" || ["Recorded step outcome","Candidate failed independent verification",
      "Completed workflow","Stopped coding run"].includes(e.message) || (e.actor==="runner" && !e.phase && e.message!=="Claimed agent step") ? 2 : 0}));
  entries.push(...phases.map(e=>hermesEntry(e,fallbackStep)), ...observed.map(e=>hermesEntry(e,fallbackStep)));
  return entries.sort((a,b)=>Math.floor(a.at)-Math.floor(b.at) || (a.attempt??0)-(b.attempt??0) ||
    (a.step??steps.length)-(b.step??steps.length) || a.priority-b.priority || a.at-b.at);
}

export function mountActivity(root, initialRun, api, esc, {gateway = !!document.querySelector('meta[name="flywheel-extensions"]'), inspect = false} = {}) {
  if (!root) return;
  if (mounted.has(root)) return mounted.get(root)(initialRun);
  let run = initialRun, data, build = [], oldest, timer, loading = false;
  const pages = new Map();
  let historyVersion = 0, historyKey;
  let hasEarlier = false, fetchingEarlier = false, signature, usageSignature, newSnapshot = false;
  const dialog = root.closest("dialog");
  const active = () => root.isConnected && (!dialog || dialog.open);
  const runRoute = "runs/" + encodeURIComponent(run.id) + "/activity";
  const steps = () => data?.steps?.length ? data.steps : run.workflow?.steps || [];
  const isHermes = () => hermesAdapters.includes(run.template_id) || steps().some(s=>hermesAdapters.includes(s.adapter));
  const nativeStep = () => steps().findIndex(s=>s.adapter==="pilot-native");
  const telemetry = () => gateway;
  root.classList.add("agent-activity");
  root.innerHTML = `<div class="activity-heading"><h3>Agent activity</h3><span data-status role="status"></span></div>
    <div class="activity-toolbar"><label hidden>Show activity for <select data-step></select></label>
    <button class="subtle" type="button" data-earlier hidden>Load earlier activity</button></div>
    <div class="activity-scroll" tabindex="0" role="region" aria-label="Activity in chronological order"><ol></ol></div>
    <button class="subtle" type="button" data-latest hidden>Jump to latest</button>
    <p class="hint" data-problem role="status" hidden></p><button class="subtle" type="button" data-retry hidden>Refresh activity</button>
    <details data-usage hidden><summary>Model and tool usage</summary><div></div></details>`;
  const el = q => root.querySelector(q);
  const scroll = el(".activity-scroll"), list = el("ol"), select = el("[data-step]");
  const earlier = el("[data-earlier]"), latest = el("[data-latest]"), usage = el("[data-usage]");
  const problem = el("[data-problem]"), retry = el("[data-retry]");
  const atEnd = () => scroll.scrollHeight-scroll.clientHeight-scroll.scrollTop < 12;
  scroll.onscroll = () => { latest.hidden = atEnd(); };
  latest.onclick = () => { scroll.scrollTop = scroll.scrollHeight; latest.hidden = true; scroll.focus({preventScroll:true}); };
  select.onchange = () => { signature = null; paint(); };
  function paint() {
    const workflow = steps();
    const status = (inspect || !run.status ? data?.status : null) || run.status;
    const native = nativeStep();
    const state = native>=0 && status==="queued" && build.length ? "Build in progress" : statusText[status] || "";
    const cursor = (inspect ? data?.cursor : null) ?? run.cursor ?? data?.cursor;
    const attempt = (inspect ? data?.attempt : null) ?? run.attempt ?? data?.attempt;
    const summary = [state,live(status) && workflow[cursor]?.name,live(status) && attempt && "Attempt " + attempt].filter(Boolean).join(" · ");
    if (el("[data-status]").textContent!==summary) el("[data-status]").textContent = summary;
    el("[data-status]").classList.toggle("activity-live",live(status));
    const options = workflow.map((s,i)=>s.adapter ? `<option value="${i}">${esc(s.name)}</option>` : "").join("");
    if (select.dataset.options !== options) {
      select.dataset.options = options;
      select.innerHTML = '<option value="">All steps</option>' + options;
      select.parentElement.hidden = select.options.length <= 2;
    }
    const events = (inspect ? data?.events : run.events) || data?.events || [];
    const key = JSON.stringify([status, events, data?.phases, workflow, historyVersion, build, select.value]);
    if (key!==historyKey) {
      historyKey = key;
      drawHistory(events,workflow,native,status);
    }
    earlier.hidden = !hasEarlier;
    usage.hidden = !data || !(isHermes() || data.observed);
    if (!usage.hidden) {
      const content = usageDetails(data,esc);
      if (content!==usageSignature) { usage.querySelector("div").innerHTML = content; usageSignature = content; }
    }
  }
  function drawHistory(events,workflow,native,status) {
    const items = native>=0 && build.length ? build.map(e=>buildEntry(e,native)) :
      activityEntries(events, [...pages.values()], data?.phases || [], workflow);
    const visible = items.filter(e=>select.value==="" || e.step===Number(select.value));
    const empty = select.value!=="" ? "No activity recorded for this step yet." : live(status) ?
      "Waiting for the first agent update." : "No agent activity was recorded for this run.";
    let group;
    const html = visible.map(e=>{
      const step = workflow[e.step];
      const context = [e.attempt!=null && "Attempt " + e.attempt, step?.name, step?.adapter].filter(Boolean).join(" · ");
      const date = e.at!=null ? new Date(e.at*1000) : null;
      const time = date ? `<time datetime="${date.toISOString()}" title="${esc(date.toLocaleString())}">${esc(date.toLocaleTimeString())}</time>` : `<span>#${esc(e.seq)}</span>`;
      const heading = context && context!==group ? `<small class="activity-group">${esc(context)}</small>` : "";
      group = context;
      return `<li>${heading}<div class="activity-line${e.failed?" activity-failed":""}">${time}<div><strong>${esc(e.title)}</strong>${e.info?`<small>${esc(e.info)}</small>`:""}</div></div></li>`;
    }).join("") || `<li class="activity-empty">${esc(empty)}</li>`;
    if (html!==signature) {
      const follow = signature==null || atEnd();
      const previousTop = scroll.scrollTop;
      list.innerHTML = html;
      scroll.scrollTop = follow ? scroll.scrollHeight : previousTop;
      latest.hidden = atEnd();
      signature = html;
    }
  }
  function showError(message) {
    problem.textContent = message ? "Activity updates paused. " + message : "";
    problem.hidden = retry.hidden = !message;
  }
  function remember(batch) {
    for (const event of batch.timeline) {
      if (!pages.has(event.seq)) { pages.set(event.seq,event); historyVersion++; }
    }
  }
  function updateEarlier(batch) {
    oldest = batch.before;
    hasEarlier = oldest!=null;
  }
  earlier.onclick = async () => {
    if (fetchingEarlier || oldest==null) return;
    fetchingEarlier = earlier.disabled = true;
    try {
      const batch = await api(runRoute + "?before=" + oldest);
      if (!active()) return;
      const height = scroll.scrollHeight, top = scroll.scrollTop;
      remember(batch); updateEarlier(batch); paint();
      scroll.scrollTop = top + scroll.scrollHeight-height;
      showError("");
    } catch (err) { if (active()) showError(err.message); }
    finally { fetchingEarlier = earlier.disabled = false; }
  };
  async function poll() {
    clearTimeout(timer);
    if (!active() || loading) return;
    loading = true;
    newSnapshot = false;
    try {
      if (nativeStep()>=0) {
        const journal = await api("builds/" + encodeURIComponent(run.id) + "/events");
        if (!active()) return;
        build = journal;
      } else if (telemetry()) {
        const batch = await api(runRoute);
        if (!active()) return;
        if (!data?.timeline.length) updateEarlier(batch);
        // A burst can span more than one polling window. Fill the gap before joining the pages.
        const previous = data?.timeline.at(-1)?.seq;
        let gap = batch;
        while (previous!=null && gap.before!=null && gap.before>previous && active()) {
          gap = await api(runRoute + "?before=" + gap.before);
          if (active()) remember(gap);
        }
        if (!active()) return;
        remember(batch); data = batch;
      } else return;
      paint(); showError("");
    } catch (err) { if (active()) showError(err.message); }
    finally {
      loading = false;
      if (active() && (telemetry() || nativeStep()>=0) && (newSnapshot || live(inspect ? data?.status || run.status : run.status || data?.status)))
        timer = setTimeout(poll,newSnapshot ? 0 : 1800);
    }
  }
  retry.onclick = poll;
  mounted.set(root,next=>{
    const changed = run.status!==next.status || run.cursor!==next.cursor || run.attempt!==next.attempt;
    run = next; paint();
    if (changed) { newSnapshot = true; poll(); }
  });
  paint(); poll();
}
