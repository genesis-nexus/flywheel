import { activityPanel, mountActivity } from "/assets/extensions.js";
import { createBoard } from "/intake-board.js";
const $ = (q, root = document) => root.querySelector(q);
const form = $("#source");
const connectionForm = $("#connection-editor");
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const options = rows => rows.map(([v,label]) => `<option value="${esc(v)}">${esc(label)}</option>`).join("");
const labels = {jira:["Jira search filter (JQL)","Status that means ready"],qmetry:["Configured collection","Ready status or ID"],issues:["Repository","Issue label (optional)"],pr_review:["Worker repository","Ready label"],issue_to_pr:["Worker repository","Ready label"],dependabot:["Repository","Severity (optional)"],scanning:["Repository","Git ref (optional)"],projects:["Project node ID","Ready option"]};
const providerFor = kind => ["jira","qmetry","upload"].includes(kind) ? kind : "github";
const providerNames = {github:"GitHub", jira:"Jira Cloud", qmetry:"QMetry"};
const publishingSetup = new URLSearchParams(location.search).get("setup")==="publishing";
let state, hub;
let editingConnection, connectionTrigger;
const repositoryKinds = ["issues","dependabot","scanning"];
const isRepository = name => /^[a-z0-9-]+\/[a-z0-9_.-]+$/i.test(name);
let suggestedDestination = "";
function reviewSummary() {
  const reviewer = form.elements.reviewer.value;
  const auto = !form.elements.automatic.disabled && form.elements.automatic.value;
  $("#review-summary").textContent = (auto ? "New matches start automatically." : "New items go to the intake inbox for review.") +
    (reviewer ? " Reviewer · " + reviewer : " Choose a reviewer in Advanced settings.");
}
form.elements.automatic.onchange = form.elements.reviewer.onchange = reviewSummary;
function updateWatchRepository() {
  const value = $("#watch-repository").value;
  if (!form.elements.repository.value || form.elements.repository.value === suggestedDestination) {
    form.elements.repository.value = value;
  }
  form.elements.selector.value = value;
  suggestedDestination = value;
}
function sourceFields() {
  const kind = form.elements.kind.value;
  const repoKind = repositoryKinds.includes(kind);
  const connection = state.connections.find(c=>c.name===form.elements.connection.value);
  const repos = (connection?.resources || []).filter(isRepository);
  const chosen = form.elements.selector.value;
  const watch = $("#watch-repository");
  watch.disabled = $("#watch-field").hidden = !repoKind;
  watch.required = repoKind;
  if (repoKind) {
    const prompt = !connection ? "Connect GitHub first" : !repos.length ? "No repositories available" : "Choose a repository";
    watch.innerHTML = options([["",prompt], ...repos.map(r=>[r,r])]);
    watch.value = repos.includes(chosen) ? chosen : repos.length === 1 ? repos[0] : "";
    updateWatchRepository();
  }
  const selector = $("#selector-field");
  (kind === "jira" ? $("#routing-options") : $("#remote")).prepend(selector);
  selector.hidden = repoKind || kind === "upload";
  form.elements.selector.required = !repoKind && !["upload","pr_review","issue_to_pr"].includes(kind);
  const destination = $("#destination-field");
  (repoKind ? $("#routing-options") : $("#routing-title").nextElementSibling).append(destination);
  const audience = kind !== "upload" && connection?.audience;
  const reviewers = hub.reviewers.filter(r=>!audience || audience.includes(r));
  const selected = form.elements.reviewer.value;
  form.elements.reviewer.innerHTML = options(reviewers.map(r=>[r,r]));
  if (reviewers.includes(selected)) form.elements.reviewer.value = selected;
  else if (reviewers.includes(hub.user.id)) form.elements.reviewer.value = hub.user.id;
  form.elements.reviewer.required = true;
  reviewSummary();
}
$("#watch-repository").onchange = updateWatchRepository;
form.elements.connection.onchange = sourceFields;
async function api(path, body) {
  const headers = {Authorization:"Bearer "+(sessionStorage.getItem("fw-token") || "")};
  const config = {headers};
  if (body !== undefined) {
    headers["Content-Type"]="application/json";
    Object.assign(config,{method:"POST",body:JSON.stringify(body)});
  }
  const res = await fetch(path, config);
  const obj = await res.json();
  if (!res.ok) throw Error(obj.error || "Request failed");
  return obj;
}
const intake = (action, body) => api("/api/intake/"+action, body);
function kindChanged() {
  const k = form.elements.kind.value;
  const remote = k !== "upload";
  const issueRecipe = ["issue_to_pr","pr_review"].includes(k);
  for (const name of ["repository","selector"]) form.elements[name].readOnly = issueRecipe;
  for (const name of ["template","family","on_change"]) form.elements[name].disabled = issueRecipe;
  const cloud = form.elements.target.querySelector('option[value="fargate"]');
  if (cloud) cloud.disabled = issueRecipe;
  if (issueRecipe) {
    form.elements.template.value = k==="pr_review"?"hermes-pr-review":"hermes-coding";
    form.elements.repository.value = form.elements.selector.value = state.issue_repository || "";
    if (form.elements.target.value === "fargate") form.elements.target.value = "central";
    form.elements.on_change.value = "";
    form.elements.family.value = k==="pr_review"?"github-pr-review":"github-issue-to-pr";
  }
  $("#issue-setup").hidden = !issueRecipe || Boolean(state.issue_repository);
  $("#upload-guidance").hidden = remote;
  for (const id of ["remote","poll-settings"]) {
    const fields = $("#"+id);
    fields.hidden = fields.disabled = !remote;
  }
  $("#source-connection-field").hidden = !remote;
  form.elements.connection.disabled = !remote;
  $("#launch-mode").hidden = !remote;
  form.elements.automatic.disabled = !remote;
  $("#extra").hidden = k!=="projects";
  $("#ecosystem").hidden = k!=="dependabot";
  $("#tool").hidden = $("#rule").hidden = k!=="scanning";
  $("#status").hidden = k!=="projects";
  $("#criteria").hidden = k!=="jira";
  form.elements.selector.required = remote && !issueRecipe;
  form.elements.ready.required = k==="jira" || issueRecipe;
  if (!labels[k]) {
    $("#connection-needed").hidden = true;
    sourceFields();
    return;
  }
  [$("#selector-label").textContent,$("#ready-label").textContent] = labels[k];
  form.elements.selector.placeholder = k==="jira" ? "issuetype = Story" : ["issues","dependabot","scanning"].includes(k) ? "owner/repository" : "";
  form.elements.ready.placeholder = k==="jira" ? "Ready for development" : "";
  const provider = providerFor(k);
  const connections = state.connections.filter(x=>x.provider===provider);
  $("#source-connection-field").hidden = connections.length === 1;
  const canAdd = state.manage_connections && ["github","jira"].includes(provider);
  $("#connection-needed").hidden = connections.length > 0;
  $("#connection-note").textContent = canAdd ? `Connect ${providerNames[provider]} to read from this source.`
    : "Ask your workspace operator to add a matching connection profile.";
  const add = $("#add-source-connection");
  add.hidden = !canAdd || connections.length > 0;
  add.textContent = `Add ${providerNames[provider]} connection`;
  const select = form.elements.connection;
  const selected = select.value;
  select.innerHTML = options(connections.length ? connections.map(x=>[x.name,x.label || x.name]) : [["","No connection available"]]);
  if (connections.some(x=>x.name===selected)) select.value = selected;
  const includesWorker = c=>c?.resources?.some(r=>r.toLowerCase()===state.issue_repository?.toLowerCase());
  if (issueRecipe && !includesWorker(connections.find(c=>c.name===select.value))) {
    const matching = connections.find(includesWorker);
    if (matching) select.value = matching.name;
  }
  sourceFields();
}
function renderConnections() {
  const repos = new Set(state.connections.filter(c=>c.provider==="github").flatMap(c=>c.resources || []).filter(isRepository));
  $("#destination-repositories").replaceChildren(...[...repos].sort().map(name=>new Option(name,name)));
  $("#add-connection").hidden = !state.manage_connections;
  $("#connections-panel").hidden = !state.manage_connections && !state.connections.length;
  $("#connection-empty").hidden = state.connections.length > 0;
  $("#connection-list").innerHTML = state.connections.map(connection=>{
    const count = connection.resources?.filter(isRepository).length;
    const scope = count !== undefined ? count + (count===1 ? " repository" : " repositories") : connection.projects?.join(", ") || "Managed by launcher";
    return `<li><div><strong>${esc(connection.label || connection.name)}</strong>
      <small>${esc(providerNames[connection.provider] || connection.provider)} · ${esc(scope)}</small></div>
      ${connection.label ? `<button type="button" class="secondary" data-edit-connection="${esc(connection.name)}" aria-label="Edit ${esc(connection.label)}">Edit</button>` : ""}</li>`;
  }).join("");
}
function connectionProviderChanged() {
  const github = connectionForm.elements.provider.value==="github";
  const fields = connectionForm.elements;
  const app = github && fields.auth_method.value === "app";
  const saved = state.connections.find(c=>c.name===editingConnection);
  for (const [id, active] of [["github-connection-fields",github],["github-app-fields",app],["jira-connection-fields",!github]]) {
    const fields = $("#"+id);
    fields.hidden = fields.disabled = !active;
  }
  const restricted = github && saved && !saved.discovered;
  $("#legacy-scope").hidden = !restricted;
  fields.repositories.disabled = !restricted || $("#expand-scope").checked;
  fields.auth_method.querySelector('[value="app"]').disabled = restricted && !$("#expand-scope").checked;
  $("#token-field").hidden = fields.token.disabled = app;
  const keepToken = saved && saved.auth_method !== "app";
  fields.token.required = !app && !keepToken;
  const keepKey = saved?.app_id && saved.app_id===fields.app_id.value;
  fields.pem.required = app && !keepKey;
  $("#pem-help").textContent = keepKey ? "Leave empty to keep the saved key." : "Choose the private key downloaded from the installed GitHub App.";
  $("#github-connection-fields p").hidden = restricted && !$("#expand-scope").checked;
  $("#connection-token-label").textContent = github ? "Personal access token" : "API token";
  $("#connection-token-help").textContent = keepToken
    ? "Leave blank to keep the saved token."
    : publishingSetup ? "For draft pull requests, grant read and write access to Contents and Pull requests."
    : github ? "For GitHub issues, grant read access to Issues and Metadata."
      : "Use an API token for this Atlassian account.";
}
function openConnection(trigger, provider, connection) {
  if ($("#save-connection").disabled) return;
  if (!connectionForm.hidden) {
    $("#connection-form-title").focus();
    return;
  }
  connectionTrigger = trigger;
  editingConnection = connection?.name;
  connectionForm.reset();
  const controls = connectionForm.elements;
  controls.provider.value = provider;
  $("#connection-providers").disabled = Boolean(connection);
  controls.name.value = connection?.label || "";
  controls.auth_method.value = connection?.auth_method || "pat";
  controls.app_id.value = connection?.app_id || "";
  controls.repositories.value = connection && !connection.discovered ? connection.resources?.join(", ") || "" : "";
  $("#connection-options").open = false;
  controls.site.value = connection?.site || "";
  controls.email.value = connection?.email || "";
  controls.projects.value = connection?.projects?.join(", ") || "";
  controls.cloud_id.value = connection?.cloud_id || "";
  $("#connection-audience").innerHTML = hub.reviewers.filter(id=>id!==hub.user.id).map(id=>
    `<label><input type="checkbox" name="audience" value="${esc(id)}"${connection?.audience.includes(id) ? " checked" : ""}> ${esc(id)}</label>`
  ).join("");
  $("#connection-reviewers").hidden = !$("#connection-audience").childElementCount;
  $("#connection-form-title").textContent = connection ? "Edit connection" : "Add connection";
  $("#connection-error").textContent = "";
  $("#connection-status").textContent = "";
  connectionProviderChanged();
  $("#editor").hidden = true;
  connectionForm.hidden = false;
  $("#add-connection").setAttribute("aria-expanded", "true");
  $("#connection-form-title").focus();
}
function closeConnection() {
  connectionForm.reset();
  connectionForm.hidden = true;
  $("#editor").hidden = false;
  $("#add-connection").setAttribute("aria-expanded", "false");
}
$("#add-connection").onclick = e=>openConnection(e.currentTarget, "github");
$("#add-source-connection").onclick = e=>openConnection(e.currentTarget, providerFor(form.elements.kind.value));
$("#connection-list").onclick = e=>{
  const button = e.target.closest("[data-edit-connection]");
  if (!button) return;
  const connection = state.connections.find(x=>x.name===button.dataset.editConnection);
  openConnection(button, connection.provider, connection);
};
$("#cancel-connection").onclick = ()=>{
  closeConnection();
  if (publishingSetup) {
    location.assign("/?setup=publishing#/setup");
    return;
  }
  (connectionTrigger?.isConnected && !connectionTrigger.hidden ? connectionTrigger : $("#add-connection")).focus();
};
$("#connection-providers").onchange = ()=>{
  connectionForm.elements.token.value = "";
  $("#connection-error").textContent = "";
  connectionProviderChanged();
};
connectionForm.elements.auth_method.onchange = ()=>{
  connectionForm.elements.token.value = connectionForm.elements.pem.value = "";
  connectionProviderChanged();
};
connectionForm.elements.app_id.oninput = connectionProviderChanged;
$("#expand-scope").onchange = ()=>{
  if (!$("#expand-scope").checked) connectionForm.elements.auth_method.value = "pat";
  connectionProviderChanged();
};
connectionForm.onsubmit = async e=>{
  e.preventDefault();
  const fields = new FormData(connectionForm);
  const payload = {...Object.fromEntries(fields), id:editingConnection,
    provider:connectionForm.elements.provider.value, audience:fields.getAll("audience")};
  if ($("#expand-scope").checked) payload.discover_all = true;
  delete payload.pem;
  const save = $("#save-connection");
  if (save.disabled) return;
  const controls = [...connectionForm.querySelectorAll("input, select, button")].filter(el=>!el.matches(":disabled"));
  controls.forEach(el=>{ el.disabled = true; });
  save.textContent = payload.provider==="github" && !payload.repositories ? "Loading repositories…" : "Saving…";
  $("#connection-error").textContent = "";
  try {
    const pem = connectionForm.elements.pem;
    if (payload.auth_method==="app" && pem.files.length) {
      if (pem.files[0].size > 16384) throw Error("Choose a private key file of up to 16 KB.");
      payload.private_key_pem = await pem.files[0].text();
    }
    const result = await intake("save-connection",payload);
    connectionForm.elements.token.value = "";
    closeConnection();
    if (publishingSetup && payload.provider==="github") {
      location.assign("/?setup=publishing&connection="+encodeURIComponent(result.name)+"#/setup");
      return;
    }
    $("#connection-status").textContent = "Connection saved.";
    await refresh();
    const connection = state.connections.find(x=>x.name===result.name);
    if (connection?.discovered) {
      const n = connection.resources.length;
      $("#connection-status").textContent = n ? `GitHub connected. ${n} ${n===1?"repository":"repositories"} available.`
        : "GitHub connected, but no repositories are available. Grant repository access in GitHub, then edit and save this connection to reload.";
    }
    clearSourceFeedback();
    if (editingConnection) {
      kindChanged();
      $("#add-connection").focus();
      return;
    }
    if (providerFor(form.elements.kind.value)!==payload.provider) selectSource(payload.provider==="github" ? "issues" : "jira");
    else kindChanged();
    form.elements.connection.value = result.name;
    sourceFields();
    (repositoryKinds.includes(form.elements.kind.value) ? $("#watch-repository") : form.elements.ready).focus();
  } catch (error) {
    if (connectionForm.hidden) $("#connection-status").textContent = "Connection saved. Reopen Sources to refresh the list.";
    else {
      $("#connection-error").textContent = error.message;
      $("#connection-error").scrollIntoView({block:"nearest"});
    }
  } finally {
    controls.forEach(el=>{ el.disabled = false; });
    save.textContent = "Save connection";
  }
};
const button = (act,text) => `<button type="button" data-act="${act}">${text}</button>`;
function render() {
  renderConnections();
  const date = t => t ? new Date(t*1000).toLocaleString() : "Pending";
  $("#sources").innerHTML = state.sources.map(x=>{
    const s=x.spec;
    const upload = `<div class="form-fields form-fields--single"><label>Evidence file<input class="file-picker" type="file" accept=".xlsx,.xls,.csv,.doc,.docx,.pdf,.txt,.md,.png,.jpg,.jpeg,.webp,.tif,.tiff"></label></div>
      <details class="form-disclosure"><summary>Workbook mapping</summary><div class="form-fields">${["sheet","key","title","criteria"].map((v,i)=>`<label>${["Worksheet","ID column","Title column","Criteria column"][i]}<input name="${v}" placeholder="${["First sheet","ID","Title","Criteria"][i]}"></label>`).join("")}</div></details>
      <button type="button" class="primary" data-act="upload">Import for review</button>`;
    const kind = s.recipe==="issue-to-pr" ? "GitHub issue to draft PR" : s.recipe==="pr-review" ? "GitHub pull request review" :
      {upload:"Uploaded definitions",issues:"GitHub issues",jira:"Jira stories",qmetry:"QMetry",projects:"GitHub Projects",
        dependabot:"Dependabot alerts",scanning:"Code scanning alerts"}[s.kind] || s.kind;
    const workflow = hub.templates.find(template=>template.id===s.template)?.workflow.name || s.template;
    return `<article class="source-entry" data-source="${esc(x.id)}">
    <div class="source-entry-title"><strong>${esc(s.repository)}</strong><span data-source-status="${x.enabled?"enabled":"paused"}">${x.enabled?"Enabled":"Paused"}</span></div>
    <small>${esc(kind)} · ${esc(workflow)}</small><small>Reviewer ${esc(s.reviewer)}</small>
    ${s.kind==="upload"?"":`<small>Last success ${esc(date(x.last_ok))}</small><small>Next pull ${esc(date(x.due))}</small>`}
    <p class="form-error">${esc(x.error)}</p>
    <div class="source-entry-actions"><button type="button" class="secondary" data-act="toggle">${x.enabled?"Pause":"Resume"}</button>
    ${s.kind==="upload"?"":'<button type="button" class="secondary" data-act="pull">Pull now</button>'}</div>
    ${s.kind==="upload"?upload:""}</article>`;
  }).join("") || '<p class="form-description">No configured sources. Enabled sources appear here.</p>';
  $("#items").innerHTML = state.items.map(r=>`<details class="panel" data-source="${esc(r.source)}" data-id="${esc(r.id)}">
    <summary>${esc(r.title)} <small>${esc(r.hold?"On hold":r.state)}</small></summary>${r.hold?`<p>Hold reason: ${esc(r.hold)}</p>`:""}<small>${esc(r.key)}</small>${!r.hold && r.state==="review" && state.sources.find(s=>s.id===r.source)?.spec.kind==="upload"?'<label><input type="checkbox" class="compose-pick"> Select for split or merge</label>':""}<pre>${esc(JSON.stringify(r.evidence,null,2))}</pre>
    ${r.evidence.file_id?button("file","Open original file"):""}
    ${!r.hold && ["baseline","queued","review"].includes(r.state)?`<label>Build brief<textarea>${esc(r.brief)}</textarea></label>${button("accept","Launch reviewed brief")}${button("skip","Skip")}`:`<pre>${esc(r.brief)}</pre>`}</details>`).join("") || "<p>No observations yet.</p>";
  $("#runs").innerHTML = state.runs.map(d=>{
    const src=state.items.find(i=>i.id===d.item);
    return `<details class="panel" data-id="${esc(d.id)}" data-source="${esc(src?.source)}"><summary>${esc(d.canonical)} <small>${esc(d.run||d.error||"Awaiting launch")}</small></summary>
      <small>Admitted by ${esc(d.actor)}</small><pre>${esc(d.brief)}</pre><details><summary>Captured source revision</summary><pre>${esc(JSON.stringify(JSON.parse(d.snapshot),null,2))}</pre></details>
      ${d.error?button("retry","Retry launch"):""}${d.run?button("run","Inspect run"):""}<div class="result"></div></details>`;
  }).join("") || "<p>No intake launches yet.</p>";
}
async function refresh() { state=await intake("state"); render(); }
function canEdit() { return ["admin","editor"].includes(hub?.user.role); }
const board = createBoard({api,intake,user:()=>hub?.user,editor:canEdit,
  refreshLegacy: async()=>{ if(canEdit())await refresh(); }});
async function showPage(page) {
  if(page!=="board" && !canEdit()) page="board";
  for(const panel of document.querySelectorAll("[data-view]")) panel.hidden=panel.dataset.view!==page;
  for(const tab of document.querySelectorAll("[data-page]")) {
    tab.hidden=!canEdit() && tab.dataset.page!=="board";
    if(tab.dataset.page===page)tab.setAttribute("aria-current","page");else tab.removeAttribute("aria-current");
  }
  if(page==="board") await board.refresh(true); else {await refresh();kindChanged();}
}
document.querySelector(".intake-nav").addEventListener("click",e=>{
  const page=e.target.closest("[data-page]")?.dataset.page;
  if(page)execute(()=>showPage(page));
});
async function start() {
  if (!sessionStorage.getItem("fw-token")) { $("#login").hidden=false; return; }
  try {
    const params=new URLSearchParams(location.search);
    if(params.has("receipt")){
      const origin=await api("/api/intake/origin/"+encodeURIComponent(params.get("receipt")));
      const heading=document.createElement("h2");heading.textContent="Captured source";
      const pre=document.createElement("pre");pre.textContent=JSON.stringify(origin,null,2);
      document.querySelector("main").append(heading,pre);$("#login").hidden=true;return;
    }
    hub=await api("/api/state");
    const setup = params.has("setup");
    if (setup) {
      const back = $(".board-mast a");
      back.href = "/#/setup";
      back.textContent = "← Workspace setup";
    }
    await showPage((setup || params.has("workflow")) && canEdit()?"sources":"board");
    $("#workspace").hidden=false; $("#login").hidden=true;
    if(!canEdit())return;
    if(!state)state={connections:[]};
    form.elements.template.innerHTML=options(hub.templates.map(t=>[t.id,t.workflow.name]));
    if (hub.templates.some(t=>t.id==="delivery")) form.elements.template.value="delivery";
    form.elements.reviewer.innerHTML=options(hub.reviewers.map(v=>[v,v]));
    if (hub.reviewers.includes(hub.user.id)) form.elements.reviewer.value=hub.user.id;
    const targets=[...(hub.user.has_central?["central"]:[]),...(hub.user.has_runner?["local"]:[]),...(hub.user.has_cloud?["fargate"]:[])];
    const runnerNames = {central:"Central runner",local:"My local runner",fargate:"AWS Fargate"};
    form.elements.target.innerHTML=options(targets.map(v=>[v,runnerNames[v]]));
    const firstProvider = state.connections.find(c=>["jira","github"].includes(c.provider))?.provider;
    selectSource(setup ? (firstProvider==="jira" ? "jira" : "issues") : "upload");
    if(params.has("workflow")){form.elements.template.value=params.get("workflow");
      if(["issue_to_pr","pr_review"].includes(params.get("source")))selectSource(params.get("source"));}
    if (setup && state.manage_connections && (!firstProvider || publishingSetup)) {
      openConnection($("#add-connection"),"github");
      if (publishingSetup) $("#connection-providers").disabled = true;
    }
  } catch(e) { $("#message").textContent=e.message; $("#login").hidden=false; }
}
$("#login").onsubmit=async e=>{e.preventDefault();sessionStorage.setItem("fw-token",e.target.elements.token.value);await start();};
function selectSource(kind) {
  const changed = form.dataset.kind !== kind;
  if (changed) {
    if (form.elements.repository.value === suggestedDestination || ["issue_to_pr","pr_review"].includes(form.dataset.kind)) {
      form.elements.repository.value = "";
    }
    suggestedDestination = "";
    form.elements.selector.value = kind === "jira" ? "issuetype = Story" : "";
    form.elements.ready.value = "";
    form.dataset.kind = kind;
  }
  form.elements.kind.value = kind;
  if (["issue_to_pr","pr_review"].includes(kind)) {
    if (changed && state.hermes_target==="local" && hub.user.has_runner) form.elements.target.value="local";
    form.elements.ready.value = "flywheel-ready";
    form.elements.cap.value = "1";
    form.elements.automatic.value = "yes";
  } else if (["github-pr-review","github-issue-to-pr"].includes(form.elements.family.value)) {
    form.elements.family.value = form.elements.ready.value = "";
    form.elements.automatic.value = "";
    form.elements.cap.value = "10";
  }
  kindChanged();
}
form.elements.kind.onchange=()=>selectSource(form.elements.kind.value);
$("#schedule-mode").onchange = e=>{
  const daily = e.target.value==="daily";
  $("#interval-settings").hidden = form.elements.minutes.disabled = daily;
  for (const field of form.querySelectorAll("[data-daily]")) {
    field.hidden = field.querySelector("input").disabled = !daily;
  }
};
form.addEventListener("invalid", e=>{
  const advanced = e.target.closest("#source-options");
  if (advanced) advanced.open = true;
},true);
function clearSourceFeedback() {
  $("#preview").hidden = true;
  $("#source-error").textContent = "";
}
form.addEventListener("input", clearSourceFeedback);
async function execute(fn) {
  try { $("#message").textContent="Working…"; await fn(); $("#message").textContent=""; }
  catch(e) { $("#message").textContent=e.message; }
}
form.onsubmit=async e=>{
  e.preventDefault();
  const submit = e.submitter;
  const act = submit.value;
  const spec=Object.fromEntries(new FormData(form));
  const submittedFields = JSON.stringify(spec);
  if(spec.kind==="projects")spec.project_fields=(spec.extra||"").split(",").map(v=>v.trim()).filter(Boolean);
  if(spec.kind==="dependabot" && spec.ecosystem)spec.filters={"package.ecosystem":spec.ecosystem};
  if(spec.kind==="scanning")spec.filters=Object.fromEntries(["tool","rule"].filter(k=>spec[k]).map(k=>[k,spec[k]]));
  spec.automatic=!!spec.automatic;spec.on_change=!!spec.on_change;
  const buttons = [...form.querySelectorAll('button[type="submit"]')];
  const label = submit.textContent;
  const preview = $("#preview");
  const error = $("#source-error");
  error.textContent = "";
  buttons.forEach(button=>{ button.disabled = true; });
  submit.textContent = act==="preview" ? "Checking…" : "Enabling…";
  preview.hidden = true;
  try {
    const result = await intake(act,spec);
    if(act==="preview"){
      if (JSON.stringify(Object.fromEntries(new FormData(form))) !== submittedFields) return;
      preview.innerHTML = `<strong>${esc(result.matches)} existing ${result.matches === 1 ? "match" : "matches"}</strong>
        <p class="form-description">Run audience · ${esc(result.audience.join(", "))}</p>
        ${result.sample.length ? `<details class="form-disclosure"><summary>Preview matching work</summary>
          ${result.sample.map(sample=>`<pre>${esc(sample)}</pre>`).join("")}</details>` : ""}`;
      preview.hidden = false;
      preview.scrollIntoView({block:"nearest"});
    } else {
      $("#connection-status").textContent = "Source enabled.";
      await refresh().catch(()=>{
        $("#connection-status").textContent = "Source enabled. Reopen Sources to refresh the list.";
      });
      $("#connected-sources-title").focus();
    }
  } catch (failure) {
    error.textContent = failure.message;
    error.scrollIntoView({block:"nearest"});
  } finally {
    buttons.forEach(button=>{ button.disabled = false; });
    submit.textContent = label;
  }
};
$("#refresh").onclick=()=>execute(refresh);
document.addEventListener("click",e=>{
  const act=e.target.dataset.act;if(!act)return;
  const section=e.target.closest("[data-source]");
  const {source,id}=section.dataset;
  execute(async()=>{
    const data={source,id};
    if(act==="upload"){
      const f=$("input[type=file]",section).files[0];if(!f || f.size>8388608)throw Error("Select a file of up to 8 MiB");
      data.name=f.name;
      data.bytes=await new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(r.result.split(",")[1]);r.onerror=reject;r.readAsDataURL(f);});
      data.options=Object.fromEntries([...section.querySelectorAll("input[name]")].map(i=>[i.name,i.value]));
    }
    if(["accept","skip","file"].includes(act)){
      const row=state.items.find(v=>v.id===id);
      Object.assign(data,{revision:row.revision,brief:$("textarea",section)?.value,hash:row.evidence.file_id});
    }
    if(act==="run"){
      const d=state.runs.find(x=>x.id===id);
      const r=await api("/api/runs/"+encodeURIComponent(d.run));
      const result=$(".result",section);
      result.innerHTML=activityPanel()+r.artifacts.map(e=>`<details><summary>${esc(e.artifact.label)}</summary><pre>${esc(e.artifact.body)}</pre></details>`).join("");
      mountActivity(result.firstElementChild,r,path=>api("/api/"+path),esc,{gateway:true,inspect:true});
      return;
    }
    const result=await intake(act,data);
    if(act==="file"){
      const link=document.createElement("a");link.href=URL.createObjectURL(new Blob([Uint8Array.from(atob(result.bytes),c=>c.charCodeAt(0))]));link.download=result.name;link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);return;
    }
    await refresh();
  });
});
start();

$("#compose").onclick=()=>execute(async()=>{
  const picked=[...document.querySelectorAll(".compose-pick:checked")].map(el=>state.items.find(i=>i.id===el.closest("[data-id]").dataset.id));
  if(!picked.length||new Set(picked.map(i=>i.source)).size!==1)throw Error("Select items from one upload source");
  const parts=$("#parts").value.split(/^---$/m).map(x=>x.trim()).filter(Boolean);
  if(!parts.length)throw Error("Enter a new brief for review");
  await intake("compose",{source:picked[0].source,items:picked.map(i=>({id:i.id,revision:i.revision})),parts});
  $("#parts").value="";await refresh();
});
